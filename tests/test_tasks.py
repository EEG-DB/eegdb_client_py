import os
from threading import Event

import numpy as np
import pytest

from eegdb_client.models import ChannelDef, SourceFile
from eegdb_client.transfer import tasks
from eegdb_client.transport import EEGDBStorageClient, EEGDBTCPClient


def test_recover_tasks_without_login_data(tmp_path):
    tcp = EEGDBTCPClient("host", 42, username="alice", password="hide-me", access_token="token-secret")
    store = tasks.TaskStore(tcp, tmp_path)
    job = tasks.Task("Upload", str(tmp_path / "sample.edf"), state="Running")
    store.save(job)
    path = store.root / f"{job.uid}.json"
    assert all(secret not in path.read_text() for secret in ["alice", "hide-me", "token-secret"])
    with pytest.raises(ValueError):
        store.forget(job)
    (store.root / "broken.json").write_text("{")
    restored, = store.load()
    assert restored.state == "Paused" and store.errors
    tcp.database = "another"
    assert not tasks.TaskStore(tcp, tmp_path).load()
    with pytest.raises(ValueError, match="original"):
        tasks.run_task(tcp, store, restored, Event(), 0, None)
    store.forget(restored)
    assert not path.exists()


@pytest.mark.parametrize("remote", [False, True])
def test_pause_and_resume(tmp_path, monkeypatch, remote):
    lib = os.getenv("EEGDB_MEG_TEST_STORAGE_LIB")
    port = os.getenv("EEGDB_MEG_TEST_TCP_PORT")
    if not (port if remote else lib):
        pytest.skip("requires native storage or a dedicated TLS server")
    client = (EEGDBTCPClient("127.0.0.1", int(port), tls_verify=False) if remote else
              EEGDBStorageClient(tmp_path / "db", library_path=lib))
    path = tmp_path / "source.edf"
    path.touch()
    data = np.arange(9112, dtype=np.int16)
    monkeypatch.setattr(tasks, "load_source_file", lambda p: SourceFile(
        p, "edf", "queue", [ChannelDef("Cz", 0, 512)], channel_data={0: data}))
    stop = Event()

    def pause_once(job, prefix):
        def interrupt(message, fraction):
            if message.startswith(prefix):
                stop.set()
        with pytest.raises(tasks.Interrupted):
            tasks.run_task(client, store, job, stop, 0, interrupt)
        assert (store.root / job.uid).is_dir()
        stop.clear()
        return tasks.run_task(client, store, job, stop, 1, lambda *_: None)

    with client:
        store = tasks.TaskStore(client, tmp_path)
        sid = pause_once(tasks.Task("Upload", str(path)), "Window 1")
        try:
            output = tmp_path / "result.npz"
            job = tasks.Task("Download", str(output), study_id=sid, fmt="npz")
            assert pause_once(job, "Reading channel") == str(output)
            with np.load(output) as values:
                np.testing.assert_array_equal(values["ch_0"], data)
            with pytest.raises(FileExistsError):
                tasks.run_task(client, store, job, stop, 0, lambda *_: None)
            assert client.is_connected
        finally:
            client.delete_study(sid)
