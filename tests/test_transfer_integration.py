"""End-to-end checks against a temporary database or a dedicated test server."""

import os
from datetime import datetime

import numpy as np
import pyedflib
import pytest

from eegdb_client import EEGDBStorageClient, EEGDBTCPClient
from eegdb_client.download.fetcher import download_study
from eegdb_client.models import ChannelDef, SourceFile
from eegdb_client.readers import load_source_file
from eegdb_client.upload.pipeline import upload_source_file


@pytest.fixture(params=["embedded", "tcp"])
def transfer_client(request, tmp_path):
    if request.param == "embedded":
        lib = os.environ.get("EEGDB_MEG_TEST_STORAGE_LIB")
        if not lib:
            pytest.skip("set EEGDB_MEG_TEST_STORAGE_LIB for native binding integration")
        client = EEGDBStorageClient(tmp_path / "data", library_path=lib)
    else:
        port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
        if not port:
            pytest.skip("set EEGDB_MEG_TEST_TCP_PORT for a dedicated test server")
        client = EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False)
    with client:
        yield client


@pytest.mark.parametrize("fmt, file_type, bits", [
    ("edf", pyedflib.FILETYPE_EDFPLUS, 16),
    ("bdf", pyedflib.FILETYPE_BDFPLUS, 24),
])
def test_recording_roundtrip(transfer_client, tmp_path, fmt, file_type, bits):
    """Both backends receive the same typed batches, clocks and events."""
    path = str(tmp_path / f"input.{fmt}")
    start = datetime(2025, 1, 2, 3, 4, 5)
    rates = [16, 32]
    limit = 1 << (bits - 1)
    samples = [np.tile(np.array([-limit, -1, 0, limit - 1], np.int32), rate // 2)
               for rate in rates]
    with pyedflib.EdfWriter(path, len(rates), file_type=file_type) as writer:
        writer.setStartdatetime(start)
        for i, rate in enumerate(rates):
            writer.setSamplefrequency(i, rate)
            writer.setDigitalMinimum(i, -limit)
            writer.setDigitalMaximum(i, limit - 1)
        writer.writeSamples(samples, digital=True)
        writer.writeAnnotation(0.25, 0.125, "S1")

    checkpoint = tmp_path / "upload.json"
    sid = upload_source_file(transfer_client, load_source_file(path),
                             batch_seconds=0.5, checkpoint_path=checkpoint)
    try:
        assert not checkpoint.exists()
        study = transfer_client.get_study(sid)
        assert study["source_file"]["format"] == fmt
        output = str(tmp_path / f"output.{fmt}")
        download_study(transfer_client, sid, output, fmt, batch_size=7)
        with pyedflib.EdfReader(output) as reader:
            assert reader.getStartdatetime() == start
            assert reader.getSampleFrequencies().tolist() == rates
            for i, data in enumerate(samples):
                np.testing.assert_array_equal(reader.readSignal(i, digital=True), data)
            onset, duration, code = reader.readAnnotations()
            assert (onset.tolist(), duration.tolist(), code.tolist()) == ([0.25], [0.125], ["S1"])
    finally:
        transfer_client.delete_study(sid)


def test_sparse_roundtrip(transfer_client, tmp_path):
    client = transfer_client
    sid = client.create_study("sparse", [ChannelDef("signal", 0, 10).to_dict()])
    try:
        client.write_batch(sid, 0, 1, 0, [0, 11])
        client.write_batch(sid, 0, 1, 100, [13, 14, 15])
        client.flush_study(sid)
        for local in (False, True):
            if local and not (isinstance(client, EEGDBTCPClient) and os.environ.get("EEGDB_CODEC_LIB")):
                continue
            path = download_study(client, sid, str(tmp_path / "out.npz"), "npz", 2, local_decode=local)
            with np.load(path) as values:
                np.testing.assert_array_equal(values["ch_0"], [0, 11, 13, 14, 15])
                np.testing.assert_array_equal(values["spans_0"], [[0, 2], [100, 103]])
    finally:
        client.delete_study(sid)


def test_resume_after_lost_reply(transfer_client, tmp_path, monkeypatch):
    client = transfer_client
    checkpoint = tmp_path / "checkpoint.json"
    path = tmp_path / "source.edf"
    path.write_bytes(b"fixture")
    data = {0: np.arange(1280, dtype=np.int16), 1: np.arange(5120, dtype=np.int16)}
    channels = [ChannelDef("slow", 0, 128), ChannelDef("fast", 1, 512)]

    def upload():
        source = SourceFile(str(path), "edf", "mixed", channels, channel_data=data)
        return upload_source_file(client, source, batch_seconds=0.1, checkpoint_path=checkpoint)

    write = client.write_batch
    created = []

    def disconnect(sid, *args):
        created.append(sid)
        write(sid, *args)
        raise ConnectionError("lost acknowledgement")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "write_batch", disconnect)
            with pytest.raises(ConnectionError):
                upload()
        assert upload() == created[0]
        assert not checkpoint.exists()
        saved = download_study(client, created[0], str(tmp_path / "mixed.npz"), "npz")
        with np.load(saved) as values:
            for cid, expected in data.items():
                np.testing.assert_array_equal(values[f"ch_{cid}"], expected)
    finally:
        if created:
            client.delete_study(created[0])


@pytest.mark.parametrize("transfer_client", ["tcp"], indirect=True)
def test_event_pages_resume_after_lost_ack(transfer_client, tmp_path, monkeypatch):
    from eegdb_client.models import Event
    from eegdb_client.transport import tcp_client

    client = transfer_client
    path = tmp_path / "events.edf"
    path.write_bytes(b"fixture")
    checkpoint = tmp_path / "events.json"
    monkeypatch.setattr(tcp_client, "EVENT_PAGE_SIZE", 2)
    events = [Event(onset=42, code=code, type="marker") for code in [" A ", "A", "A", "B", "C"]]

    def upload():
        source = SourceFile(str(path), "edf", "events", [ChannelDef("C", 0, 10)],
                            channel_data={0: np.arange(10, dtype=np.int16)}, events=events)
        return upload_source_file(client, source, checkpoint_path=checkpoint)

    created = []
    write = client._write_event_page

    def disconnect(sid, batch):
        created.append(sid)
        write(sid, batch)
        raise ConnectionError("lost event acknowledgement")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(client, "_write_event_page", disconnect)
            with pytest.raises(ConnectionError):
                upload()
        assert upload() == created[0]
        assert [e.code for e in client.read_events(created[0])] == ["A", "A", "A", "B", "C"]
    finally:
        if created:
            client.delete_study(created[0])


def test_release_codec_roundtrip():
    from eegdb_client.codec_local import LocalCodec

    port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
    if not (port and os.environ.get("EEGDB_CODEC_LIB")):
        pytest.skip("requires TLS server and native codec")
    decoder = LocalCodec()
    samples = np.arange(256, dtype=np.int16) * 16
    with EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False) as tcp:
        sid = tcp.create_study("codec", [ChannelDef("Cz", 0, 256).to_dict()])
        try:
            tcp.write_batch(sid, 0, 1, 0, samples)
            tcp.flush_study(sid)
            for mode in range(7):
                start, count, algo, body = tcp.read_compressed_batch(sid, 0, 1, 0, 256, mode)
                assert start == 0 and count == len(samples)
                np.testing.assert_array_equal(decoder.decode(1, algo, count, body), samples)
        finally:
            tcp.delete_study(sid)
