"""Export selected continuous data, epochs or one condition as a native MNE FIF."""

from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PrimaryPushButton

from ...analysis.mne_bridge import save_fif, to_mne_epochs, to_mne_evoked, to_mne_raw


class MNEPanel(QWidget):
    def __init__(self, page):
        super().__init__()
        self.page = page
        outer = QVBoxLayout(self)
        self.help = QLabel(
            "Raw uses the selected continuous range. For Epochs or Evoked, run Find epochs first. All exports preserve sample timing and convert voltage channels to volts."
        )
        self.help.setWordWrap(True)
        outer.addWidget(self.help)
        form = QFormLayout()
        self.kind = QComboBox()
        self.kind.addItems(["Raw", "Epochs", "Evoked"])
        self.condition = QComboBox()
        self.montage = QLineEdit()
        self.montage.setPlaceholderText("Optional MNE montage, e.g. standard_1020")
        self.quality = QCheckBox("Include quality marks in Raw annotations")
        self.quality.setChecked(True)
        form.addRow("MNE object", self.kind)
        form.addRow("Condition", self.condition)
        form.addRow("EEG montage", self.montage)
        form.addRow(self.quality)
        outer.addLayout(form)
        self.save = PrimaryPushButton("Save FIF…")
        self.save.clicked.connect(lambda: page.run(self.build, self.page.status.setText))
        outer.addWidget(self.save)
        outer.addStretch()
        self.kind.currentIndexChanged.connect(self.refresh)
        page.tabs.currentChanged.connect(self.refresh)
        self.refresh()

    def clear(self):
        self.condition.clear()

    def refresh(self):
        kind = self.kind.currentText()
        self.quality.setEnabled(kind == "Raw")
        self.condition.clear()
        result = self.page.epochs.result
        if result:
            self.condition.addItems(list(result.averages))
        self.condition.setEnabled(kind == "Evoked")

    def build(self, ids, start, end):
        kind = self.kind.currentText()
        result = self.page.epochs.result
        if kind != "Raw" and (not result or not result.averages):
            raise ValueError("Run Find epochs and make sure some trials are accepted")
        if kind == "Raw" and (end - start) * len(ids) > 16_000_000:
            raise ValueError("Select a smaller range for in-memory FIF export")
        montage = self.montage.text().strip() or None
        quality = self.quality.isChecked()
        condition = self.condition.currentText()
        suffix = {"Raw": "raw", "Epochs": "epo", "Evoked": "ave"}[kind]
        path, _ = QFileDialog.getSaveFileName(
            self, "Save MNE data", f"study-{suffix}.fif", "FIF (*.fif)"
        )
        if not path:
            return None

        def save(q, s):
            if kind == "Raw":
                obj = to_mne_raw(
                    q, s, ids, start=start, end=end, montage=montage, include_quality=quality
                )
            elif kind == "Epochs":
                obj = to_mne_epochs(result, montage=montage)
            else:
                obj = to_mne_evoked(result, condition, montage=montage)
            save_fif(obj, path)
            return (
                f"Saved {kind} · {len(obj.ch_names)} channels · {obj.info['sfreq']:g} Hz · {path}"
            )

        return save
