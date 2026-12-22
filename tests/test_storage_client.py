from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from unittest.mock import Mock

from eegdb_client import EEGDBStorageClient, EEGDBTCPClient
from eegdb_client.models import DT_INT16, DT_INT24, DT_INT64, Event
from eegdb_client.protocol.v1 import protocol_pb2 as protocol
from eegdb_client.upload import default_checkpoint_path


class FakeStorage:
    def __init__(self, path, library_path=None):
        self.path = path
        self.library_path = library_path
        self.closed = False
        self.study = None
        self.samples = []
        self.events = []

    def close(self):
        self.closed = True

    def create_study(self, study):
        self.study = {**study, "num_samples": 3}

    def list_studies(self):
        return [self.study["study_id"]]

    def get_study(self, study_id):
        assert study_id == self.study["study_id"]
        return dict(self.study)

    def update_study(self, study):
        self.study = dict(study)

    def delete_study(self, study_id):
        self.study = None

    def write_array(self, name, study_id, channel_id, start_index, values):
        self.samples = values.copy()

    def read_array(self, name, study_id, channel_id, start_index, end_index):
        return self.samples[start_index:end_index]

    def append_events(self, study_id, events):
        self.events.extend(events)

    def query_events(self, study_id, event_filter):
        return list(self.events)

    def flush(self, study_id):
        return None


def test_upload_checkpoint_is_scoped_to_backend_and_database(monkeypatch, tmp_path):
    monkeypatch.setattr("eegdb_client.upload.checkpoint.user_state_dir", lambda *a, **kw: tmp_path)
    path = str(tmp_path / "recording.edf")
    clients = [
        EEGDBStorageClient(tmp_path / "one"),
        EEGDBStorageClient(tmp_path / "two"),
        EEGDBTCPClient("localhost", 8081, database="one"),
        EEGDBTCPClient("localhost", 8081, database="two"),
    ]
    checkpoints = {default_checkpoint_path(path, client) for client in clients}
    assert len(checkpoints) == len(clients)


def test_embedded_client_adapts_storage_api(monkeypatch, tmp_path):
    monkeypatch.setitem(sys.modules, "eegdb_storage", SimpleNamespace(Storage=FakeStorage))
    client = EEGDBStorageClient(tmp_path / "db", library_path="native.so")

    with client:
        study_id = client.create_study(
            "test",
            [{"channel_id": 0, "label": "Cz", "sample_rate": 2, "data_type": DT_INT16}],
            {"lab": "lab-a"},
        )
        assert study_id == client.get_study(study_id)["study_id"]
        assert client.is_connected
        assert client.list_studies()[0]["num_channels"] == 1
        assert client.search_studies({"lab": "lab-a"})[0]["study_id"] == study_id

        client.write_batch(study_id, 0, DT_INT16, 0, np.array([1, -2, 3], dtype=np.int16))
        start, values = client.read_batch(study_id, 0, DT_INT16, 0, 3)
        assert start == 0
        np.testing.assert_array_equal(values, [1, -2, 3])

        client.write_events(study_id, [Event(onset=100, type="marker", code="A")])
        assert client.read_events(study_id)[0].code == "A"
        client.flush_study(study_id)

    assert not client.is_connected



@pytest.mark.parametrize("kind, samples", [
    (DT_INT16, np.array([32768, -32769], dtype=np.int32)),
    (DT_INT16, [1.2]),
    (DT_INT16, np.zeros((1, 3))),
    (DT_INT16, np.array([np.inf])),
    (DT_INT24, [8388608]),
    (DT_INT24, [-8388609]),
    (DT_INT64, np.array([2 ** 63], dtype=np.uint64)),
    (DT_INT64, np.array([float(2 ** 63)])),
])
def test_invalid_batch_rejected_before_transport(tmp_path, kind, samples):
    tcp = EEGDBTCPClient("localhost", 1)
    tcp._exchange = Mock()
    embedded = EEGDBStorageClient(tmp_path / "db")
    embedded._store = Mock()
    for client in (tcp, embedded):
        with pytest.raises(ValueError):
            client.write_batch("s", 1, kind, 0, samples)
    tcp._exchange.assert_not_called()
    embedded._store.assert_not_called()


@pytest.mark.parametrize("kind, samples, wire", [
    (DT_INT16, np.array([-32768, 32767], dtype=">i4"), "<i2"),
    (DT_INT24, [-8388608, 8388607], "<i4"),
    (DT_INT64, [-(2 ** 63), 0.0, 2 ** 63 - 1], "<i8"),
])
def test_valid_integer_limits_preserve_exact_wire_values(kind, samples, wire):
    client = EEGDBTCPClient("localhost", 1)
    client._exchange = Mock(return_value=protocol.Envelope(
        write_batch_response=protocol.WriteBatchResponse(written=len(samples))))
    client.write_batch("s", 1, kind, 0, samples)
    packet = client._exchange.call_args.args[0].write_batch_request
    assert np.frombuffer(packet.samples_le, dtype=wire).tolist() == list(samples)
