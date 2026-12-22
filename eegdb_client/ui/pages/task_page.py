"""Desktop transfer queue. Only the GUI thread mutates the job list and history."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event
from time import monotonic

from PyQt6.QtCore import QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QHBoxLayout, QHeaderView, QMessageBox,
    QTableWidgetItem, QWidget,
)
from qfluentwidgets import BodyLabel, PushButton, SpinBox, SubtitleLabel, TableWidget, TextEdit

from ..page_layout import page_layout
from ...transfer.tasks import Interrupted, TaskStore, run_task
from ...transport.storage_client import EEGDBStorageClient


class TransferThread(QThread):
    progress = pyqtSignal(str, float)

    def __init__(self, client, store, task, rate):
        super().__init__()
        self.client, self.store, self.task, self.rate = client, store, task, rate
        self.stop = Event()
        self.requested = "Paused"
        self.outcome = "Failed"
        self.message = ""
        self.last_update = 0

    def report(self, message, fraction):
        now = monotonic()
        if now - self.last_update >= 0.1 or fraction >= 1:
            self.progress.emit(message, fraction)
            self.last_update = now

    def run(self):
        try:
            self.message = run_task(
                self.client, self.store, self.task, self.stop, self.rate, self.report,
            )
            self.outcome = "Done"
        except Interrupted:
            self.outcome = self.requested
        except Exception as exc:
            self.message = str(exc) or type(exc).__name__


class TaskPage(QWidget):
    studies_changed = pyqtSignal()

    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("taskPage")
        self.host = window
        self.source = self.store = None
        self.tasks = []
        self.active = {}
        self.messages = {}
        layout = page_layout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.addWidget(SubtitleLabel("Tasks"))
        layout.addWidget(BodyLabel(
            "Add files in Upload or select studies in Browse. Existing files are protected."
        ))
        options = QHBoxLayout()
        self.parallel, self.rate = SpinBox(), SpinBox()
        self.parallel.setRange(1, 4)
        self.rate.setRange(0, 1024)
        options.addWidget(BodyLabel("Parallel transfers"))
        options.addWidget(self.parallel)
        options.addWidget(BodyLabel("MiB/s per new task (0 = unlimited)"))
        options.addWidget(self.rate)
        options.addStretch()
        layout.addLayout(options)
        self.table = TableWidget()
        self.table.setColumnCount(5)
        self.table.setHorizontalHeaderLabels(["Action", "File", "Study", "State", "Progress"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(2, 175)
        self.table.itemSelectionChanged.connect(self._details)
        layout.addWidget(self.table, 1)
        self.detail = TextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(100)
        layout.addWidget(self.detail)
        actions = QHBoxLayout()
        for text, callback in (
            ("Pause", lambda: self._stop("Paused")),
            ("Resume / Retry", self._resume),
            ("Cancel", lambda: self._stop("Cancelled")),
            ("Pause all", self.pause_all),
            ("Remove history…", self._remove),
        ):
            button = PushButton(text)
            button.clicked.connect(callback)
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        self.status = BodyLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

    def set_connected(self, connected):
        client = self.host.client if connected else None
        self.setEnabled(connected and (bool(self.active) or not self.host.is_busy()))
        if client is self.source:
            return
        self.source = client
        self.store = TaskStore(client) if client else None
        self.messages.clear()
        self.status.clear()
        self.detail.clear()
        self.tasks = self.store.load() if self.store else []
        if self.store and self.store.errors:
            self.status.setText("Unreadable history: " + self.store.errors[0])
        self.parallel.setMaximum(1 if isinstance(client, EEGDBStorageClient) else 4)
        self.table.setRowCount(0)
        for task in self.tasks:
            self._append(task)

    def _append(self, task):
        row = self.table.rowCount()
        self.table.insertRow(row)
        study = task.study_id or task.result
        for col, text in enumerate((task.operation, Path(task.path).name, study, task.state,
                                    "100%" if task.state == "Done" else "")):
            item = QTableWidgetItem(text)
            item.setToolTip(task.path if col == 1 else text)
            self.table.setItem(row, col, item)

    def _selected(self):
        return [self.tasks[i.row()] for i in self.table.selectionModel().selectedRows()]

    def _details(self):
        jobs = self._selected()
        if not jobs:
            self.detail.clear()
            return
        task = jobs[0]
        msg = self.messages.get(task.uid, task.result)
        self.detail.setPlainText(f"{task.path}\n{task.study_id} {msg}".strip())

    def _state(self, task, state, message=""):
        task.state = state
        self.messages[task.uid] = message
        row = self.tasks.index(task)
        self.table.item(row, 3).setText(state)
        if state == "Done":
            task.result = message
            self.table.item(row, 4).setText("100%")
            if task.operation == "Upload":
                self.table.item(row, 2).setText(message)
        self._details()
        try:
            self.store.save(task)
        except OSError as exc:
            self.status.setText(f"Could not save history: {exc}")
            return False
        return True

    def enqueue(self, jobs):
        if self.store is None or (not self.active and self.host.is_busy()):
            return
        self.host.switchTo(self)
        self.status.clear()
        pending = {os.path.normcase(t.path) for t in self.tasks
                   if t.state not in ("Done", "Cancelled")}
        for task in jobs:
            key = os.path.normcase(task.path)
            if key in pending:
                self.status.setText("Skipped duplicate path. Resume or cancel the previous task first.")
                continue
            try:
                self.store.save(task)
            except OSError as exc:
                self.status.setText(f"Cannot save task: {exc}")
                break
            pending.add(key)
            self.tasks.append(task)
            self._append(task)
            self.table.selectRow(len(self.tasks) - 1)
        self._schedule()

    def _schedule(self):
        for task in self.tasks:
            if len(self.active) >= self.parallel.value():
                break
            if task.state != "Queued":
                continue
            if not self._state(task, "Running"):
                self._state(task, "Failed", "Cannot save task state")
                continue
            worker = TransferThread(self.source, self.store, task, self.rate.value())
            self.active[task.uid] = worker
            worker.progress.connect(self._progress)
            worker.finished.connect(self._finished)
            worker.start()
        self.parallel.setEnabled(not self.active)
        self.host._sync_pages()

    def _progress(self, message, fraction):
        task = self.sender().task
        self.table.item(self.tasks.index(task), 4).setText(f"{fraction:.1%}")
        self.messages[task.uid] = message
        self._details()

    def _finished(self):
        worker = self.sender()
        task = worker.task
        self.active.pop(task.uid)
        self._state(task, worker.outcome, worker.message)
        if worker.outcome == "Done" and task.operation == "Upload":
            self.studies_changed.emit()
        worker.deleteLater()
        self._schedule()

    def _resume(self):
        for task in self._selected():
            if task.state in ("Paused", "Failed"):
                self._state(task, "Queued")
        self._schedule()

    def _stop(self, state, jobs=None):
        for task in self._selected() if jobs is None else jobs:
            if task.state == "Running":
                worker = self.active[task.uid]
                worker.requested = state
                worker.stop.set()
                self.table.item(self.tasks.index(task), 3).setText("Stopping…")
            elif task.state == "Queued" or (
                state == "Cancelled" and task.state in ("Paused", "Failed")
            ):
                self._state(task, state)
        if state == "Cancelled":
            self.status.setText("Cancelled uploads leave any partial studies in the database.")

    def pause_all(self):
        self._stop("Paused", self.tasks)

    def _remove(self):
        jobs = [t for t in self._selected() if t.state not in {"Queued", "Running"}]
        if not jobs or QMessageBox.question(
            self, "Remove history",
            f"Remove {len(jobs)} stopped tasks and their local checkpoints? "
            "Studies and exported files will be kept.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        self.table.clearSelection()
        for task in jobs:
            try:
                self.store.forget(task)
            except OSError as exc:
                self.status.setText(str(exc))
                continue
            self.table.removeRow(self.tasks.index(task))
            self.tasks.remove(task)
            self.messages.pop(task.uid, None)
