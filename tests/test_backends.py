import os

import pytest

from eegdb_client.backends import query_for
from eegdb_client.models import ChannelDef, Event
from eegdb_client.transport.storage_client import EEGDBStorageClient


def test_local_signal_and_quality(tmp_path):
    lib = os.getenv("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("requires native storage")
    with EEGDBStorageClient(tmp_path, library_path=lib) as db:
        with pytest.raises(RuntimeError, match="lock"):
            EEGDBStorageClient(tmp_path, library_path=lib).connect()
        sid = db.create_study("gaps", [ChannelDef(name, cid, 100).to_dict()
                                       for cid, name in enumerate(["Cz", "Fz"])])
        for cid in [0, 1]:
            db.write_batch(sid, cid, 1, 1, [5 + cid, 8])
            db.write_batch(sid, cid, 1, 8, [10])
        db.write_events(sid, [Event(20, type="stimulus", code="S")])
        query = query_for(db)
        result = query.query_channels(sid, [1], idx_start=2, idx_end=9, references=[0])
        assert result["channels"][0]["samples"] == [0, 0]
        assert result["channels"][0]["spans"] == [{"start": 2, "end": 3}, {"start": 8, "end": 9}]
        assert query.query_channel(sid, 1, idx_start=0, idx_end=3, physical=True)["samples"] == [6, 8]
        assert query.query_events(sid, code="S")["count"] == 1
        mark = query.add_quality_annotation(sid, dict(channel_id=0, start_index=1, end_index=3,
             severity="bad", type="flatline", source="manual", confidence=1))
        assert query.query_quality(sid, channel=0, start=10000, end=30000)["annotations"]
        query.delete_quality_annotation(sid, mark["id"])
        assert not query.query_quality(sid)["annotations"]
    with EEGDBStorageClient(tmp_path, library_path=lib) as reopened:
        assert reopened.get_study(sid)["name"] == "gaps"


@pytest.fixture(scope="module")
def desktop_app():
    pytest.importorskip("qfluentwidgets")
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_profile_without_credentials(tmp_path, monkeypatch, desktop_app):
    pytest.importorskip("qfluentwidgets")
    from PyQt6.QtWidgets import QWidget
    from PyQt6.QtCore import QSettings
    from eegdb_client.ui.pages import connect_page

    settings = QSettings(str(tmp_path / "test.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(connect_page, "QSettings", lambda *_: settings)

    class Window(QWidget):
        client = None

        def is_connected(self):
            return False

        is_busy = is_connected

    win = Window()
    page = connect_page.ConnectPage(win)
    page.profile.setCurrentText("lab")
    page.password_edit.setText("never-save")
    page._save_settings()
    assert "never-save" not in str([settings.value(k) for k in settings.allKeys()])
    page.mode.setCurrentIndex(1)
    page.path.setText(str(tmp_path / "new-db"))
    assert isinstance(page._build_client(), EEGDBStorageClient)
    page.path.setText(str(tmp_path))
    settings.sync()
    with pytest.raises(ValueError):
        page._build_client()
    win.close()
    desktop_app.processEvents()


def test_remote_credentials_checked_before_worker(tmp_path, monkeypatch, desktop_app):
    pytest.importorskip("qfluentwidgets")
    from unittest.mock import Mock
    from PyQt6.QtCore import QSettings
    from PyQt6.QtWidgets import QWidget
    from eegdb_client.ui.pages import connect_page, transfer_page

    settings = QSettings(str(tmp_path / "connect.ini"), QSettings.Format.IniFormat)
    monkeypatch.setattr(connect_page, "QSettings", lambda *_: settings)
    window = QWidget()
    window.is_connected = window.is_busy = lambda: False
    window.set_busy = Mock()
    window.start_worker = Mock()
    window.require_client = Mock(return_value=object())
    page = connect_page.ConnectPage(window)
    target = transfer_page.TransferPage(window)
    target.backend.setCurrentIndex(1)
    target.host.setText("localhost")
    target.study.setText("record")
    target.manifest.setText(str(tmp_path / "manifest.json"))
    target._start = Mock()
    error = Mock()
    monkeypatch.setattr(connect_page.InfoBar, "error", error)
    dial = Mock()
    monkeypatch.setattr("socket.create_connection", dial)
    for username, password, field in [
        ("", "", "username"), ("  ", "secret", "username"),
        ("user", "", "password"), ("user", "   ", "password"),
    ]:
        page.username_edit.setText(username)
        page.password_edit.setText(password)
        page._connect()
        assert field in error.call_args.kwargs["content"]
        target.username.setText(username)
        target.password.setText(password)
        target._copy()
        assert field in target.output.toPlainText()
    window.start_worker.assert_not_called()
    target._start.assert_not_called()
    dial.assert_not_called()
    page.username_edit.setText(" user ")
    page.password_edit.setText(" secret ")
    client = page._build_client()
    assert (client.username, client.password) == ("user", " secret ")
    window.close()
    desktop_app.processEvents()
