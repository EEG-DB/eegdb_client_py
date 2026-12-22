"""Translate display selections and persisted annotations without rewriting signal data."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
)

from ..models import Event


@dataclass
class Mark:
    kind: str
    start: float
    end: float
    channel_id: int | None
    data: dict

    @property
    def label(self):
        channel = "All" if self.channel_id is None else f"Ch {self.channel_id}"
        name = self.data.get("code") or self.data.get("type", "")
        return f"{self.start:.4f} s   ·   {channel}   ·   {self.kind}   {name}"


def origin_us(study):
    if study.get("record_start_unix_us") is not None:
        return int(study["record_start_unix_us"])
    stamp = study.get("record_start_time")
    if not stamp or stamp.startswith("0001-"):
        return 0
    start = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if start.tzinfo is None:
        raise ValueError("Recording start needs a time zone")
    delta = start - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1_000_000 + delta.microseconds


def _event_marks(client, view):
    """Event onset times include the study origin. Quality indices use each row's clock."""
    origin = origin_us(view.study)
    stop = view.start + view.duration
    channels = {t.channel.id: t for t in view.raw}
    events = (
        client.query_events(
            view.study_id,
            start=origin + math.floor(view.start * 1e6),
            end=origin + math.ceil(stop * 1e6),
        ).get("events")
        or []
    )
    marks = []
    for row in events:
        cid = row.get("channel_id", 65535)
        if cid != 65535 and cid not in channels:
            continue
        start = (int(row["onset_us"]) - origin) / 1e6
        # Wire timestamps have microsecond precision. Snap rounding at the left edge.
        if view.start - 0.5e-6 <= start < stop - 0.5e-6:
            marks.append(
                Mark(
                    "Event",
                    start,
                    start + int(row.get("duration_us", 0)) / 1e6,
                    None if cid == 65535 else cid,
                    row,
                )
            )

    return marks


def _quality_marks(client, view):
    stop = view.start + view.duration
    channels = {t.channel.id: t for t in view.raw}
    marks = []
    # A time-only quality query is ambiguous for a mixed-rate study. Merge
    # overlapping index requests, then project each result only on its own clock.
    requests = []
    for left, right in sorted(
        (t.start, t.start + len(t.values)) for t in view.raw if len(t.values)
    ):
        if requests and left <= requests[-1][1]:
            requests[-1] = (requests[-1][0], max(requests[-1][1], right))
        else:
            requests.append((left, right))
    annotations = {}
    for left, right in requests:
        response = client.query_quality(view.study_id, idx_start=left, idx_end=right)
        for row in response.get("annotations") or []:
            annotations[row["id"]] = row
    for row in annotations.values():
        cid = row.get("channel_id")
        targets = channels.values() if cid is None else [channels[cid]] if cid in channels else []
        for t in targets:
            rate = t.channel.rate
            start, end = row["start_index"] / rate, row["end_index"] / rate
            if end > view.start and start < stop:
                marks.append(Mark("Quality", start, end, t.channel.id, row))
    return marks


def read_marks(client, view, *, warnings=None):
    marks = []
    for kind, load in (("Events", _event_marks), ("Quality", _quality_marks)):
        try:
            marks.extend(load(client, view))
        except Exception as exc:
            if warnings is None:
                raise
            warnings.append(f"{kind} unavailable: {exc}")
    return sorted(marks, key=lambda m: m.start)


def selection_times(view, selection):
    if not selection:
        raise ValueError("Click or drag on a channel before adding a mark.")
    ch = next(t.channel for t in view.raw if t.channel.id == selection.channel_id)
    start = math.floor(selection.start * 1e6 / ch.rate + 0.5)
    end = math.floor(selection.end * 1e6 / ch.rate + 0.5)
    return start, end


def selected_fields(view, selection, kind):
    start, end = selection_times(view, selection)
    if kind == "Quality":
        return dict(
            channel_id=selection.channel_id,
            start_index=selection.start,
            end_index=selection.end,
            start_time_us=start,
            end_time_us=end,
        )
    return dict(
        channel_id=selection.channel_id,
        onset_us=origin_us(view.study) + start,
        duration_us=0 if selection.end - selection.start == 1 else end - start,
    )


def save_mark(query, transfer, study, kind, original, value):
    if kind == "Quality":
        if original is None:
            query.add_quality_annotation(study, value)
        elif value is None:
            query.delete_quality_annotation(study, int(original["id"]))
        else:
            query.update_quality_annotation(study, int(original["id"]), value)
        return
    if original is None:
        transfer.write_events(study, [Event.from_dict(value)])
        return
    if original.get("source") == "quality_detector":
        raise ValueError("Edit the source quality annotation for detector events.")
    if not hasattr(query, "replace_events"):
        raise ValueError("Local storage supports appending events only.")
    # The remote protocol only replaces the entire event table. Never submit
    # the viewport subset; re-read, match unambiguously and reject changed data.
    token = transfer.transfer_token(study)
    response = query.query_events(study)
    events = list(response.get("events") or [])
    matches = [i for i, event in enumerate(events) if event == original]
    if len(matches) != 1 or response.get("count", len(events)) != len(events):
        raise ValueError("Event changed or ambiguous. Refresh the waveform before editing.")
    if value is None:
        events.pop(matches[0])
    else:
        events[matches[0]] = value
    if transfer.transfer_token(study) != token:
        raise ValueError("Study changed during edit. Refresh the waveform.")
    query.replace_events(study, events)


class MarkDialog(QDialog):
    def __init__(self, view, selection, kind, original=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(("Edit " if original else "New ") + kind.lower())
        self.setMinimumWidth(405)
        self.kind = kind
        self.original = original
        self.fields = selected_fields(view, selection, kind) if selection else {}
        layout = QFormLayout(self)
        layout.addRow("Study", QLabel(view.study_id))
        self.move = QCheckBox("Use current selection instead")
        if original:
            timing = (
                f"#{original['start_index']} – #{original['end_index']} (end excluded)"
                if kind == "Quality"
                else f"{(original['onset_us'] - origin_us(view.study)) / 1e6:.6f} s"
            )
            layout.addRow("Current", QLabel(timing))
            if selection:
                layout.addRow(self.move)
        if selection:
            layout.addRow(
                "Selection",
                QLabel(f"Ch {selection.channel_id}    [{selection.start}, {selection.end})"),
            )
        data = original or {}
        self.category = QComboBox()
        if kind == "Event":
            self.category.addItems(["marker", "stimulus", "response", "artifact"])
            self.code = QLineEdit(data.get("code", ""))
            layout.addRow("Code", self.code)
            self.global_event = QCheckBox("All channels")
            self.global_event.setChecked(data.get("channel_id") == 65535)
            layout.addRow(self.global_event)
        else:
            self.category.addItems(
                [
                    "unknown_artifact",
                    "eye_blink",
                    "motion_artifact",
                    "line_noise",
                    "flatline",
                    "bad_channel",
                    "spike",
                    "saturation",
                    "dropout",
                    "high_amplitude",
                    "high_frequency_noise",
                    "low_correlation",
                ]
            )
            self.severity = QComboBox()
            self.severity.addItems(["warning", "bad", "unusable", "info"])
            self.severity.setCurrentText(data.get("severity", "warning"))
            layout.addRow("Severity", self.severity)
        if data.get("type"):
            if self.category.findText(data["type"]) < 0:
                self.category.addItem(data["type"])
            self.category.setCurrentText(data["type"])
        layout.addRow("Type", self.category)
        self.note = QLineEdit(data.get("description" if kind == "Event" else "review_note", ""))
        layout.addRow("Note", self.note)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def values(self):
        value = dict(self.original or {"source": "manual", "confidence": 1.0})
        if not self.original or self.move.isChecked():
            value.update(self.fields)
        value["type"] = self.category.currentText()
        if self.kind == "Quality":
            value.update(review_note=self.note.text(), severity=self.severity.currentText())
        else:
            value.update(code=self.code.text().strip(), description=self.note.text())
            if not value["code"]:
                raise ValueError("Enter an event code.")
            if value["type"] == "artifact" and not value.get("duration_us"):
                raise ValueError("Drag across multiple samples for an artifact.")
            if self.global_event.isChecked():
                value["channel_id"] = 65535
            elif value["channel_id"] == 65535:
                raise ValueError("Use a channel selection to change a global event.")
            if not self.original:
                value["event_id"] = uuid4().hex
        return value

    def _save(self):
        try:
            self.value = self.values()
        except ValueError as exc:
            QMessageBox.warning(self, "Invalid annotation", str(exc))
            return
        self.accept()
