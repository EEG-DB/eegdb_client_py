"""Exercise the quality SDK across TCP writes and real HTTPS queries."""

import csv
import os

import numpy as np
import pytest

from eegdb_client.backends import query_for
from eegdb_client.models import ChannelDef, DT_FLOAT32, DT_INT16
from eegdb_client.quality import quality_report, quality_windows, save_report
from eegdb_client.transport import EEGDBTCPClient


@pytest.fixture
def client():
    tcp = os.getenv("EEGDB_MEG_TEST_TCP_PORT")
    http = os.getenv("EEGDB_MEG_TEST_HTTP_PORT")
    if not tcp or not http:
        pytest.skip("requires a dedicated local TLS test server with both TCP and HTTP listeners")
    with EEGDBTCPClient("127.0.0.1", int(tcp), http_url=f"https://127.0.0.1:{http}",
                         tls_verify=False) as connection:
        yield connection


def test_tls_quality_report_union_windows_and_csv(client, tmp_path):
    channels = [ChannelDef("Fz", 0, 4), ChannelDef("Cz", 1, 8)]
    sid = client.create_study("Sparse quality report", [c.to_dict() for c in channels])
    try:
        client.write_batch(sid, 0, DT_INT16, 0, [1, 2, 3, 4])
        client.write_batch(sid, 0, DT_INT16, 8, [9, 10, 11, 12])
        client.write_batch(sid, 1, DT_INT16, 0, np.arange(20, dtype=np.int16))
        client.flush_study(sid)
        token = client.transfer_token(sid)
        api = query_for(client)
        for start, end in [(2, 9), (8, 11)]:
            api.add_quality_annotation(sid, dict(
                channel_id=0, type="flatline", severity="unusable", source="manual",
                confidence=1, start_index=start, end_index=end))
        assert token != client.transfer_token(sid)

        # [2,11) spans a four-sample gap and two marks overlap at index 8.
        # Only five real samples are unusable, each counted once.
        rows = quality_report(client, [sid])
        a, b = sorted(rows, key=lambda row: row["channel_id"])
        assert a["recorded_seconds"] == 2 and a["annotations"] == 2
        assert a["unusable_seconds"] == 1.25 and a["usable_seconds"] == 0.75
        assert a["unusable_percent"] == 62.5 and a["score"] < 100
        assert b["unusable_seconds"] == 0 and b["usable_seconds"] == 2.5
        assert b["score"] == 100
        path = tmp_path / "qc.csv"
        save_report(rows, path)
        with path.open(encoding="utf-8-sig", newline="") as handle:
            csv_rows = {int(r["channel_id"]): r for r in csv.DictReader(handle)}
            assert csv_rows[0]["study_id"] == sid
            assert float(csv_rows[0]["unusable_percent"]) == 62.5

        study, first = quality_windows(client, sid, seconds=1, page=0, columns=2)
        assert study["study_id"] == sid
        assert {(r["channel_id"], r["column"], r["recorded"]) for r in first} == {
            (0, 0, 4), (1, 0, 8), (1, 1, 8)}
        _, second = quality_windows(client, sid, seconds=1, page=1, columns=2)
        assert {(r["channel_id"], r["start_index"], r["end_index"]) for r in second} == {
            (0, 8, 12), (1, 16, 20)}
        for cell in second:
            expected = api.quality_score(sid, channel=cell["channel_id"],
                                         idx_start=cell["start_index"], idx_end=cell["end_index"])
            assert cell["score"] == expected["score"]
        assert quality_windows(client, sid, seconds=1, page=2, columns=2)[1] == []
    finally:
        client.delete_study(sid)


def test_tls_quality_scan_rechecks_source_and_labels_unscanned_channels(client):
    channels = [ChannelDef("EEG", 0, 128), ChannelDef("aux", 1, 128, data_type=DT_FLOAT32)]
    sid = client.create_study("Scan quality", [c.to_dict() for c in channels],
                              record_start_unix_us=1_700_000_000_000_000)
    try:
        client.write_batch(sid, 0, DT_INT16, 0, np.zeros(4096, dtype=np.int16))
        client.write_batch(sid, 1, DT_FLOAT32, 0, np.ones(4096, dtype=np.float32))
        client.flush_study(sid)
        original = client.transfer_token(sid)
        rows = quality_report(client, [sid], scan=True)
        assert client.transfer_token(sid) != original
        eeg, aux = sorted(rows, key=lambda row: row["channel_id"])
        assert eeg["scan"] == "INT16 scan" and eeg["annotations"] > 0
        assert aux["scan"] == "stored marks only"
        assert eeg["recorded_seconds"] == aux["recorded_seconds"] == 32
        assert query_for(client).query_quality(sid, channel=0, source="auto")["annotations"]
    finally:
        client.delete_study(sid)
