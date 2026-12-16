import hashlib
import io
import json
import os

import numpy as np
import pytest

from eegdb_client import EEGDBQueryClient
from eegdb_client.duplicates import check_duplicates
from eegdb_client.models import ChannelDef, SourceFile
from eegdb_client.upload.pipeline import upload_source_file


def test_duplicate_check_composes_database_scoped_batches(monkeypatch):
    client = EEGDBQueryClient("https://example.test", database="lab", access_token="secret")
    payloads = []
    source, signal = "a" * 64, "b" * 64
    rows = [
        dict(study_id="a", source_sha256=source, signal_sha256=signal, samples=4),
        dict(study_id="b", signal_sha256=signal, samples=4),
        dict(study_id="c", source_sha256=source, signal_sha256="c" * 64, samples=4),
        dict(study_id="d", signal_sha256="d" * 64, samples=0),
        dict(study_id="e", signal_sha256="d" * 64, samples=0),
    ]

    def send(request):
        assert request.get_header("Authorization") == "Bearer secret"
        base = "https://example.test/api/v1/databases/lab"
        if request.get_method() == "GET":
            assert request.full_url == base + "/studies"
            return io.BytesIO(b'{"study_ids":["a","c","d","b","e"]}')
        assert request.get_method() == "POST"
        assert request.full_url == base + "/duplicates/check"
        body = json.loads(request.data)
        assert body["mode"] == "both"
        payloads.append(body["study_ids"])
        row_by_id = {row["study_id"]: row for row in rows}
        response = {
            "mode": "both", "fingerprint_version": "eegdb-signal-v1",
            "fingerprints": [row_by_id[sid] for sid in body["study_ids"]],
        }
        return io.BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(client, "_open", send)
    report = check_duplicates(client, batch_size=2)
    assert payloads == [["a", "c"], ["d", "b"], ["e"]]
    assert report["file_duplicates"] == [dict(sha256=source, study_ids=["a", "c"])]
    assert report["signal_duplicates"] == [dict(sha256=signal, study_ids=["a", "b"])]


def test_duplicate_check_rejects_inconsistent_versions(monkeypatch):
    client = EEGDBQueryClient()
    monkeypatch.setattr(client, "list_studies", lambda: {"study_ids": None})
    assert check_duplicates(client)["fingerprints"] == []
    for ids in ("a", ["a", "a"], [""]):
        with pytest.raises(ValueError, match="study"):
            check_duplicates(client, ids)
    with pytest.raises(ValueError, match="batch_size"):
        check_duplicates(client, ["a"], batch_size=33)
    with pytest.raises(ValueError, match="mode"):
        check_duplicates(client, ["a"], mode="person")

    def response(method, path, *, body):
        sid = body["study_ids"][0]
        return {"mode": "file", "fingerprint_version": sid, "fingerprints": [{"study_id": sid}]}

    monkeypatch.setattr(client, "_request", response)
    with pytest.raises(ValueError, match="version"):
        check_duplicates(client, ["a", "b"], mode="file", batch_size=1)


def test_upload_sends_source_bytes_digest_and_checks_it_on_resume(tmp_path):
    path = tmp_path / "test.edf"
    raw = b"header" + bytes(1 << 20) + b"data"
    path.write_bytes(raw)
    stat = path.stat()
    checkpoint = tmp_path / "transfer.json"

    class Client:
        def create_study(self, *args, **kwargs):
            self.source = kwargs["source_file"]
            return "id"

        def write_batch(self, *args):
            raise ConnectionError("interrupted")

        def get_study_for_download(self, sid):
            return {"source_file": self.source}

    client = Client()

    def upload():
        source = SourceFile(str(path), "edf", "test", [ChannelDef("Cz", 0, 256)],
                            channel_data={0: np.arange(3, dtype=np.int16)})
        upload_source_file(client, source, checkpoint_path=checkpoint)

    with pytest.raises(ConnectionError):
        upload()
    assert client.source["sha256"] == hashlib.sha256(raw).hexdigest()
    assert client.source["size_bytes"] == len(raw)
    # A changed file can still have exactly the same length and mtime.
    path.write_bytes(raw[:-1] + b"b")
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(ValueError, match="SHA-256"):
        upload()
