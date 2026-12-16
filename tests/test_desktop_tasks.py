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


def test_switch_study_clears_previous_targets(desktop, tmp_path):
    from eegdb_client.transport import EEGDBStorageClient

    w, idle = desktop
    browse, review, transfer = w.browse_page, w.review_page, w.transfer_page
    browse._fill_table([{"study_id": "a"}, {"study_id": "b"}])
    browse.study_table.selectRow(0)
    review.start.setValue(128)
    review.end.setValue(200)
    review.plot.set_series([1, 2, 3])
    review.summary.setPlainText("a results")
    transfer.set_selection("a", [2], 128, 200)
    transfer.filename.setText("a.npz")
    transfer.manifest.setText("a.json")
    browse.study_table.selectRow(1)
    assert review._selection() == ("b", 0, 0, 4096, "")
    assert not review.plot._x and not review.summary.toPlainText()
    assert transfer.study.text() == "b"
    assert not any(f.text() for f in [transfer.channel_ids, transfer.left, transfer.right,
                                       transfer.filename, transfer.manifest])
    browse._fill_table([{"study_id": "c"}, {"study_id": "d"}])
    assert not browse._selected_studies()
    w.quality_page.study.setText("old")
    w.upload_page.file_edit.setText("old.edf")
    new = EEGDBStorageClient(tmp_path / "different", library_path=os.environ["EEGDB_MEG_TEST_STORAGE_LIB"])
    new.connect()
    w.set_client(new)
    idle()
    assert not transfer.study.text() and not w.quality_page.study.text()
    assert not w.upload_page.file_edit.text() and not review.study_edit.text()


def test_navigate_small_work_area(desktop):
    from PyQt6.QtWidgets import QScrollArea

    window, idle = desktop
    window.resize(800, 600)
    idle()
    assert window.width() <= 800 and window.height() <= 600
    for page in (window.review_page, window.transfer_page, window.waveform_page):
        window.switchTo(page)
        idle()
        scroll = page.findChild(QScrollArea)
        assert scroll.widget().minimumSizeHint().height() <= (
            scroll.viewport().height() + scroll.verticalScrollBar().maximum()
        )
