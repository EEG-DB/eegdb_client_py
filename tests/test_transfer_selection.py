import json
import os

import numpy as np
import pyedflib
import pytest

from eegdb_client.backends import query_for
from eegdb_client.models import ChannelDef, Event
from eegdb_client.transfer.selection import export_range, _plan
from eegdb_client.transport import EEGDBStorageClient


@pytest.fixture
def recording(tmp_path):
    lib = os.environ.get("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("set EEGDB_MEG_TEST_STORAGE_LIB for native selection tests")
    with EEGDBStorageClient(tmp_path / "data", library_path=lib) as client:
        base = 1700000000000000
        sid = client.create_study("Range", [ChannelDef("Fz", 0, 10).to_dict(),
                                            ChannelDef("Pz", 1, 10).to_dict()],
                                  record_start_unix_us=base)
        client.write_batch(sid, 0, 1, 0, np.arange(20))
        client.write_batch(sid, 1, 1, 0, [10, 11, 12, 13, 14])
        client.write_batch(sid, 1, 1, 10, [20, 21])
        client.flush_study(sid)
        client.write_events(sid, [
            Event(type="marker", code="before", onset=base + 100000, duration=200000),
            Event(type="marker", code="inside", onset=base + 400000),
            Event(type="marker", code="end", onset=base + 1200000),
            Event(type="marker", code="Pz", channel_id=1, onset=base + 800000),
        ])
        query_for(client).add_quality_annotation(sid, dict(
            start_index=3, end_index=5, type="flatline", severity="bad", source="manual",
            confidence=0.5, channel_id=0))
        yield client, sid


def test_mixed_rates_require_time_and_use_half_open_bounds():
    channels = [dict(channel_id=i, sample_rate=(i + 1) * 10, spans=[(0, 20)], valid_count=20)
                for i in range(2)]
    with pytest.raises(ValueError, match="mixed"):
        _plan({"channels": channels}, None, 2, 5, False)
    selected, _, _ = _plan({"channels": channels}, [1, 0], 110000, 500000, True)
    assert [c["spans"] for c in selected] == [[(3, 10)], [(2, 5)]]


def test_selected_npz_preserves_original_indices_holes_and_quality(recording, tmp_path):
    path = tmp_path / "range.npz"
    export_range(*recording, path, channels=[1, 0], start=2, end=12)
    with np.load(path, allow_pickle=False) as data:
        assert data["channel_ids"].tolist() == [1, 0]
        assert data["spans_1"].tolist() == [[2, 5], [10, 12]]
        assert data["ch_1"].tolist() == [12, 13, 14, 20, 21]
        assert data["ch_0"].tolist() == list(range(2, 12))
        assert data["event_onset"].tolist() == [100000, 400000, 800000]
        metadata = json.loads(str(data["selection_json"]))
        assert metadata["annotations"][0]["start_index"] == 3


def test_edf_clip_rebases_events_and_skips_unselected_channels(recording, tmp_path):
    path = tmp_path / "range.edf"
    export_range(*recording, path, channels=[0], start=200000, end=1200000, time_us=True)
    with pyedflib.EdfReader(str(path)) as reader:
        assert reader.readSignal(0, digital=True).tolist() == list(range(2, 12))
        onsets, durations, labels = reader.readAnnotations()
        assert labels.tolist() == ["before", "inside"]
        np.testing.assert_allclose(onsets, [0, 0.2])
        np.testing.assert_allclose(durations, [0.1, 0])


def test_sparse_or_changed_recording_does_not_overwrite_selection(recording, tmp_path, monkeypatch):
    path = tmp_path / "range.edf"
    path.write_bytes(b"old")
    with pytest.raises(ValueError, match="sparse"):
        export_range(*recording, path, start=2, end=12)
    client, _ = recording
    tokens = iter(["v1", "v2"])
    monkeypatch.setattr(client, "transfer_token", lambda _: next(tokens))
    with pytest.raises(RuntimeError, match="changed"):
        export_range(*recording, path, channels=[0], start=2, end=12)
    assert path.read_bytes() == b"old"
