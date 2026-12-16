"""Interactive trial inspection and condition comparison."""

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PrimaryPushButton, PushButton
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.figure import Figure

from ...analysis.workbench import analyze_epochs


class EpochPanel(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        root = QVBoxLayout(self)
        rows = QGridLayout()
        self.kind = QComboBox()
        self.kind.addItems(["stimulus", "response", "marker"])
        self.codes = QLineEdit()
        self.codes.setPlaceholderText("All or A,B")
        self.before = QSpinBox()
        self.after = QSpinBox()
        for i, (name, field) in enumerate(
            [
                ("Trigger", self.kind),
                ("Codes", self.codes),
                ("Before · ms", self.before),
                ("After · ms", self.after),
            ]
        ):
            rows.addWidget(QLabel(name), 0, i)
            rows.addWidget(field, 1, i)
        for spin, val in [(self.before, 200), (self.after, 800)]:
            spin.setRange(0, 600000)
            spin.setValue(val)
        self.reject = QCheckBox("Reject artifacts")
        self.reject.setChecked(True)
        self.baseline = QLineEdit()
        self.baseline.setPlaceholderText("Off or -200,0")
        rows.addWidget(self.reject, 2, 0)
        rows.addWidget(QLabel("Baseline · ms"), 2, 1)
        rows.addWidget(self.baseline, 2, 2)
        run = PrimaryPushButton("Find epochs")
        run.clicked.connect(lambda: page.run(self.build, self.show_result))
        rows.addWidget(run, 2, 3)
        root.addLayout(rows)
        self.figure = Figure(figsize=(7, 3), layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        root.addWidget(self.canvas, 1)
        controls = QHBoxLayout()
        self.channel = QComboBox()
        self.trial = QComboBox()
        self.trial.setMinimumContentsLength(16)
        self.trial.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.channel.currentIndexChanged.connect(self.draw)
        self.trial.currentIndexChanged.connect(self.draw)
        controls.addWidget(self.channel, 1)
        controls.addWidget(self.trial, 2)
        self.save_erp = PushButton("ERP CSV")
        self.save_trials = PushButton("Trial CSV")
        self.save_erp.clicked.connect(lambda: page.save_csv(self.result.erp_table(), "erp.csv"))
        self.save_trials.clicked.connect(lambda: page.save_csv(self.result.trials, "trials.csv"))
        controls.addWidget(self.save_erp)
        controls.addWidget(self.save_trials)
        root.addLayout(controls)
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        root.addWidget(self.detail)
        for signal in (
            self.kind.currentIndexChanged,
            self.codes.textChanged,
            self.before.valueChanged,
            self.after.valueChanged,
            self.reject.toggled,
            self.baseline.textChanged,
        ):
            signal.connect(self.clear)
        self.clear()

    def clear(self):
        self.result = None
        self.channel.clear()
        self.trial.clear()
        self.detail.clear()
        self.save_erp.setEnabled(False)
        self.save_trials.setEnabled(False)
        self.figure.clear()
        self.figure.text(0.5, 0.5, "Choose trigger events and select Find epochs", ha="center")
        self.canvas.draw_idle()

    def build(self, ids, start, end):
        self.clear()
        baseline = None
        if text := self.baseline.text().strip():
            lo, hi = map(float, text.split(","))
            baseline = (lo, hi)
        params = dict(
            start=start,
            end=end,
            pre_ms=self.before.value(),
            post_ms=self.after.value(),
            event_type=self.kind.currentText(),
            codes=[s.strip() for s in self.codes.text().split(",") if s.strip()],
            reject_artifact=self.reject.isChecked(),
            baseline_ms=baseline,
            max_samples=4_000_000,
        )
        return lambda q, s: analyze_epochs(q, s, ids, **params)

    def show_result(self, r):
        self.result = r
        self.channel.addItems(r.epochs.channel_names)
        self.trial.addItem("Conditions · mean ± SEM")
        for i, row in r.trials.iterrows():
            self.trial.addItem(f"{row.trial_id or i + 1} · {row.event_code} · {row.status}")
        self.save_trials.setEnabled(not r.trials.empty)
        self.save_erp.setEnabled(bool(r.averages))
        self.page.status.setText(
            f"{len(r.epochs.events)} accepted · {r.epochs.rejected_count} excluded · {len(r.averages)} conditions"
        )

    def draw(self):
        r = self.result
        ch = self.channel.currentIndex()
        trial = self.trial.currentIndex()
        if r is None or ch < 0 or trial < 0:
            return
        self.figure.clear()
        ax = self.figure.subplots()
        t = r.epochs.time_axis_ms
        if trial == 0:
            self.detail.setText("Shading shows ±1 SEM for conditions with two or more trials.")
            for label, erp in r.averages.items():
                y = erp.mean[ch]
                (line,) = ax.plot(t, y, label=f"{label} · n={erp.count}")
                if erp.count > 1:
                    ax.fill_between(
                        t, y - erp.sem[ch], y + erp.sem[ch], alpha=0.2, color=line.get_color()
                    )
            if r.averages:
                ax.legend(fontsize=8)
            else:
                ax.text(0.5, 0.5, "No complete epochs", transform=ax.transAxes, ha="center")
        else:
            row = r.trials.iloc[trial - 1]
            self.detail.setText(
                f"{row.condition} · sample {row.sample_index} · {row.status} · response {row.get('response_code', '') or '—'} · RT (ms) {row.get('reaction_ms', '—')} · artifact {row.has_artifact}"
            )
            if row.status == "accepted":
                ax.plot(t, r.epochs.data[int(row.epoch_index), ch])
            else:
                ax.text(0.5, 0.5, f"Excluded · {row.status}", transform=ax.transAxes, ha="center")
        ax.set(
            xlabel="Time from trigger (ms)",
            ylabel=r.epochs.units[ch],
            title=r.epochs.channel_names[ch],
        )
        ax.axvline(0, color="grey", lw=0.8, ls="--")
        ax.grid(alpha=0.15)
        self.canvas.draw_idle()
