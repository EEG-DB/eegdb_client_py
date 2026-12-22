"""Desktop waveform browser for server and embedded query backends."""

from __future__ import annotations

from fractions import Fraction
from math import ceil, floor

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QSpinBox,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import BodyLabel, LineEdit, PrimaryPushButton, PushButton, SubtitleLabel

from ..page_layout import page_layout
from ..waveform_data import channel_defs, read_window, transform
from ..waveform_plot import Selection, WaveformPlot
from ..waveform_marks import MarkDialog, origin_us, read_marks, save_mark
from ..workers import Worker


def _seconds(value):
    box = QDoubleSpinBox()
    box.setDecimals(6)
    box.setRange(0, 1e10)
    box.setValue(value)
    box.setSuffix(" s")
    box.setFixedWidth(116)
    box.setMinimumHeight(30)
    return box


def _choice(items):
    box = QComboBox()
    box.setMinimumHeight(30)
    for label, value in items:
        box.addItem(label, value)
    return box


def _button(row, text, slot, primary=False):
    button = PrimaryPushButton(text) if primary else PushButton(text)
    button.clicked.connect(lambda checked=False: slot())
    row.addWidget(button)
    return button


def selection_for_mark(view, mark, channel_id, before_ms, after_ms):
    """Round outwards so a point between samples remains inside the exported interval."""
    if mark.channel_id is not None and channel_id != mark.channel_id:
        raise ValueError("Use the marked channel")
    channel = next((t.channel for t in view.raw if t.channel.id == channel_id), None)
    if channel is None or min(before_ms, after_ms) < 0:
        raise ValueError("Choose a visible channel and nonnegative margins")
    rate = Fraction(str(channel.rate))
    if mark.kind == "Event":
        onset = int(mark.data["onset_us"]) - origin_us(view.study)
        start = onset * rate / 1_000_000
        stop = (onset + int(mark.data.get("duration_us", 0))) * rate / 1_000_000
    else:
        start, stop = mark.data["start_index"], mark.data["end_index"]
    left = max(0, floor(start - before_ms * rate / 1000))
    right = max(floor(start) + 1, ceil(stop + after_ms * rate / 1000))
    if right <= left:
        raise ValueError("Window falls before recording start")
    return Selection(channel_id, left, right)


class MarkWindowDialog(QDialog):
    def __init__(self, view, mark, parent):
        super().__init__(parent)
        self.setWindowTitle("Select event or quality window")
        self.view, self.mark = view, mark
        layout = QFormLayout(self)
        layout.addRow(BodyLabel(mark.label))
        self.channel = QComboBox()
        for trace in view.raw:
            ch = trace.channel
            if mark.channel_id in (None, ch.id):
                self.channel.addItem(f"{ch.label} [{ch.id}] · {ch.rate:g} Hz", ch.id)
        layout.addRow("Channel", self.channel)
        self.before = QSpinBox()
        self.after = QSpinBox()
        for label, box, margin in [
            ("Before start", self.before, 200),
            ("After end", self.after, 800),
        ]:
            box.setRange(0, 86_400_000)
            box.setSuffix(" ms")
            if mark.start == mark.end:
                box.setValue(margin)
            layout.addRow(label, box)
        self.bounds = BodyLabel("")
        layout.addRow("Samples", self.bounds)
        self.channel.currentIndexChanged.connect(self.preview)
        self.before.valueChanged.connect(self.preview)
        self.after.valueChanged.connect(self.preview)
        self.preview()
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def preview(self):
        self.selection = selection_for_mark(
            self.view,
            self.mark,
            self.channel.currentData(),
            self.before.value(),
            self.after.value(),
        )
        self.bounds.setText(f"[{self.selection.start}, {self.selection.end})")


class WaveformPage(QWidget):
    view_loaded = pyqtSignal()

    def __init__(self, window, *, bound=False):
        super().__init__(window)
        self.setObjectName("waveformPage")
        self._window = window
        self._generation = 0
        self._loading = False
        self._chosen = None
        self.view = None
        root = page_layout(self)
        root.setContentsMargins(14, 12, 14, 8)
        self.study_edit = LineEdit(self)
        if bound:
            self.study_edit.setReadOnly(True)
            self.study_edit.hide()
        else:
            header = QHBoxLayout()
            header.addWidget(SubtitleLabel("Waveforms"))
            self.study_edit.setPlaceholderText("Study ID")
            self.study_edit.returnPressed.connect(self._open)
            header.addWidget(self.study_edit, 1)
            _button(header, "Use selected", self._selected)
            _button(header, "Open", self._open, True)
            root.addLayout(header)

        nav = QHBoxLayout()
        self.start = _seconds(0)
        self.duration = _seconds(10)
        self.duration.setMinimum(0.000001)
        for name, box in (("Start", self.start), ("Width", self.duration)):
            nav.addWidget(BodyLabel(name))
            nav.addWidget(box)
        _button(nav, "Go", self._go)
        _button(nav, "Prev", lambda: self._step(-1))
        _button(nav, "Next", lambda: self._step(1))
        _button(nav, "+", lambda: self._zoom(0.5))
        _button(nav, "−", lambda: self._zoom(2))
        nav.addStretch()
        root.addLayout(nav)

        leads = QHBoxLayout()
        _button(leads, "Channels", self._choose)
        self.page_size = _choice([(f"{n} rows", n) for n in (4, 8, 12, 16)])
        self.page_size.setCurrentIndex(1)
        self.page_size.activated.connect(lambda _: self._reload())
        leads.addWidget(self.page_size)
        _button(leads, "↑", lambda: self._page(-1))
        _button(leads, "↓", lambda: self._page(1))
        self.position = BodyLabel("")
        leads.addWidget(self.position)
        leads.addStretch()
        leads.addWidget(BodyLabel("Reference"))
        self.reference = _choice([("Original", None)])
        self.reference.setMaximumWidth(185)
        leads.addWidget(self.reference)
        root.addLayout(leads)

        dsp = QHBoxLayout()
        self.band = _choice(
            [
                ("Off", None),
                ("0.5–30 Hz", (0.5, 30.0)),
                ("1–40 Hz", (1.0, 40.0)),
                ("8–13 Hz", (8.0, 13.0)),
                ("13–30 Hz", (13.0, 30.0)),
            ]
        )
        self.notch = _choice([("Off", None), ("50 Hz", 50.0), ("60 Hz", 60.0)])
        self.gain = _choice([(f"{x:g}×", x) for x in (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)])
        self.gain.setCurrentIndex(2)
        for name, box in (("Bandpass", self.band), ("Notch", self.notch), ("Gain", self.gain)):
            dsp.addWidget(BodyLabel(name))
            dsp.addWidget(box)
        self.gain.activated.connect(self._gain)
        for box in (self.reference, self.band, self.notch):
            box.activated.connect(self._transform)
        dsp.addStretch()
        _button(dsp, "Fit selection", self._fit)
        _button(dsp, "Reset display", self._reset)
        root.addLayout(dsp)
        self.plot = WaveformPlot()
        self.plot.navigate.connect(self._zoom)
        root.addWidget(self.plot, 1)
        self.cursor_text = BodyLabel(
            "Drag to select samples  ·  Scroll to zoom  ·  Right-click to clear"
        )
        self.plot.readout.connect(self.cursor_text.setText)
        root.addWidget(self.cursor_text)
        marks = QHBoxLayout()
        _button(marks, "+ Event", lambda: self._edit("Event"))
        _button(marks, "+ Quality", lambda: self._edit("Quality"))
        self.mark_list = QComboBox()
        self.mark_list.setMinimumHeight(30)
        self.mark_list.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.mark_list.activated.connect(self._highlight)
        marks.addWidget(self.mark_list, 1)
        if bound:
            root.addLayout(marks)
            marks = QHBoxLayout()
        _button(marks, "Select window…", self._select_mark)
        _button(marks, "Edit", self._edit)
        _button(marks, "Delete", lambda: self._edit(delete=True))
        _button(marks, "Refresh", self._refresh_marks)
        _button(marks, "Export selection", self._export)
        marks.addStretch()
        root.addLayout(marks)
        self.status = BodyLabel("")
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        root.addWidget(self.status)

    def set_connected(self, connected):
        self.setEnabled(connected and not self._window.is_busy())
        if not connected:
            self._generation += 1
            self.view = None
            self._chosen = None
            self.study_edit.clear()
            self.plot.set_view(None, [])
            self._set_marks([])
            self._references()
            self.status.clear()
            self.position.clear()
            self.cursor_text.clear()

    def _selected(self):
        study_id = self._window.selected_study_id()
        if study_id:
            self.open_study(study_id)
        else:
            self.status.setText("Select a study in Browse first.")

    def _open(self):
        self.open_study(self.study_edit.text().strip())

    def open_study(self, study_id: str, channel_id=None, start_index=None, end_index=None):
        if not study_id:
            self.status.setText("Enter a Study ID or choose a study in Studies.")
            return
        if self._loading:
            return
        self.study_edit.setText(study_id)
        self.view = None
        self._chosen = None
        self.position.clear()
        self.plot.set_view(None, [])
        self._set_marks([])
        self._reset()
        self._load(
            study_id,
            channel_id=channel_id,
            start_index=start_index,
            end_index=end_index,
            duration=self.duration.value(),
        )

    def _reload(self, **kwargs):
        if not self.view:
            return
        options = dict(
            previous=self.view,
            start=self.view.start,
            duration=self.view.duration,
            offset=self.view.offset,
            chosen=self._chosen,
        )
        options.update(kwargs)
        self._load(self.view.study_id, **options)

    def _load(self, study_id, **options):
        if self._loading:
            return
        if self.study_edit.text().strip() != study_id:
            self.status.setText("Press Open to change study.")
            return
        try:
            client = self._window.query_client()
        except Exception as exc:
            self.status.setText(str(exc))
            return
        count = self.page_size.currentData()
        self.status.setText("Loading visible channels…")

        def load():
            view = read_window(client, study_id, count=count, **options)
            return view, *self._read_overlays(client, view)

        def display(result):
            view, marks, error = result
            if view.study_id != self.study_edit.text().strip():
                return
            self._display(view)
            self.view_loaded.emit()
            self._set_marks(marks)
            if error:
                self.status.setText(error)

        self._run(load, display)

    def _run(self, fn, done):
        if self._loading:
            return
        self._generation += 1
        generation = self._generation
        self._loading = True
        self._window.set_busy(True)
        worker = Worker(lambda on_progress: fn())

        def finish(value, failed=False):
            self._loading = False
            self._window.set_busy(False)
            if generation != self._generation:
                return
            if failed:
                self.status.setText(value)
            else:
                done(value)

        worker.finished_value.connect(finish)
        worker.failed.connect(lambda error: finish(error, True))
        self._window.start_worker(worker)

    def _display(self, view):
        if self.study_edit.text().strip() != view.study_id:
            return
        self.view = view
        self._chosen = [c.id for c in view.channels]
        self.start.setValue(view.start)
        self.duration.setValue(view.duration)
        self.position.setText(
            f"{view.offset + 1}–{view.offset + len(view.raw)} of {len(view.channels)}"
        )
        self._references()
        self._transform()

    def _references(self):
        selected = self.reference.currentData()
        self.reference.clear()
        self.reference.addItem("Original", None)
        if self.view is not None and len(self.view.raw) > 1:
            self.reference.addItem("Visible average", "average")
            for trace in self.view.raw:
                ch = trace.channel
                self.reference.addItem(f"{ch.label} [{ch.id}]", ch.id)
        self.reference.setCurrentIndex(max(0, self.reference.findData(selected)))

    def _transform(self):
        if self.view is None:
            return
        try:
            traces = transform(
                self.view.raw,
                self.reference.currentData(),
                self.band.currentData(),
                self.notch.currentData(),
            )
        except (ValueError, ImportError) as exc:
            self.status.setText(f"{exc}. Showing original signals.")
            self.reference.setCurrentIndex(0)
            self.band.setCurrentIndex(0)
            self.notch.setCurrentIndex(0)
            traces = self.view.raw
        else:
            rates = ", ".join(f"{rate:g}" for rate in sorted({t.channel.rate for t in traces}))
            self.status.setText(
                f"{self.view.study_id}    ·    {rates} Hz    ·    Median centered per row    ·    Display only"
            )
        self.plot.set_view(self.view, traces)
        self.cursor_text.setText(
            "Drag to select samples  ·  Scroll to zoom  ·  Right-click to clear"
        )

    def _gain(self):
        self.plot.gain = self.gain.currentData()
        self.plot.refresh()

    def _reset(self):
        self.reference.setCurrentIndex(0)
        self.band.setCurrentIndex(0)
        self.notch.setCurrentIndex(0)
        self.gain.setCurrentIndex(2)
        self._gain()
        self._transform()

    def _go(self):
        if self.view is None:
            self.open_study(self.study_edit.text().strip())
            return
        self._reload(start=self.start.value(), duration=self.duration.value())

    def _step(self, direction):
        if self.view:
            self._reload(start=max(0, self.view.start + direction * self.view.duration))

    def _zoom(self, scale, anchor=None):
        if self.view:
            if anchor is None:
                anchor = self.view.start + self.view.duration / 2
            width = max(1 / max(t.channel.rate for t in self.view.raw), self.view.duration * scale)
            ratio = (anchor - self.view.start) / self.view.duration
            self._reload(start=max(0, anchor - ratio * width), duration=width)

    def _fit(self):
        s = self.plot.selection
        if s and self.view:
            ch = next(t.channel for t in self.view.raw if t.channel.id == s.channel_id)
            self._reload(start=s.start / ch.rate, duration=(s.end - s.start) / ch.rate)
        else:
            self.status.setText("Drag over a channel to select samples.")

    def _page(self, direction):
        if self.view:
            offset = max(0, self.view.offset + direction * self.page_size.currentData())
            if offset < len(self.view.channels) and offset != self.view.offset:
                self._reload(offset=offset)

    def _choose(self):
        if not self.view:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Visible channels")
        dialog.resize(420, 480)
        layout = QVBoxLayout(dialog)
        items = QListWidget()
        selected = set(self._chosen)
        channels = channel_defs(self.view.study)
        for ch in channels:
            item = QListWidgetItem(f"{ch.label}  [{ch.id}]    {ch.rate:g} Hz    {ch.unit}", items)
            item.setCheckState(
                Qt.CheckState.Checked if ch.id in selected else Qt.CheckState.Unchecked
            )
        layout.addWidget(items)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        for label, state in (("All", Qt.CheckState.Checked), ("None", Qt.CheckState.Unchecked)):
            button = buttons.addButton(label, QDialogButtonBox.ButtonRole.ActionRole)
            button.clicked.connect(
                lambda _, s=state: [items.item(i).setCheckState(s) for i in range(items.count())]
            )
        layout.addWidget(buttons)
        if dialog.exec():
            chosen = [
                ch.id
                for i, ch in enumerate(channels)
                if items.item(i).checkState() == Qt.CheckState.Checked
            ]
            self._reload(chosen=chosen, offset=0)

    def _select_mark(self):
        index = self.mark_list.currentIndex() - 1
        if not self.view or self.study_edit.text().strip() != self.view.study_id or index < 0:
            self.status.setText("Open the study and choose an event or quality mark first.")
            return
        dialog = MarkWindowDialog(self.view, self.plot.marks[index], self)
        if not dialog.exec():
            return
        selection = dialog.selection
        self.plot.selection = selection
        self.plot.update()
        self.cursor_text.setText(
            f"Ch {selection.channel_id} · [{selection.start}, {selection.end})"
        )
        self.status.setText(
            "The full selection can extend outside this view. Choose Fit selection to inspect it or Export selection to continue."
        )

    def _export(self):
        if self.view and self.study_edit.text().strip() != self.view.study_id:
            self.status.setText("Press Open to change study.")
            return
        if not self.view or not self.plot.selection:
            self.status.setText("Select a sample range to export.")
            return
        selection = self.plot.selection
        target = self._window.transfer_page
        target.set_selection(
            self.view.study_id, [selection.channel_id], selection.start, selection.end
        )
        self._window.switchTo(target)

    def _set_marks(self, marks):
        self.mark_list.clear()
        self.mark_list.addItem(f"{len(marks)} visible marks")
        for mark in marks:
            self.mark_list.addItem(mark.label)
        self.plot.marks = marks
        self.plot.highlight = -1
        self.plot.refresh()

    def _highlight(self, index):
        self.plot.highlight = index - 1
        self.plot.refresh()
        if index:
            self.cursor_text.setText(self.plot.marks[index - 1].label)

    @staticmethod
    def _read_overlays(query, view):
        warnings = []
        marks = read_marks(query, view, warnings=warnings)
        return marks, " · ".join(warnings)

    def _refresh_marks(self):
        if self.view:
            query = self._window.query_client()
            view = self.view
            def refresh(result):
                marks, warning = result
                self._set_marks(marks)
                self.status.setText(warning or "Marks refreshed.")
            self._run(lambda: self._read_overlays(query, view), refresh)

    def _edit(self, kind=None, delete=False):
        view = self.view
        if not view or self.study_edit.text().strip() != view.study_id:
            self.status.setText("Open the study to annotate it.")
            return
        query = self._window.query_client()
        transfer = self._window.require_client()
        if transfer is None:
            return
        selection = self.plot.selection
        original = None
        if kind is None:
            index = self.mark_list.currentIndex() - 1
            if index < 0:
                self.status.setText("Select a mark from the list first.")
                return
            mark = self.plot.marks[index]
            kind, original = mark.kind, mark.data
            if kind == "Event" and original.get("source") == "quality_detector":
                self.status.setText("Edit the source quality annotation for detector events.")
                return
            if kind == "Event" and not hasattr(query, "replace_events"):
                self.status.setText("Local storage supports appending events only.")
                return
        elif selection is None:
            self.status.setText("Click or drag on a channel before adding a mark.")
            return
        if delete:
            if (
                QMessageBox.question(
                    self, "Delete mark", f"Delete {mark.label} from {view.study_id}?"
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
            value = None
        else:
            dialog = MarkDialog(view, selection, kind, original, self)
            if not dialog.exec():
                return
            value = dialog.value

        def save():
            save_mark(query, transfer, view.study_id, kind, original, value)
            marks, warning = self._read_overlays(query, view)
            return marks, f"Saved. {warning}" if warning else ""

        def saved(result):
            marks, error = result
            self._set_marks(marks)
            self.status.setText(error or "Annotation changes saved.")

        self._run(save, saved)
