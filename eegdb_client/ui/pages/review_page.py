"""Research signal review, analysis preview, and manual quality annotation."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QFormLayout, QHBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    ComboBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    SubtitleLabel,
    TextEdit,
    InfoBar,
    InfoBarPosition,
)

from ..page_layout import page_layout
from ...transport.storage_client import EEGDBStorageClient
from ..event_dialog import EventEditDialog
from ..quality_dialog import QualityReviewDialog
from ..workers import Worker

if TYPE_CHECKING:
    from ..workspace import DatabaseWorkspace


class SignalPlot(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setMinimumHeight(260)
        self._x: list[float] = []
        self._y: list[float] = []
        self._breaks: set[int] = set()
        self._marks: list[dict[str, Any]] = []

    def set_series(
        self,
        values: list[float],
        *,
        x_values: list[float] | None = None,
        marks: list[dict[str, Any]] | None = None,
        breaks: set[int] | None = None,
    ) -> None:
        self._y = [float(value) for value in values]
        self._x = x_values or [float(index) for index in range(len(values))]
        self._marks = marks or []
        self._breaks = breaks or set()
        self.update()

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillRect(self.rect(), self.palette().base())
        area = self.rect().adjusted(42, 16, -16, -28)
        painter.setPen(QPen(self.palette().mid().color(), 1))
        painter.drawRect(area)
        if len(self._y) < 2:
            painter.drawText(area, Qt.AlignmentFlag.AlignCenter, "No preview loaded")
            return
        x_min, x_max = min(self._x), max(self._x)
        y_min, y_max = min(self._y), max(self._y)
        if x_max == x_min:
            x_max += 1
        if y_max == y_min:
            y_min, y_max = y_min - 1, y_max + 1

        for mark in self._marks:
            start = float(mark.get("start_index", x_min))
            end = float(mark.get("end_index", start))
            left = area.left() + (start - x_min) / (x_max - x_min) * area.width()
            right = area.left() + (end - x_min) / (x_max - x_min) * area.width()
            painter.fillRect(
                int(left), area.top(), max(2, int(right - left)), area.height(), QColor(220, 50, 47, 45)
            )

        path = QPainterPath()
        for index, (x_value, y_value) in enumerate(zip(self._x, self._y)):
            x = area.left() + (x_value - x_min) / (x_max - x_min) * area.width()
            y = area.bottom() - (y_value - y_min) / (y_max - y_min) * area.height()
            if index == 0 or index in self._breaks:
                path.moveTo(QPointF(x, y))
            else:
                path.lineTo(QPointF(x, y))
        painter.setPen(QPen(QColor("#1677ff"), 1.2))
        painter.drawPath(path)
        painter.setPen(self.palette().text().color())
        painter.drawText(4, area.top() + 12, f"{y_max:.3g}")
        painter.drawText(4, area.bottom(), f"{y_min:.3g}")


class ReviewPage(QWidget):
    def __init__(self, window: DatabaseWorkspace) -> None:
        super().__init__(window)
        self.setObjectName("reviewPage")
        self._window = window
        self._generation = 0

        root = page_layout(self)
        root.setContentsMargins(36, 24, 36, 24)
        root.addWidget(SubtitleLabel("Signal review & quality"))

        form = QFormLayout()
        self.study_edit = LineEdit()
        self.channel = SpinBox()
        self.channel.setRange(0, 65535)
        self.start = SpinBox()
        self.start.setRange(0, 2_000_000_000)
        self.end = SpinBox()
        self.end.setRange(1, 2_000_000_000)
        self.end.setValue(4096)
        self.event_code = LineEdit()
        self.event_code.setPlaceholderText("event code for ERP")
        form.addRow("Study ID", self.study_edit)
        form.addRow("Channel", self.channel)
        form.addRow("Start sample", self.start)
        form.addRow("End sample", self.end)
        form.addRow("ERP event code", self.event_code)
        root.addLayout(form)

        actions = QHBoxLayout()
        self.remote_buttons = []
        for text, callback in (
            ("Load review", self._load_review),
            ("Edit events", self._edit_events),
            ("PSD", self._load_psd),
            ("ERP", self._load_erp),
            ("Run quality scan", self._scan_quality),
            ("Review quality", self._review_quality),
        ):
            button = PrimaryPushButton(text) if text == "Load review" else PushButton(text)
            button.clicked.connect(callback)
            if text in ("Edit events", "PSD", "ERP"):
                self.remote_buttons.append(button)
            actions.addWidget(button)
        actions.addStretch()
        root.addLayout(actions)

        self.plot = SignalPlot()
        root.addWidget(self.plot)
        self.summary = TextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(170)
        root.addWidget(self.summary)

        annotation = QHBoxLayout()
        self.issue = ComboBox()
        self.issue.addItems(
            ["unknown_artifact", "flatline", "spike", "bad_channel"]
        )
        self.severity = ComboBox()
        self.severity.addItems(["warning", "bad", "unusable", "info"])
        add_button = PushButton("Add manual annotation")
        add_button.clicked.connect(self._add_annotation)
        annotation.addWidget(BodyLabel("Issue"))
        annotation.addWidget(self.issue)
        annotation.addWidget(BodyLabel("Severity"))
        annotation.addWidget(self.severity)
        annotation.addWidget(add_button)
        annotation.addStretch()
        root.addLayout(annotation)
        self.study_edit.textChanged.connect(self._reset_study)
        for field in (self.channel, self.start, self.end):
            field.valueChanged.connect(self._clear_plot)
        self.event_code.textChanged.connect(self._clear_plot)

    def _clear_plot(self):
        self.summary.clear()
        self.plot.set_series([])

    def _reset_study(self):
        self.channel.setValue(0)
        self.start.setValue(0)
        self.end.setValue(4096)
        self.event_code.clear()
        self._clear_plot()

    def set_connected(self, connected: bool) -> None:
        self.setEnabled(connected and not self._window.is_busy())

        for button in self.remote_buttons:
            button.setEnabled(not isinstance(self._window.client, EEGDBStorageClient))

    def _client(self):
        return self._window.query_client()

    def _study_id(self) -> str:
        study_id = self.study_edit.text().strip()
        if not study_id:
            raise ValueError("Study ID is required")
        return study_id

    def _selection(self):
        return (self.study_edit.text().strip(), self.channel.value(), self.start.value(),
                self.end.value(), self.event_code.text().strip())

    def _run(self, mode: str, fn) -> None:
        try:
            study_id, client = self._study_id(), self._client()
        except (RuntimeError, ValueError) as exc:
            self.summary.setPlainText(str(exc))
            return
        self._generation += 1
        generation = self._generation
        selection = self._selection()
        self._window.set_busy(True)

        def job(on_progress):
            try:
                value = fn(client, study_id)
            except Exception as exc:
                return generation, selection, "error", str(exc)
            return generation, selection, mode, value

        worker = Worker(job)
        worker.finished_value.connect(self._on_result)
        worker.failed.connect(self._on_failed)
        self._window.start_worker(worker)

    def _load_review(self) -> None:
        _, channel, start, end, _ = self._selection()

        def query(client, study_id):
            signal = client.query_channel(
                study_id,
                channel,
                idx_start=start,
                idx_end=end,
                physical=True,
            )
            return {
                "signal": signal,
                "events": client.query_events(study_id),
                "quality": client.query_quality(
                    study_id,
                    channel=channel,
                    idx_start=start,
                    idx_end=end,
                ),
            }

        self._run("review", query)

    def _load_psd(self) -> None:
        _, channel, start, end, _ = self._selection()
        self._run(
            "psd",
            lambda client, study_id: client.query_psd(
                study_id,
                channels=[channel],
                idx_start=start,
                idx_end=end,
                physical=True,
            ),
        )

    def _edit_events(self) -> None:
        self._run("edit_events", lambda client, study_id: client.query_events(study_id))

    def _load_erp(self) -> None:
        _, channel, _, _, code = self._selection()
        self._run(
            "erp",
            lambda client, study_id: client.query_erp(
                study_id,
                channels=[channel],
                code=code,
                pre_ms=200,
                post_ms=800,
                physical=True,
                reject_artifact=True,
            ),
        )

    def _scan_quality(self) -> None:
        self._run("quality", lambda client, study_id: client.scan_quality(study_id))

    def _review_quality(self) -> None:
        self._run("edit_quality", lambda client, study_id: client.query_quality(study_id))

    def _add_annotation(self) -> None:
        annotation = {
            "channel_id": self.channel.value(),
            "start_index": self.start.value(),
            "end_index": self.end.value(),
            "type": self.issue.currentText(),
            "severity": self.severity.currentText(),
            "source": "manual",
            "confidence": 1.0,
        }
        self._run(
            "quality",
            lambda client, study_id: client.add_quality_annotation(
                study_id, annotation
            ),
        )

    def _on_result(self, response: Any) -> None:
        generation, selection, mode, result = response
        if generation != self._generation:
            return
        self._window.set_busy(False)
        if selection != self._selection():
            return
        if mode == "error":
            self.summary.setPlainText(result)
            return
        if mode == "edit_events":
            dialog = EventEditDialog(result.get("events") or [], self)
            if dialog.exec() and selection == self._selection():
                try:
                    events = dialog.events()
                except ValueError as exc:
                    self._on_failed(str(exc))
                    return
                self._run("saved", lambda client, study_id: client.replace_events(study_id, events))
            return
        if mode == "edit_quality":
            dialog = QualityReviewDialog(result.get("annotations") or [], self)
            if dialog.exec() and selection == self._selection():
                try:
                    edits, deleted = dialog.annotations(), dialog.deleted_ids()
                except ValueError as exc:
                    self._on_failed(str(exc))
                    return

                def save(client, study_id):
                    for annotation in edits:
                        client.update_quality_annotation(study_id, int(annotation["id"]), annotation)
                    for annotation_id in deleted:
                        client.delete_quality_annotation(study_id, annotation_id)
                    return {"updated": len(edits), "deleted": len(deleted)}

                self._run("saved", save)
            return
        if mode == "saved":
            InfoBar.success(title="Changes saved", content=selection[0], parent=self._window,
                            position=InfoBarPosition.TOP, duration=3000)
        elif mode == "review":
            signal = result["signal"]
            quality = result["quality"]
            marks = quality.get("annotations") or []
            start = selection[2]
            samples = signal.get("samples") or []
            x_values, breaks = [], set()
            for span in signal.get("spans") or [{"start": start, "end": start + len(samples)}]:
                size = span["end"] - span["start"]
                if size < 0 or size > len(samples) - len(x_values):
                    self.summary.setPlainText("Invalid signal interval")
                    return
                breaks.add(len(x_values))
                x_values.extend(range(span["start"], span["end"]))
            if len(x_values) != len(samples):
                self.summary.setPlainText("Signal intervals do not match sample count")
                return
            self.plot.set_series(samples, x_values=x_values, marks=marks, breaks=breaks)
        elif mode == "psd":
            channel = (result.get("channels") or [{}])[0]
            psd = channel.get("psd") or {}
            self.plot.set_series(psd.get("power") or [], x_values=psd.get("freqs"))
        elif mode == "erp":
            channel = (result.get("channels") or [{}])[0]
            self.plot.set_series(
                channel.get("mean") or [], x_values=result.get("time_axis_ms")
            )
        self.summary.setPlainText(json.dumps(result, ensure_ascii=False, indent=2)[:12000])

    def _on_failed(self, message: str) -> None:
        self._window.set_busy(False)
        self.summary.setPlainText(message)
