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
    from PyQt6.QtCore import QSettings
    from eegdb_client.ui import main_window
    from eegdb_client.ui.pages import connect_page

    settings = QSettings(str(tmp_path / "studio.ini"), QSettings.Format.IniFormat)
    for module in (main_window, connect_page):
        monkeypatch.setattr(module, "QSettings", lambda *_: settings)
    shell = MainWindow()
    client = EEGDBStorageClient(tmp_path / "db", library_path=lib)
    client.connect()
    w = shell.add_database(client)
    shell.show()

    def busy():
        return shell._opening or any(db.is_busy() for db in shell.databases.values())

    def idle():
        end = time.monotonic() + 15
        app.processEvents()
        while busy() and time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)
        app.processEvents()
        assert not busy()

    idle()
    try:
        yield w, idle
    finally:
        for db in shell.databases.values():
            db.task_page.pause_all()
        idle()
        shell.close()
        app.processEvents()
        sip.delete(shell)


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
    assert page.active
    w.shell.close_tab(w.shell.tabs.indexOf(w))
    assert w.client.is_connected
    assert page.isEnabled() and page.parallel.maximum() == 1
    idle()
    job, = page.tasks
    assert job.state == "Done", page.messages
    sid = job.result
    w.switchTo(w.browse_page)
    idle()
    assert w.browse_page.study_table.rowCount() == 1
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
    assert w.studies[sid].wave.view.study_id == sid
    shell = w.shell
    shell.close_tab(shell.tabs.indexOf(w))
    assert not w.client.is_connected
    assert not page.tasks
    db = EEGDBStorageClient(tmp_path / "db", library_path=os.environ["EEGDB_MEG_TEST_STORAGE_LIB"])
    db.connect()
    reopened = shell.add_database(db)
    idle()
    assert [j.result for j in reopened.task_page.tasks] == [sid, path]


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
    assert not w.is_busy()


def test_switch_study_clears_previous_targets(desktop, tmp_path):
    from eegdb_client.transport import EEGDBStorageClient

    w, idle = desktop
    browse, transfer = w.browse_page, w.transfer_page
    browse._fill_table([{"study_id": "a"}, {"study_id": "b"}])
    browse.study_table.selectRow(0)
    transfer.set_selection("a", [2], 128, 200)
    transfer.filename.setText("a.npz")
    browse.study_table.selectRow(1)
    assert transfer.study.text() == "b"
    assert not any(f.text() for f in [transfer.channel_ids, transfer.left, transfer.right,
                                       transfer.filename])
    browse._fill_table([{"study_id": "c"}, {"study_id": "d"}])
    assert not browse._selected_studies()
    w.quality_page.study.setText("old")
    w.upload_page.file_edit.setText("old.edf")
    new = EEGDBStorageClient(tmp_path / "different", library_path=os.environ["EEGDB_MEG_TEST_STORAGE_LIB"])
    new.connect()
    other = w.shell.add_database(new)
    idle()
    assert w.client.is_connected and new.is_connected
    assert not other.transfer_page.study.text() and not other.quality_page.study.text()
    assert not other.upload_page.file_edit.text()
    assert w.upload_page.file_edit.text() == "old.edf"


def record(client, sid):
    from eegdb_client.models import ChannelDef
    client._store().create_study({"study_id": sid, "name": "Recording",
                                  "channels": [ChannelDef("C3", 0, 128).to_dict()]})
    client.write_batch(sid, 0, 1, 0, np.arange(1280, dtype=np.int16))
    client.flush_study(sid)


def test_navigate_small_work_area(desktop):
    from PyQt6.QtWidgets import QScrollArea

    db, idle = desktop
    record(db.client, "a")
    tab = db.show_study("a")
    idle()
    window = db.shell
    window.resize(800, 600)
    idle()
    assert window.width() <= 800 and window.height() <= 600
    for page in (tab.review, tab.wave, db.transfer_page):
        if page is db.transfer_page:
            db.switchTo(page)
        else:
            tab.setCurrentWidget(tab.split if page is tab.wave else page)
        idle()
        scroll = page.findChild(QScrollArea)
        assert scroll.widget().minimumSizeHint().height() <= (
            scroll.viewport().height() + scroll.verticalScrollBar().maximum()
        )


def test_two_sources_same_study_id(desktop, tmp_path, monkeypatch):
    from eegdb_client.transport import EEGDBStorageClient
    from eegdb_client.ui.waveform_plot import Selection
    from PyQt6.QtWidgets import QInputDialog

    db, idle = desktop
    shell = db.shell
    record(db.client, "s")
    record(db.client, "second")
    lib = os.environ["EEGDB_MEG_TEST_STORAGE_LIB"]
    monkeypatch.setenv("EEGDB_STORAGE_LIB", lib)
    with EEGDBStorageClient(tmp_path / "other", library_path=lib) as source:
        record(source, "s")
    assert shell.add_root(tmp_path)
    root = shell.tree.topLevelItem(0)
    assert root.childCount() == 2
    shell.activate(root.child(1), 0)
    idle()
    other = shell.active_database()
    assert other is not db
    assert other.browse_page.study_table.rowCount() == 1
    tabs = db.transfer_page.tabs
    assert [tabs.tabText(i) for i in range(tabs.count())] == ["Export range", "BIDS EEG"]
    a = db.show_study("s")
    idle()
    a.labels_button.click()
    idle()
    monkeypatch.setattr(QInputDialog, "getText", lambda *_: ("test", True))
    panel = a.research
    panel.create()
    idle()
    a.wave.plot.selection = Selection(0, 64, 65)
    panel.name.setText("Point")
    panel.add()
    idle()
    assert panel.labels[0]["start_us"] == panel.labels[0]["end_us"] == 500000
    a.wave.plot.selection = Selection(0, 128, 256)
    panel.name.setText("Span")
    panel.add()
    idle()
    panel.save_revision()
    idle()
    assert panel.current["revision"] == 2
    assert panel.labels[1]["end_us"] == 2000000
    a.setCurrentIndex(1)
    assert (a.analysis.start.text(), a.analysis.end.text()) == ("128", "256")
    db.show_study("second")
    idle()
    b = other.show_study("s")
    idle()
    assert b is not a and not b.wave.plot.selection
    assert shell.tabs.tabText(shell.tabs.indexOf(a)) != shell.tabs.tabText(shell.tabs.indexOf(b))
    assert not other.client._store().annotation_history("s")
    assert db.show_study("s") is a
    assert a.wave.plot.selection == Selection(0, 128, 256)
    shell.close_tab(shell.tabs.indexOf(db))
    assert not db.client.is_connected and other.client.is_connected
    assert shell.tabs.indexOf(a) == -1 and shell.tabs.indexOf(b) != -1


def test_local_annotation_working_set_and_history(desktop, monkeypatch):
    from PyQt6.QtWidgets import QMessageBox
    from eegdb_client.annotations import Annotations
    from eegdb_client.models import ChannelDef
    from eegdb_client.transport import EEGDBStorageClient

    db, idle = desktop
    shell = db.shell
    path = db.client.path
    channels = [ChannelDef("F3", 0, 128), ChannelDef("F4", 1, 256)]
    sid = db.client.create_study("EEG", [ch.to_dict() for ch in channels])
    for channel in (0, 1):
        db.client.write_batch(sid, channel, 1, 0, np.arange(2560, dtype=np.int16))
    db.client.flush_study(sid)
    api = Annotations(db.client, sid)
    first = api.create("Sleep", [dict(label="N2", channel_id=1, start_us=2000000, end_us=2500000)])
    key = first["set_id"]
    api.update_label(key, dict(first["labels"][0], label="N3"))
    extra = api.add_label(key, dict(label="test", start_us=0, end_us=0))
    api.delete_label(key, extra["label_id"])
    shell.close_tab(shell.tabs.indexOf(db))
    new = EEGDBStorageClient(path, library_path=os.environ["EEGDB_MEG_TEST_STORAGE_LIB"])
    new.connect()
    reopened = shell.add_database(new)
    idle()
    tab = reopened.show_study(sid)
    idle()
    tab.labels_button.click()
    idle()
    panel = tab.research
    assert [label["label"] for label in panel.labels] == ["N3"]
    tab.wave._reload(chosen=[0])
    idle()
    assert [c.id for c in tab.wave.view.channels] == [0]
    panel.jump(panel.list.item(0))
    idle()
    assert tab.wave.view.raw[0].channel.id == 1
    assert tab.wave.view.start == 1.5
    panel.save_revision()
    idle()
    index = panel.history.findData(1)
    panel.history.setCurrentIndex(index)
    panel.preview(index)
    idle()
    assert not panel.editor.isEnabled() and panel.labels[0]["label"] == "N2"
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    panel.restore_revision()
    idle()
    assert panel.current["revision"] == 3 and panel.editor.isEnabled()
    assert panel.api.get(key, 2)["labels"][0]["label"] == "N3"
    assert panel.api.working(key)[0]["label"] == "N2"
