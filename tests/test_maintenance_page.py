import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget

from eegdb_client.maintenance import Maintenance, summary
from eegdb_client.ui.pages.maintenance_page import MaintenancePage

_app = QApplication.instance() or QApplication([])


class Native:
    def __init__(self):
        self.pending = [dict(job_id="job", study_id="partial", last_record=5, created_at="2025")]
        self.canceled = []

    def list_studies(self):
        return ["partial"]

    def list_edf_import_jobs(self):
        return self.pending

    def cancel_edf_import(self, job_id):
        self.canceled.append(job_id)

    def resume_edf_import(self, job_id):
        return dict(complete=True)

    def check_integrity(self, quick, cancel_event):
        if cancel_event.is_set():
            raise InterruptedError()
        return dict(ok=True, studies=1, verified_checksum_blocks=0 if quick else 5)


class Remote:
    def __init__(self):
        self.state = "running"

    def admin_check(self, quick, async_job):
        assert not quick and async_job
        return self.get_job("j")

    def list_jobs(self):
        return dict(jobs=[self.get_job("j")])

    def get_job(self, job_id):
        assert job_id == "j"
        data = dict(job_id=job_id, type="check", status=self.state)
        if self.state == "completed":
            data["result"] = dict(
                check=dict(ok=False, issues=[{"message": "missing"}], missing_sstables=1)
            )
        return data

    def cancel_job(self, job_id):
        self.state = "canceled"
        return self.get_job(job_id)


class Host(QWidget):
    busy = False
    delay = False

    def __init__(self, client):
        super().__init__()
        self.client = client
        self.page = MaintenancePage(self)
        self.page.set_connected(True)

    def is_busy(self):
        return self.busy

    def query_client(self):
        return self.client

    def set_busy(self, busy):
        self.busy = busy
        self.page.set_connected(True)

    def start_worker(self, worker):
        self.worker = worker
        if not self.delay:
            worker.run()


def local(path):
    return SimpleNamespace(client=SimpleNamespace(path=path), storage=Native())


def test_counts_and_revalidates_import_before_actions(tmp_path):
    (tmp_path / "wal").mkdir()
    (tmp_path / "wal" / "log").write_bytes(b"abcde")
    (tmp_path / ".eegdb-client.lock").write_bytes(b"xx")
    api = Maintenance(local(tmp_path))
    stats = api.stats()
    assert stats["bytes"] == 5 and stats["files"] == 1
    assert stats["studies"] == 1 and stats["pending_edf_imports"] == 1
    row = api.jobs()[0]
    assert api.resume(row)["status"] == "completed"
    api.query.storage.pending[0]["last_record"] = 6
    with pytest.raises(ValueError, match="changed"):
        api.cancel(row)
    assert not api.query.storage.canceled


def test_cancellation_requires_explicit_confirmation(tmp_path, monkeypatch):
    source = local(tmp_path)
    host = Host(source)
    page = host.page
    page._refresh()
    page.table.selectRow(0)
    assert page.cancel_button.isEnabled()

    def refuse(parent, title, text, *args):
        assert "partial study partial" in text
        assert args[-1] == QMessageBox.StandardButton.No
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", refuse)
    page._action("cancel")
    assert source.storage.canceled == []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    page._action("cancel")
    assert source.storage.canceled == ["job"] and page.table.rowCount() == 0
    host.close()


def test_stop_local_check_and_clear_on_disconnect(tmp_path):
    host = Host(local(tmp_path))
    host.delay = True
    page = host.page
    page._check(False)
    assert page.stop_button.isEnabled() and not page.quick_button.isEnabled()
    page._stop()
    host.worker.run()
    assert not host.busy and "cancelled" in page.status.text()
    host.delay = False
    page._check(True)
    assert "0 checksums" in page.status.text()
    page._check(False)
    assert "5 checksums" in page.status.text()
    page.set_connected(False)
    assert page._report is None and not page.output.toPlainText()
    host.close()


def test_remote_status_follows_job_and_distinguishes_failed_integrity():
    source = Remote()
    host = Host(source)
    page = host.page
    page._check(False)
    assert page._watch == "j" and page.table.rowCount() == 1
    source.state = "completed"
    page.table.selectRow(0)
    page._details()
    assert page._watch is None
    assert "1 missing" in summary(page._report)
    assert "Integrity errors" in page.status.text()
    assert not page.cancel_button.isEnabled()
    page._refresh()
    assert page.table.rowCount() == 1
    host.close()


def test_remote_job_cancellation():
    api = Maintenance(Remote())
    row = api.jobs()[0]
    assert api.cancel(row)["status"] == "canceled"
    with pytest.raises(ValueError, match="finished"):
        api.cancel(row)
