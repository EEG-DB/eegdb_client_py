from pathlib import Path

import pytest

from eegdb_client.catalog import database_paths, new_database_path


def test_local_catalog_is_shallow_and_read_only(tmp_path):
    for name in ("z", "Beta", "nested/sub"):
        meta = tmp_path / name / "meta"
        meta.mkdir(parents=True)
        (meta / "meta.db").touch()
    (tmp_path / "accounts").mkdir()
    (tmp_path / "accounts/meta.db").touch()
    before = set(tmp_path.rglob("*"))
    assert database_paths(tmp_path) == [tmp_path / "Beta", tmp_path / "z"]
    assert database_paths(tmp_path / "z") == [tmp_path / "z"]
    assert before == set(tmp_path.rglob("*"))
    with pytest.raises(ValueError):
        new_database_path(tmp_path / "z", "nested")


def test_new_local_database_must_be_a_new_child(tmp_path):
    for invalid in ["", " ", "..", ".", "../other", "a/b", "a\\b", "/tmp/data", "a:b"]:
        with pytest.raises(ValueError):
            new_database_path(tmp_path, invalid)
    target = new_database_path(tmp_path, " Test ")
    assert target == Path(tmp_path) / "Test" and target.is_dir()
    assert database_paths(tmp_path) == []
    with pytest.raises(FileExistsError):
        new_database_path(tmp_path, "Test")
