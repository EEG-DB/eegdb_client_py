"""Study-scoped label editor. Acquisition events and quality marks stay separate."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import LineEdit, PrimaryPushButton, PushButton, StrongBodyLabel

from ..annotations import Annotations
from ..transport import EEGDBStorageClient
from .page_layout import page_layout
from .waveform_data import channel_defs
from .waveform_marks import Mark, selection_times


def research_label(view, selection, name, global_scope):
    if not name.strip():
        raise ValueError("Enter a label.")
    start, end = selection_times(view, selection)
    if selection.end - selection.start == 1:
        end = start
    value = dict(label=name.strip(), start_us=start, end_us=end)
    if not global_scope:
        value["channel_id"] = selection.channel_id
    return value


class ResearchPanel(QWidget):
    def __init__(self, db, study_id, wave):
        super().__init__()
        self.db, self.wave = db, wave
        self.api = Annotations(db.client, study_id)
        self.local = isinstance(db.client, EEGDBStorageClient)
        self.loaded = self.dirty = False
        self.current = None
        self.preview_revision = None
        self.labels = []
        self.setMinimumWidth(246)
        self.setMaximumWidth(360)
        body = page_layout(self)
        body.setContentsMargins(12, 12, 14, 12)
        body.addWidget(StrongBodyLabel("Research annotations"))
        self.sets = QComboBox()
        self.sets.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.sets.activated.connect(self.change_set)
        body.addWidget(self.sets)
        actions = QHBoxLayout()
        for label, fn in [("New set", self.create), ("Refresh", self.refresh)]:
            btn = PushButton(label)
            btn.clicked.connect(lambda _, f=fn: f())
            actions.addWidget(btn)
        body.addLayout(actions)
        self.history = QComboBox()
        self.history.activated.connect(self.preview)
        body.addWidget(self.history)
        self.list = QListWidget()
        self.list.setMinimumHeight(94)
        self.list.setStyleSheet("""
            QListWidget {border:1px solid #d8e0e5; border-radius:6px; background:white;}
            QListWidget::item {padding:7px; border-bottom:1px solid #edf2f4; color:#234053;}
            QListWidget::item:selected {background:#e7e0ff; color:#4e388a;}
        """)
        self.list.itemDoubleClicked.connect(self.jump)
        body.addWidget(self.list, 1)
        self.editor = QWidget()
        form = QVBoxLayout(self.editor)
        form.setContentsMargins(0, 0, 0, 0)
        self.name = LineEdit()
        self.name.setPlaceholderText("Label for selection")
        self.name.returnPressed.connect(self.add)
        form.addWidget(self.name)
        self.global_scope = QCheckBox("All channels")
        form.addWidget(self.global_scope)
        add = PrimaryPushButton("Label selection")
        add.clicked.connect(self.add)
        form.addWidget(add)
        row = QHBoxLayout()
        for text, slot in [("Rename", self.rename), ("Remove", self.remove)]:
            btn = PushButton(text)
            btn.clicked.connect(slot)
            row.addWidget(btn)
        form.addLayout(row)
        body.addWidget(self.editor)
        self.save = PushButton("Save revision")
        self.save.clicked.connect(self.save_revision)
        self.restore = PushButton("Restore as new revision")
        self.restore.clicked.connect(self.restore_revision)
        self.publish = PushButton("Publish revision")
        self.publish.clicked.connect(self.publish_revision)
        for btn in (self.save, self.restore, self.publish):
            body.addWidget(btn)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        body.addWidget(self.status)
        self.render()

    def job(self, fn, done):
        self.status.setText("Working…")
        self.db.run_job(fn, done, self.error)

    def error(self, message):
        self.status.setText(message)
        self.select_current()

    def can_leave(self):
        return (
            not self.dirty
            or QMessageBox.question(
                self,
                "Unsaved annotations",
                "Discard unsaved changes?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            == QMessageBox.StandardButton.Discard
        )

    def select_current(self):
        self.sets.setCurrentIndex(
            self.sets.findData(self.current["set_id"]) if self.current else -1
        )
        self.history.setCurrentIndex(
            self.history.findData(self.preview_revision) if self.preview_revision else 0
        )

    def refresh(self, set_id=None):
        if not self.can_leave():
            self.select_current()
            return

        def load():
            history = self.api.history()
            if not history:
                return history, None, []
            target = set_id or (self.current or {}).get("set_id")
            if not any(v["set_id"] == target for v in history):
                target = history[0]["set_id"]
            v = self.api.get(target)
            return history, v, self.api.working(target) if self.local else v["labels"]

        self.job(load, self.fill)

    def fill(self, data):
        versions, self.current, self.labels = data
        self.loaded, self.dirty = True, False
        self.preview_revision = None
        self.sets.clear()
        self.history.clear()
        for v in versions:
            key = v["set_id"]
            if self.sets.findData(key) == -1:
                self.sets.addItem(f"{v['name']}  ·  {key[:6]}", key)
        if self.current:
            self.history.addItem(f"Current  ·  v{self.current['revision']}", None)
            for v in versions:
                if v["set_id"] == self.current["set_id"]:
                    state = "  ·  Published" if v.get("published_at") else ""
                    self.history.addItem(f"View v{v['revision']}{state}", v["revision"])
        self.select_current()
        self.render()

    def change_set(self, index):
        self.refresh(self.sets.itemData(index))

    def create(self):
        if not self.can_leave():
            return
        name, ok = QInputDialog.getText(self, "New annotation set", "Set name")
        if ok and name.strip():
            self.job(lambda: self.api.create(name.strip(), []), self.saved)

    def saved(self, version):
        old = [self.history.itemData(i) for i in range(1, self.history.count())]
        if self.sets.findData(version["set_id"]) < 0:
            self.sets.addItem(f"{version['name']}  ·  {version['set_id'][:6]}", version["set_id"])
            self.history.clear()
            self.history.addItem("Current", None)
            old = []
        self.current, self.labels, self.dirty = version, list(version["labels"]), False
        self.preview_revision = None
        rev = version["revision"]
        self.history.setItemText(0, f"Current  ·  v{rev}")
        if rev not in old:
            self.history.insertItem(1, f"View v{rev}", rev)
        if version.get("published_at"):
            self.history.setItemText(1, f"View v{rev}  ·  Published")
        self.select_current()
        self.render()

    def preview(self, index):
        if self.dirty:
            self.select_current()
            self.status.setText("Save your changes before viewing history.")
            return
        rev = self.history.itemData(index)
        if not rev:
            self.refresh()
            return
        key = self.current["set_id"]

        def show(labels):
            self.preview_revision = rev
            self.edited(labels)

        self.job(lambda: self.api.get(key, rev)["labels"], show)

    def edited(self, labels):
        self.labels = labels
        self.render()

    def render(self):
        preview = self.preview_revision is not None
        owned = self.current and (self.local or self.current["owner"] == self.db.client.username)
        self.editor.setEnabled(bool(owned and not preview))
        self.save.setVisible(not preview)
        self.save.setEnabled(bool(owned and (self.local or self.dirty)))
        self.restore.setVisible(bool(owned and preview))
        self.publish.setVisible(bool(owned and not self.local and not preview))
        self.publish.setEnabled(
            bool(self.current and not self.current.get("published_at") and not self.dirty)
        )
        self.list.clear()
        for label in self.labels:
            a, b = label["start_us"] / 1e6, label["end_us"] / 1e6
            interval = f"{a:g}" if a == b else f"{a:g} – {b:g}"
            channel = "All" if "channel_id" not in label else f"Ch {label['channel_id']}"
            item = QListWidgetItem(f"{label['label']}\n{interval} s   ·   {channel}")
            self.list.addItem(item)
        self.wave.plot.research = [
            Mark("Research", row["start_us"] / 1e6, row["end_us"] / 1e6, row.get("channel_id"), row)
            for row in self.labels
        ]
        self.wave.plot.refresh()
        if not self.current:
            note = "Create a set to start labeling."
        elif preview or not owned:
            note = "Read-only revision."
        elif self.dirty:
            note = "Unsaved edits. Save a revision before closing."
        else:
            note = "Click for a point or drag for an interval."
            if self.local:
                note += " Edits persist locally."
        self.status.setText(note)

    def jump(self, item):
        if not self.wave.view:
            return
        label = self.labels[self.list.row(item)]
        ch = label.get("channel_id", self.wave.view.raw[0].channel.id)
        rates = {c.id: c.rate for c in channel_defs(self.wave.view.study)}
        if ch not in rates:
            self.status.setText(f"Channel {ch} is missing from this study.")
            return
        rate = rates[ch]
        start = max(0, round((label["start_us"] / 1e6 - 0.5) * rate))
        end = max(start + 1, round((label["end_us"] / 1e6 + 0.5) * rate))
        self.wave.open_study(self.api.study_id, channel_id=ch, start_index=start, end_index=end)

    def add(self):
        if not self.editor.isEnabled() or not self.wave.view:
            return
        try:
            label = research_label(
                self.wave.view,
                self.wave.plot.selection,
                self.name.text(),
                self.global_scope.isChecked(),
            )
        except ValueError as exc:
            self.status.setText(str(exc))
            return
        self.mutate(-1, label)

    def rename(self):
        i = self.list.currentRow()
        if i >= 0:
            name, ok = QInputDialog.getText(
                self, "Edit annotation", "Label", text=self.labels[i]["label"]
            )
            if ok and name.strip():
                self.mutate(i, dict(self.labels[i], label=name.strip()))

    def remove(self):
        i = self.list.currentRow()
        if (
            i >= 0
            and QMessageBox.question(self, "Remove label", "Remove this annotation?")
            == QMessageBox.StandardButton.Yes
        ):
            self.mutate(i, None)

    def mutate(self, index, label):
        key = self.current["set_id"]

        def edit():
            rows = list(self.labels)
            if index < 0:
                rows.append(self.api.add_label(key, label) if self.local else label)
            elif label is None:
                removed = rows.pop(index)
                if self.local:
                    self.api.delete_label(key, removed["label_id"])
            else:
                if self.local:
                    self.api.update_label(key, label)
                rows[index] = label
            return rows

        if self.local:
            self.job(edit, self.edited)
        else:
            self.dirty = True
            self.edited(edit())

    def save_revision(self):
        key, base = self.current["set_id"], self.current["revision"]
        if self.local:
            self.job(lambda: self.api.save_working(key, base), self.saved)
        else:
            self.job(lambda: self.api.revise(key, base, self.labels), self.saved)

    def restore_revision(self):
        key, base, rev = (
            self.current["set_id"],
            self.current["revision"],
            self.history.currentData(),
        )
        if (
            QMessageBox.question(
                self,
                "Restore labels",
                f"Replace working labels with v{rev} and save a new revision?",
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.job(lambda: self.api.restore(key, base, rev), self.saved)

    def publish_revision(self):
        key, rev = self.current["set_id"], self.current["revision"]
        if (
            QMessageBox.question(
                self, "Publish revision", f"Make v{rev} visible to all readers of this database?"
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.job(lambda: self.api.publish(key, rev), self.saved)
