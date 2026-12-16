from argparse import ArgumentParser
import json
import os

import numpy as np
import pytest

from eegdb_client.backends import query_for
from eegdb_client.models import ChannelDef, Event
from eegdb_client.transfer.cli import register_commands
from eegdb_client.transfer.migrate import migrate_study, _ranges
from eegdb_client.transport import EEGDBStorageClient, EEGDBTCPClient


def test_sparse_migration_resume_ranges():
    assert list(_ranges([(1, 3), (8, 20)], [(1, 3), (11, 13), (17, 18)])) == [
        (1, 3, True), (8, 11, False), (11, 13, True), (13, 17, False),
        (17, 18, True), (18, 20, False),
    ]
    with pytest.raises(ValueError, match="unexpected coverage"):
        list(_ranges([(1, 3)], [(0, 2)]))


def test_cli_migration_target_is_independent():
    parser = ArgumentParser()
    register_commands(parser.add_subparsers(), lambda args: None)
    args = parser.parse_args(["migrate", "test", "--manifest", "copy.json", "--target-backend",
                              "tcp", "--target-host", "other", "--target-database", "new"])
    assert args.target_host == "other" and args.target_database == "new"


def _local(path):
    lib = os.environ.get("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("set EEGDB_MEG_TEST_STORAGE_LIB for native migration tests")
    return EEGDBStorageClient(path, library_path=lib)


def _fixture(client):
    sid = client.create_study("Test", [ChannelDef("A", 0, 10).to_dict(),
                                        ChannelDef("B", 1, 10).to_dict()],
                              attrs={"lab": "test"}, source_file={"original_name": "test.edf"},
                              record_start_unix_us=1700000000123456)
    client.write_batch(sid, 0, 1, 1, [10, 11])
    client.write_batch(sid, 0, 1, 7, [77, 78])
    client.write_batch(sid, 1, 1, 0, np.arange(12))
    client.flush_study(sid)
    client.write_events(sid, [Event(type="stimulus", onset=1700000000223456, code="trigger")])
    query_for(client).add_quality_annotation(sid, dict(
        channel_id=0, start_index=1, end_index=2, type="flatline", severity="bad",
        source="manual", reviewed_by="reviewer", review_note="check", confidence=0.8))
    return sid


def test_verified_copy_resumes_lost_ack_and_rejects_changes(tmp_path, monkeypatch):
    file = tmp_path / "m.json"
    with _local(tmp_path / "a") as src, _local(tmp_path / "b") as dst:
        sid = _fixture(src)
        write = dst.write_batch

        def interrupted(*args):
            write(*args)
            raise ConnectionError("lost acknowledgement")

        with monkeypatch.context() as patch:
            patch.setattr(dst, "write_batch", interrupted)
            with pytest.raises(ConnectionError):
                migrate_study(src, dst, sid, file)
        assert json.loads(file.read_text())["status"] == "incomplete"
        result = migrate_study(src, dst, sid, file)
        assert result["status"] == "verified"
        assert result["samples"] == 16
        assert result["annotations"] == result["events"] == 1
        target = result["target_id"]
        assert len(dst.list_studies()) == 1
        assert dst.get_study_for_download(target)["channels"][0]["spans"] == [(1, 3), (7, 9)]
        assert migrate_study(src, dst, sid, file) == result
        dst.write_batch(target, 0, 1, 1, [19])
        dst.flush_study(target)
        with pytest.raises(ValueError, match="differs"):
            migrate_study(src, dst, sid, file)
        assert src.read_batch(sid, 0, 1, 1, 1)[1].tolist() == [10]


def test_local_tcp_local_migration(tmp_path):
    port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
    http = os.environ.get("EEGDB_MEG_TEST_HTTP_PORT")
    if not port or not http:
        pytest.skip("requires dedicated local TCP and HTTPS test servers")
    tcp = EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False,
                         http_url=f"https://127.0.0.1:{http}")
    with _local(tmp_path / "a") as src, tcp, _local(tmp_path / "b") as dst:
        sid = _fixture(src)
        copied = migrate_study(src, tcp, sid, tmp_path / "out.json")
        try:
            restored = migrate_study(tcp, dst, copied["target_id"], tmp_path / "in.json")
            assert restored["samples"] == 16
            assert restored["annotations"] == restored["events"] == 1
        finally:
            tcp.delete_study(copied["target_id"])


def test_tcp_preserves_unreviewed_detector_provenance_and_verifies_target_changes(tmp_path):
    port = os.environ.get("EEGDB_MEG_TEST_TCP_PORT")
    http = os.environ.get("EEGDB_MEG_TEST_HTTP_PORT")
    if not port or not http:
        pytest.skip("requires dedicated local TCP and HTTPS test servers")
    tcp = EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False,
                         http_url=f"https://127.0.0.1:{http}")
    with _local(tmp_path / "source") as source, tcp:
        sid = _fixture(source)
        query_for(source).add_quality_annotation(sid, dict(
            channel_id=1, start_index=1, end_index=3, start_time_us=100000, end_time_us=300000,
            type="flatline", severity="bad", source="auto", algorithm="test-detector",
            confidence=0.9))
        manifest = tmp_path / "copy.json"
        result = migrate_study(source, tcp, sid, manifest)
        target = result["target_id"]
        try:
            assert result["annotations"] == 2
            marks = query_for(tcp).query_quality(target)["annotations"]
            original = next(m for m in marks if m["source"] == "manual")
            assert original["reviewed_by"] == "reviewer"
            imported = next(m for m in marks if m["source"] == "imported")
            assert imported["reviewed_by"] == "anonymous"
            assert imported["metrics"]["eegdb_original_reviewed_by"] == ""
            assert imported["metrics"]["eegdb_original_source"] == "auto"
            assert imported["algorithm"] == "test-detector"
            event = next(e for e in tcp.read_events(target) if e.source == "imported")
            assert event.onset == 1700000000223456
            assert event.attributes["eegdb_original_source"] == "quality_detector"
            assert migrate_study(source, tcp, sid, manifest) == result
            query_for(tcp).update_quality_annotation(target, imported["id"],
                                                       dict(imported, review_note="altered"))
            with pytest.raises(ValueError, match="altered"):
                migrate_study(source, tcp, sid, manifest)
        finally:
            tcp.delete_study(target)
