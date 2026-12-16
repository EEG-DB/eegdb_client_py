"""Read-only health checks and explicit job management for local and remote storage."""

from __future__ import annotations

import json
from threading import Event

from PyQt6.QtCore import QIODevice, QSaveFile, QTimer, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QMessageBox,
    QPlainTextEdit,
    QTableWidgetItem,
    QWidget,
)
from qfluentwidgets import BodyLabel, PrimaryPushButton, PushButton, SubtitleLabel, TableWidget

from ..page_layout import page_layout
from ...maintenance import Maintenance, summary
from ..workers import Worker


class MaintenancePage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("maintenancePage")
        self._window = window
        self._source = None
        self._api = None
        self._report = None
        self._jobs = {}
        self._cancel = None
        self._watch = None
        self._timer = QTimer(self)
        self._timer.setInterval(2500)
        self._timer.timeout.connect(self._poll)

        root = page_layout(self)
        root.setContentsMargins(24, 20, 24, 16)
        root.addWidget(SubtitleLabel("Database maintenance"))
        self.explanation = BodyLabel(
            "Quick checks inspect metadata and file references. Full checks also read local data blocks and verify checksums."
        )
        self.explanation.setWordWrap(True)
        root.addWidget(self.explanation)
        checks = QHBoxLayout()
        self.stats_button = PushButton("Statistics")
        self.stats_button.clicked.connect(lambda: self._run(self._api.stats))
        self.quick_button = PushButton("Quick check")
        self.quick_button.clicked.connect(lambda: self._check(True))
        self.full_button = PrimaryPushButton("Full check")
        self.full_button.clicked.connect(lambda: self._check(False))
        self.stop_button = PushButton("Stop check")
        self.stop_button.clicked.connect(self._stop)
        self.save_button = PushButton("Save JSON…")
        self.save_button.clicked.connect(self._save)
        for button in (self.stats_button, self.quick_button, self.full_button, self.stop_button):
            checks.addWidget(button)
        checks.addStretch()
        checks.addWidget(self.save_button)
        root.addLayout(checks)
        self.status = BodyLabel("Open a data source first.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        root.addWidget(self.status)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setPlaceholderText(
            "Select statistics or run a check. No files are repaired or deleted by a check."
        )
        root.addWidget(self.output, 2)

        jobs = QHBoxLayout()
        self.jobs_title = SubtitleLabel("Jobs")
        jobs.addWidget(self.jobs_title)
        jobs.addStretch()
        self.refresh_button = PushButton("Refresh list")
        self.refresh_button.clicked.connect(self._refresh)
        self.details_button = PushButton("Details")
        self.details_button.clicked.connect(self._details)
        self.resume_button = PushButton("Resume import")
        self.resume_button.clicked.connect(lambda: self._action("resume"))
        self.cancel_button = PushButton("Cancel job")
        self.cancel_button.clicked.connect(lambda: self._action("cancel"))
        for button in (
            self.refresh_button,
            self.details_button,
            self.resume_button,
            self.cancel_button,
        ):
            jobs.addWidget(button)
        root.addLayout(jobs)
        self.table = TableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Job ID", "Type", "Study", "Status", "Created"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._controls)
        self.table.cellDoubleClicked.connect(lambda *_: self._details())
        root.addWidget(self.table, 1)
        self.set_connected(False)

    def set_connected(self, connected):
        source = self._window.client if connected else None
        if source is not self._source:
            if self._cancel:
                self._cancel.set()
            self._watch_job(None)
            self._source = source
            self._api = Maintenance(self._window.query_client()) if connected else None
            self._report = None
            self.output.clear()
            self._list([])
            self.status.setText("Ready" if connected else "Open a data source first.")
        self.setEnabled(connected)
        self._controls()

    def _controls(self):
        local = self._api is not None and self._api.local
        available = self._api is not None and not self._window.is_busy()
        self.jobs_title.setText("Pending EDF / BDF imports" if local else "Server jobs")
        self.stop_button.setVisible(local)
        self.stop_button.setEnabled(self._cancel is not None and not self._cancel.is_set())
        self.resume_button.setVisible(local)
        self.save_button.setEnabled(available and self._report is not None)
        for button in (self.stats_button, self.quick_button, self.full_button, self.refresh_button):
            button.setEnabled(available)
        row = self._selected()
        self.details_button.setEnabled(available and row is not None)
        active = available and row is not None and row.get("status") in {"pending", "running"}
        self.resume_button.setEnabled(active and local)
        self.cancel_button.setEnabled(active)

    def _selected(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        return self._jobs.get(item.text()) if item else None

    def _list(self, rows):
        selected = self._selected()
        self._jobs = {row["job_id"]: row for row in rows}
        self.table.clearSelection()
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            study = row.get("study_id") or (row.get("params") or {}).get("study_id", "")
            state = row["status"]
            if state == "pending" and "last_record" in row:
                state += f" · record {row['last_record']}"
            for col, value in enumerate(
                (row["job_id"], row["type"], study, state, row.get("created_at", ""))
            ):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(i, col, item)
            if selected and row["job_id"] == selected["job_id"]:
                self.table.selectRow(i)
        self._controls()

    def _run(self, fn, *, listing=False, poll=False):
        if self._window.is_busy() or self._api is None:
            return
        source = self._source
        if not poll:
            self._watch_job(None)
            self.status.setText("Working…")
        self._window.set_busy(True)

        def run(on_progress):
            try:
                return fn()
            except InterruptedError:
                return None

        def finish(value, error=False):
            self._cancel = None
            self._window.set_busy(False)
            if self._source is not source:
                return
            if error or value is None:
                self.status.setText(value if error else "Check cancelled.")
                self._watch_job(None)
            elif listing:
                self._list(value)
                self.status.setText(f"{len(value)} jobs")
            else:
                self._show_result(value)
            self._controls()

        worker = Worker(run)
        worker.finished_value.connect(finish)
        worker.failed.connect(lambda message: finish(message, True))
        self._window.start_worker(worker)

    def _check(self, quick):
        api = self._api
        self._cancel = Event() if api.local else None
        cancel = self._cancel
        self._run(lambda: api.check(quick, cancel))

    def _stop(self):
        if self._cancel is not None:
            self._cancel.set()
            self.stop_button.setEnabled(False)
            self.status.setText("Stopping integrity check…")

    def _refresh(self):
        self._run(self._api.jobs, listing=True)

    def _details(self):
        if row := self._selected():
            api = self._api
            self._run(lambda: api.job(row["job_id"]))

    def _action(self, action):
        row = self._selected()
        if not row:
            return
        api = self._api
        if action == "resume":
            message = f"Resume job {row['job_id']} and write more data to study {row['study_id']}?"
        elif api.local:
            message = (
                f"Cancel import {row['job_id']}? This deletes partial study {row['study_id']}, "
                "removes the resume job and can remove its managed source file. This cannot be undone."
            )
        else:
            message = f"Request cancellation of server job {row['job_id']} ({row['type']})?"
        if (
            QMessageBox.question(
                self,
                "Confirm job action",
                message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        fn = api.resume if action == "resume" else api.cancel
        self._run(lambda: fn(row))

    def _watch_job(self, job_id):
        self._watch = job_id
        if job_id:
            self._timer.start()
        else:
            self._timer.stop()

    def _poll(self):
        if self._watch and self.isVisible() and not self._window.is_busy():
            api, job_id = self._api, self._watch
            self._run(lambda: api.job(job_id), poll=True)

    def _show_result(self, data):
        self._report = data
        text = json.dumps(data, ensure_ascii=False, indent=2)
        if len(text) > 100000:
            text = text[:100000] + "…\nPreview truncated. Save JSON for the full report."
        self.output.setPlainText(text)
        self.status.setText(summary(data))
        if "job_id" not in data:
            return
        job_id = data["job_id"]
        rows = [row for key, row in self._jobs.items() if key != job_id]
        if not self._api.local or data["status"] == "pending":
            rows.insert(0, data)
        self._list(rows)
        if not self._api.local and data.get("status") in {"pending", "running"}:
            self._watch_job(job_id)
        else:
            self._watch_job(None)

    def _save(self):
        filename, _ = QFileDialog.getSaveFileName(
            self, "Save report", "eegdb-report.json", "JSON (*.json)"
        )
        if not filename:
            return
        data = json.dumps(self._report, ensure_ascii=False, indent=2).encode()
        file = QSaveFile(filename)
        if (
            not file.open(QIODevice.OpenModeFlag.WriteOnly)
            or file.write(data) != len(data)
            or not file.commit()
        ):
            self.status.setText(f"Could not save report. {file.errorString()}")
            return
        self.status.setText(f"Saved {filename}")
