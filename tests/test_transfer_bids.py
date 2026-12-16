import json
import os
from pathlib import Path

import numpy as np
import pytest

from eegdb_client.models import ChannelDef, Event
from eegdb_client.readers.bids import attach_bids_events, discover_bids_recordings
from eegdb_client.readers.edf_reader import read_edf
from eegdb_client.transfer.bids import assign_bids, export_bids, list_bids, _prefix
from eegdb_client.transport import EEGDBStorageClient, EEGDBTCPClient


@pytest.fixture
def database(tmp_path):
    lib = os.environ.get("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("set EEGDB_MEG_TEST_STORAGE_LIB for native BIDS tests")
    with EEGDBStorageClient(tmp_path / "db", library_path=lib) as client:
        yield client


def _study(client, *, gap=False):
    start = 1700000000000000
    sid = client.create_study("Recording", [ChannelDef("Fz", 0, 100).to_dict()],
                              attrs={"paradigm": "original", "custom": {"other": "kept"}},
                              record_start_unix_us=start)
    client.write_batch(sid, 0, 1, 1 if gap else 0, np.arange(100, dtype=np.int16))
    client.write_events(sid, [Event(type="stimulus", onset=start + 120001, duration=250001,
                                    code="target", trial_id="trial-1", attributes={"value": "note"})])
    client.flush_study(sid)
    return sid


@pytest.mark.parametrize("field,value", [
    ("subject", "../bad"), ("task", "a/b"), ("session", "x_y"), ("run", "abc"),
    ("acquisition", "x:y"), ("task", ""),
])
def test_reject_unsafe_or_invalid_entities(field, value):
    row = dict(subject="01", task="test", session="ses", acquisition="A", run="1")
    row[field] = value
    with pytest.raises(ValueError, match="invalid BIDS"):
        _prefix(row)


def test_assignment_preserves_metadata_and_detects_collision(database):
    sid, other = _study(database), _study(database)
    args = dict(dataset="Demo", subject="01", task="oddball")
    assign_bids(database, sid, **args)
    with pytest.raises(ValueError, match="already assigned"):
        assign_bids(database, other, **args)
    records = list_bids(database, "Demo")
    assert [r["study_id"] for r in records] == [sid]
    attrs = database.get_study(sid)["attributes"]
    assert attrs["custom"]["other"] == "kept" and attrs["paradigm"] == "original"


def test_multistudy_export_supports_bids_reimport(database, tmp_path):
    ids = [_study(database), _study(database)]
    for i, sid in enumerate(ids, 1):
        assign_bids(database, sid, dataset="Demo", subject=f"0{i}", session="A",
                    task="oddball", run="01")
    root = tmp_path / "dataset"
    export_bids(database, ids, root, name="Demo", reference="Cz", line_frequency=50)
    found = discover_bids_recordings(root)
    assert len(found) == 2
    assert found[0].import_attributes().custom["bids_dataset"] == "Demo"
    assert found[0].import_attributes().custom["bids_reference"] == "Cz"
    assert (root / "participants.tsv").read_text().splitlines() == [
        "participant_id", "sub-01", "sub-02"]
    prefix = root / "sub-01" / "ses-A" / "eeg" / "sub-01_ses-A_task-oddball_run-01"
    assert found[0].path == Path(str(prefix) + "_eeg.edf")
    meta = json.loads(found[0].path.with_suffix(".json").read_text())
    assert meta["PowerLineFrequency"] == 50 and meta["SamplingFrequency"] == 100
    source = attach_bids_events(read_edf(str(found[0].path)), found[0].path)
    try:
        np.testing.assert_array_equal(source.read_channel(0, 0, 100), np.arange(100))
        event, = source.events
        assert event.onset == 120001 and event.duration == 250001
        assert event.trial_id == "trial-1" and event.attributes == {"value": "note"}
    finally:
        source.close()
    with pytest.raises(FileExistsError):
        export_bids(database, ids, root, name="Demo")


def test_export_does_not_publish_incomplete_dataset(database, tmp_path):
    ids = [_study(database), _study(database, gap=True)]
    for i, sid in enumerate(ids):
        assign_bids(database, sid, dataset="Demo", subject=str(i + 1), task="test")
    with pytest.raises(ValueError, match="continuous"):
        export_bids(database, ids, tmp_path / "incomplete", name="Demo")
    assert not (tmp_path / "incomplete").exists()
    assert not list(tmp_path.glob(".eegdb-bids-*"))


def test_tcp_assignment_and_export(tmp_path):
    port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
    if not port:
        pytest.skip("requires dedicated TCP test server")
    with EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False) as client:
        sid = _study(client)
        try:
            assign_bids(client, sid, dataset="Remote", subject="01", task="test")
            result = export_bids(client, [sid], tmp_path / "dataset", name="Remote")
            found = discover_bids_recordings(result)
            assert found[0].path.name == "sub-01_task-test_eeg.edf"
        finally:
            client.delete_study(sid)
