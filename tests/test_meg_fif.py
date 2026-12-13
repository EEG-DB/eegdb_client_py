"""Round-trip a mixed MEG recording through FIF I/O and optional real backends."""

import json
import os
import ssl
from pathlib import Path
from urllib.request import urlopen

import mne
import numpy as np
import pytest

from eegdb_client.download.fetcher import download_study
from eegdb_client.download.writers.fif_writer import write_fif_from_study
from eegdb_client.models import DT_FLOAT64
from eegdb_client.query_client import EEGDBQueryClient
from eegdb_client.readers.fif_reader import read_fif
from eegdb_client.transport.storage_client import EEGDBStorageClient
from eegdb_client.transport.tcp_client import EEGDBTCPClient
from eegdb_client.upload.pipeline import upload_source_file


@pytest.fixture
def meg_fif(tmp_path):
    names = ["MEG0111", "MEG0112", "Cz", "STI001"]
    info = mne.create_info(names, 1000, ["mag", "grad", "eeg", "stim"])
    info["chs"][0]["loc"] = np.linspace(0.01, 0.12, 12)
    info["chs"][1]["loc"] = np.linspace(0.02, 0.13, 12)
    montage = mne.channels.make_dig_montage(
        nasion=[0.0, 0.1, 0.0], lpa=[-0.08, 0.0, 0.0],
        rpa=[0.08, 0.0, 0.0], coord_frame="head",
    )
    transform = np.eye(4)
    transform[1, 3] = 0.01
    with info._unlock():
        info["dev_head_t"] = mne.transforms.Transform("meg", "head", transform)
        info["dig"] = montage.dig
    info["bads"] = [names[1]]
    time = np.arange(128)
    data = np.array([
        np.sin(time / 10) * 1e-13,
        np.cos(time / 11) * 1e-11,
        np.sin(time / 5) * 1e-6,
        np.where((time >= 17) & (time < 20), 3, 0),
    ])
    raw = mne.io.RawArray(data, info, first_samp=500, verbose=False)
    raw.set_annotations(mne.Annotations([0.02], [0.005], ["stimulus"]))
    path = tmp_path / "input_meg.fif"
    raw.save(path, fmt="double", verbose=False)
    return path


def assert_fif_roundtrip(original, output):
    with mne.io.read_raw_fif(original, verbose=False) as source:
        with mne.io.read_raw_fif(output, verbose=False) as restored:
            assert restored.ch_names == source.ch_names
            assert restored.get_channel_types() == ["mag", "grad", "eeg", "stim"]
            assert restored.first_samp == source.first_samp
            assert restored.info["bads"] == source.info["bads"]
            for before, after in zip(source.info["chs"], restored.info["chs"]):
                for field in ("unit", "coil_type", "coord_frame"):
                    assert before[field] == after[field]
                np.testing.assert_array_equal(after["loc"], before["loc"])
            np.testing.assert_array_equal(restored.get_data(), source.get_data())
            np.testing.assert_array_equal(
                restored.info["dev_head_t"]["trans"], source.info["dev_head_t"]["trans"]
            )
            for before, after in zip(source.info["dig"], restored.info["dig"], strict=True):
                assert before == after
            np.testing.assert_allclose(restored.annotations.onset, source.annotations.onset)
            np.testing.assert_allclose(restored.annotations.duration, source.annotations.duration)
            np.testing.assert_array_equal(restored.annotations.description, source.annotations.description)


def test_meg_fif_reader_writer(meg_fif, tmp_path):
    source = read_fif(str(meg_fif))
    try:
        assert [ch.unit for ch in source.channels[:3]] == ["T", "T/m", "V"]
        assert all(ch.data_type == DT_FLOAT64 for ch in source.channels)
        trigger, annotation = source.events
        assert (trigger.onset, trigger.code, trigger.channel_id) == (17_000, "3", 3)
        assert annotation.onset == 20_000
        study = {
            "channels": [ch.to_dict() for ch in source.channels],
            "acquisition_metadata": source.acquisition_metadata,
        }
        data = {ch.channel_id: source.read_channel(ch.channel_id, 0, 128) for ch in source.channels}
        output = tmp_path / "output_meg.fif"
        write_fif_from_study(str(output), study, data, source.events)
        assert_fif_roundtrip(meg_fif, output)
    finally:
        source.close()


@pytest.mark.parametrize("backend", ["local", "tcp"])
def test_meg_transfer(meg_fif, tmp_path, backend):
    if backend == "local":
        native = os.environ.get("EEGDB_MEG_TEST_STORAGE_LIB")
        if not native:
            pytest.skip("set EEGDB_MEG_TEST_STORAGE_LIB for native binding integration")
        client = EEGDBStorageClient(tmp_path / "storage", library_path=native)
    else:
        port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
        if not port:
            pytest.skip("set EEGDB_MEG_TEST_TCP_PORT for server integration")
        client = EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False)

    try:
        with client:
            study_id = upload_source_file(client, read_fif(str(meg_fif)), resume=False)
        with client:
            http_port = os.environ.get("EEGDB_MEG_TEST_HTTP_PORT") if backend == "tcp" else None
            if http_port:
                base = f"https://127.0.0.1:{http_port}/api/v1/databases/default/studies/{study_id}"
                context = ssl._create_unverified_context()
                with urlopen(base, context=context, timeout=10) as response:
                    catalog = json.load(response)
                assert catalog["acquisition_metadata"]["first_sample"] == 500
                assert catalog["channels"][1]["unit"] == "T/m"
                with urlopen(base + "/channels/1/data?idx_start=0&idx_end=4",
                             context=context, timeout=10) as response:
                    signal = json.load(response)
                assert signal["unit"] == "T/m"
                assert signal["sample_count"] == 4
                query = EEGDBQueryClient(f"https://127.0.0.1:{http_port}", tls_verify=False)
                batch = query.read_channels_by_index(study_id, [1, 0, 2], idx_end=4)
                assert list(batch) == [1, 0, 2]
                assert batch[1].dtype == np.float64
                np.testing.assert_array_equal(batch[1], signal["samples"])
                for channel_id in (0, 2):
                    single = query.query_channel(study_id, channel_id, idx_end=4)
                    np.testing.assert_array_equal(batch[channel_id], single["samples"])
            matches = client.search_studies({"acquisition_modality": "meg"})
            assert study_id in [study["study_id"] for study in matches]
            assert any(
                (event.onset, event.code, event.channel_id) == (17_000, "3", 3)
                for event in client.read_events(study_id)
            )
            restored = download_study(client, study_id, str(tmp_path / "roundtrip.fif"), fmt="fif")
            assert Path(restored).name == "roundtrip_meg.fif"
            assert_fif_roundtrip(meg_fif, restored)
            archive = download_study(client, study_id, str(tmp_path / "meg.npz"), fmt="npz")
            with np.load(archive, allow_pickle=False) as values:
                assert values["units"][:3].tolist() == ["T", "T/m", "V"]
                assert values["channel_types"].tolist() == ["mag", "grad", "eeg", "stim"]
                assert '"device_to_head"' in values["acquisition_metadata_json"].item()
    finally:
        if backend == "tcp" and "study_id" in locals():
            with client:
                client.delete_study(study_id)
