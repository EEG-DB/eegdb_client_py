import os
import time

import numpy as np
import pytest


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    lib = os.getenv("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("requires native storage")
    pytest.importorskip("qfluentwidgets")
    from PyQt6 import sip
    from PyQt6.QtWidgets import QApplication
    from eegdb_client.ui.main_window import MainWindow
    from eegdb_client.transfer import tasks
    from eegdb_client.transport import EEGDBStorageClient

    monkeypatch.setattr(tasks, "user_state_path", lambda *a, **k: tmp_path / "history")
    app = QApplication.instance() or QApplication([])
    w = MainWindow()
    client = EEGDBStorageClient(tmp_path / "db", library_path=lib)
    client.connect()
    w.set_client(client)
    w.show()

    def idle():
        end = time.monotonic() + 15
        app.processEvents()
        while w.is_busy() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert not w.is_busy()

    try:
        yield w, idle
    finally:
        w.task_page.pause_all()
        idle()
        w.close()
        app.processEvents()
        sip.delete(w)


def test_desktop_transfer_and_map(desktop, tmp_path, monkeypatch):
    from PyQt6.QtWidgets import QFileDialog
    import pyedflib
    from eegdb_client.transport import EEGDBStorageClient

    w, idle = desktop
    source = tmp_path / "recording.edf"
    values = np.arange(3200, dtype=np.int32)
    pyedflib.highlevel.write_edf_quick(str(source), values, sfreq=128, digital=True)
    w.upload_page.file_edit.setText(str(source))
    w.upload_page._start_upload()
    page = w.task_page
    assert page.active and not w.connect_page.disconnect_btn.isEnabled()
    assert page.isEnabled() and page.parallel.maximum() == 1
    idle()
    job, = page.tasks
    assert job.state == "Done", page.messages
    sid = job.result
    w.browse_page._fill_table([w.client.get_study(sid)])
    w.browse_page.study_table.selectRow(0)
    w.browse_page.fmt_combo.setCurrentText("npz")
    path = str(tmp_path / "output.npz")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (path, ""))
    w.browse_page._start_download()
    idle()
    assert page.tasks[-1].state == "Done", page.messages
    with np.load(path) as data:
        np.testing.assert_array_equal(data["ch_0"], values)
    w.quality_page.report(False)
    idle()
    assert w.quality_page.rows, w.quality_page.status.text()
    w.quality_page._show_study(0, 0)
    idle()
    assert w.quality_page.grid.item(0, 0), w.quality_page.status.text()
    w.quality_page._jump(0, 0)
    idle()
    assert w.waveform_page.view.study_id == sid
    w.set_client(None)
    assert not page.tasks
    db = EEGDBStorageClient(tmp_path / "db", library_path=os.environ["EEGDB_MEG_TEST_STORAGE_LIB"])
    db.connect()
    w.set_client(db)
    assert [j.result for j in page.tasks] == [sid, path]


def test_desktop_stop_and_retry(desktop, tmp_path, monkeypatch):
    from eegdb_client.ui.pages import task_page
    from eegdb_client.transfer.tasks import Interrupted, Task

    w, idle = desktop
    page = w.task_page

    def blocked(client, store, task, stop, rate, progress):
        if stop.wait(4):
            raise Interrupted()
        raise RuntimeError("transfer not stopped")

    monkeypatch.setattr(task_page, "run_task", blocked)
    page.enqueue([Task("Upload", str(tmp_path / n)) for n in ["a", "b"]])
    page.pause_all()
    idle()
    assert [t.state for t in page.tasks] == ["Paused", "Paused"]
    page.table.selectRow(0)
    page._stop("Cancelled")
    monkeypatch.setattr(task_page, "run_task", lambda *_: "ok")
    page.table.selectRow(1)
    page._resume()
    idle()
    assert [t.state for t in page.tasks] == ["Cancelled", "Done"]
    assert w.connect_page.disconnect_btn.isEnabled()
