import os

import pytest

from eegdb_client.models import ChannelDef
from eegdb_client.quality import _unusable, quality_report, quality_windows, save_report
from eegdb_client.transport.storage_client import EEGDBStorageClient


def test_union_excludes_gaps_and_other_channels():
    marks = [dict(start_index=a, end_index=b, severity="unusable", channel_id=i)
             for a, b, i in [(1, 6, 0), (3, 7, None), (0, 10, 1)]]
    assert _unusable([(0, 4), (5, 9)], marks, 0) == 5


def test_quality_with_mixed_rates_and_gaps(tmp_path):
    lib = os.getenv("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("requires storage")
    with EEGDBStorageClient(tmp_path, library_path=lib) as db:
        sid = db.create_study("test", [ChannelDef("X", 0, 10).to_dict(), ChannelDef("Y", 1, 20).to_dict()])
        db.write_batch(sid, 0, 1, 0, [1]*10)
        db.write_batch(sid, 0, 1, 20, [2]*5)
        db.write_batch(sid, 1, 1, 20, [2]*20)
        db.flush_study(sid)
        db._store().add_quality_annotation(dict(study_id=sid, channel_id=0, type="flatline",
            source="manual", confidence=1, severity="unusable", start_index=0, end_index=5))
        _, cells = quality_windows(db, sid, seconds=1)
        assert [(c["channel_id"], c["column"]) for c in cells] == [(0, 0), (0, 2), (1, 1)]
        assert cells[0]["score"] < 100
        assert not quality_windows(db, sid, seconds=1, page=1)[1]
        rows = quality_report(db, [sid])
        assert rows[0]["usable_seconds"] == 1
        save_report(rows, tmp_path / "test.csv")
        assert sid in (tmp_path / "test.csv").read_text()
