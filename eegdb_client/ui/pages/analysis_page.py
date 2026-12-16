"""Analysis on the active local database or HTTP query service."""

from __future__ import annotations

import numpy as np
from PyQt6.QtWidgets import (
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PrimaryPushButton, PushButton, SubtitleLabel
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from ..page_layout import page_layout
from ...analysis.spectrum import analyze_spectrum
from ..workers import Worker
from .epoch_panel import EpochPanel
from .mne_panel import MNEPanel


def _ids(text):
    result = [int(s.strip()) for s in text.split(",") if s.strip()]
    if not result or len(set(result)) != len(result) or min(result) < 0:
        raise ValueError("Enter distinct channel IDs, e.g. 0,1,2")
    return result


class AnalysisPage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("analysisPage")
        self.host = window
        self._generation = 0
        self._source = None
        root = page_layout(self)
        root.setContentsMargins(28, 20, 28, 16)
        root.addWidget(SubtitleLabel("Signal analysis"))
        fields = QGridLayout()
        self.study = QLineEdit()
        self.channels = QLineEdit("0")
        self.start = QLineEdit("0")
        self.end = QLineEdit("4096")
        for col, (label, field) in enumerate(
            [
                ("Study ID", self.study),
                ("Channels · IDs", self.channels),
                ("First sample", self.start),
                ("End · exclusive", self.end),
            ]
        ):
            fields.addWidget(QLabel(label), 0, col)
            fields.addWidget(field, 1, col)
            field.textChanged.connect(self.clear)
        root.addLayout(fields)
        self.tabs = QTabWidget()
        self.spectrum = SpectrumPanel(self)
        self.tabs.addTab(self.spectrum, "Spectrum")
        self.epochs = EpochPanel(self)
        self.tabs.addTab(self.epochs, "Epochs, trials & ERP")
        self.mne = MNEPanel(self)
        self.tabs.addTab(self.mne, "MNE · FIF")
        root.addWidget(self.tabs, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(
            self.status.textInteractionFlags()
            | self.status.textInteractionFlags().TextSelectableByMouse
        )
        root.addWidget(self.status)

    def set_connected(self, connected):
        source = getattr(self.host, "client", self.host) if connected else None
        if self._source is not None and self._source is not source:
            self.clear()
            self.study.clear()
        self._source = source
        self.setEnabled(connected and not self.host.is_busy())

    def open_study(self, study_id, *, channel_id=None, start_index=None, end_index=None):
        self.clear()
        self.study.setText(str(study_id))
        for field, value in (
            (self.channels, channel_id),
            (self.start, start_index),
            (self.end, end_index),
        ):
            if value is not None:
                field.setText(str(value))

    def clear(self):
        self._generation += 1
        self.status.clear()
        for i in range(self.tabs.count()):
            self.tabs.widget(i).clear()

    def run(self, build, show):
        try:
            study_id = self.study.text().strip() or self.host.selected_study_id()
            if not study_id:
                raise ValueError("Enter a study ID or choose a study in Browse")
            self.study.setText(str(study_id))
            args = (_ids(self.channels.text()), int(self.start.text()), int(self.end.text()))
            if not 0 <= args[1] < args[2]:
                raise ValueError("Expected 0 ≤ first sample < end")
            fn = build(*args)
            if fn is None:
                return
            query = self.host.query_client()
            if query is None:
                raise ValueError("Connect to a database first")
        except (RuntimeError, ValueError) as exc:
            self.status.setText(str(exc))
            return
        self._generation += 1
        self._show = show
        generation = self._generation

        def job(on_progress):
            try:
                return generation, fn(query, study_id), ""
            except Exception as exc:
                return generation, None, str(exc)

        worker = Worker(job)
        self.host.set_busy(True)
        self.status.setText("Analyzing…")
        worker.finished_value.connect(self._done)
        worker.failed.connect(self._failed)
        self.host.start_worker(worker)

    def _done(self, result):
        self.host.set_busy(False)
        generation, value, error = result
        if generation != self._generation:
            return
        if error:
            self.status.setText(error)
            return
        try:
            self._show(value)
        except Exception as exc:
            self.status.setText(str(exc))

    def _failed(self, error):
        self.host.set_busy(False)
        self.status.setText(error)

    def save_csv(self, frame, default):
        path, _ = QFileDialog.getSaveFileName(self, "Save analysis", default, "CSV (*.csv)")
        if path:
            try:
                frame.to_csv(path, index=False)
                self.status.setText(f"Saved {path}")
            except OSError as exc:
                self.status.setText(str(exc))


class SpectrumPanel(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        root = QVBoxLayout(self)
        controls = QHBoxLayout()
        self.seconds = QDoubleSpinBox()
        self.seconds.setRange(0.01, 600)
        self.seconds.setValue(2)
        self.overlap = QDoubleSpinBox()
        self.overlap.setRange(0, 0.95)
        self.overlap.setSingleStep(0.05)
        self.overlap.setValue(0.5)
        self.max_hz = QDoubleSpinBox()
        self.max_hz.setRange(0.01, 1e6)
        self.max_hz.setValue(60)
        for label, field in [
            ("Window · s", self.seconds),
            ("Overlap", self.overlap),
            ("Max Hz", self.max_hz),
        ]:
            controls.addWidget(QLabel(label))
            controls.addWidget(field)
        self.run_button = PrimaryPushButton("Analyze")
        self.run_button.clicked.connect(lambda: page.run(self.build, self.show_result))
        controls.addWidget(self.run_button)
        root.addLayout(controls)
        self.figure = Figure(figsize=(7, 4), layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        root.addWidget(self.canvas, 1)
        footer = QHBoxLayout()
        self.channel = QComboBox()
        self.channel.currentIndexChanged.connect(self.draw)
        self.max_hz.valueChanged.connect(self.draw)
        self.seconds.valueChanged.connect(self.clear)
        self.overlap.valueChanged.connect(self.clear)
        footer.addWidget(QLabel("Spectrogram"))
        footer.addWidget(self.channel, 1)
        self.export = PushButton("PSD CSV")
        self.bands = PushButton("Band power CSV")
        self.export.clicked.connect(lambda: page.save_csv(self.result.to_pandas(), "psd.csv"))
        self.bands.clicked.connect(lambda: page.save_csv(self.result.band_power(), "bands.csv"))
        footer.addWidget(self.export)
        footer.addWidget(self.bands)
        root.addLayout(footer)
        self.clear()

    def clear(self):
        self.result = None
        self.export.setEnabled(False)
        self.bands.setEnabled(False)
        self.channel.clear()
        self.figure.clear()
        self.figure.text(
            0.5, 0.5, "Choose channels and a sample range, then select Analyze", ha="center"
        )
        self.canvas.draw_idle()

    def build(self, ids, start, end):
        seconds, overlap = self.seconds.value(), self.overlap.value()
        if (end - start) * len(ids) / (1 - overlap) > 16_000_000:
            raise ValueError("Reduce the interval, overlap or number of channels for the preview")
        self.clear()
        return lambda q, s: analyze_spectrum(
            q, s, ids, start=start, end=end, window_sec=seconds, overlap=overlap
        )

    def show_result(self, result):
        self.result = result
        self.channel.addItems(result.names)
        self.export.setEnabled(True)
        self.bands.setEnabled(True)
        self.page.status.setText(
            f"{len(result.starts)} windows · {result.rejected_windows} nonfinite windows skipped · {result.sample_rate:g} Hz · only shared coverage contributes"
        )

    def draw(self):
        i = self.channel.currentIndex()
        r = self.result
        if i < 0 or r is None:
            return
        self.figure.clear()
        top, bottom = self.figure.subplots(2, 1)
        keep = r.frequencies <= self.max_hz.value()
        freq = r.frequencies[keep]
        for name, unit, psd in zip(r.names, r.units, r.psd):
            # Do not compare absolute power between different unit scales.
            if unit == r.units[i]:
                top.plot(freq, 10 * np.log10(np.maximum(psd[keep], 1e-30)), label=name, lw=1.2)
        top.set(
            xlabel="Frequency (Hz)",
            ylabel=f"dB re 1 {r.units[i]}²/Hz",
            title=f"Welch PSD · channels in {r.units[i]}",
        )
        top.grid(alpha=0.15)
        top.legend(fontsize=8, ncol=min(len(r.names), 5))
        power = 10 * np.log10(np.maximum(r.density[i][:, keep], 1e-30))
        step = r.hop_samples / r.sample_rate
        df = r.sample_rate / r.window_samples
        for run in np.split(
            np.arange(len(r.starts)), np.flatnonzero(np.diff(r.starts) != r.hop_samples) + 1
        ):
            # Drawing separate panels of pixels leaves uncovered times blank.
            image = bottom.imshow(
                power[run].T,
                aspect="auto",
                origin="lower",
                interpolation="nearest",
                extent=(
                    r.times[run[0]] - step / 2,
                    r.times[run[-1]] + step / 2,
                    -df / 2,
                    freq[-1] + df / 2,
                ),
                vmin=power.min(),
                vmax=power.max(),
                cmap="magma",
            )
        bottom.set(
            xlabel="Time from recording start (s)", ylabel="Frequency (Hz)", title=r.names[i]
        )
        self.figure.colorbar(image, ax=bottom, label=f"dB re 1 {r.units[i]}²/Hz")
        self.canvas.draw_idle()
