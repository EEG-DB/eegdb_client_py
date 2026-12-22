"""Browse a saved search or a fixed list of study IDs within one data source."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidgetItem,
    QWidget,
)
from qfluentwidgets import PrimaryPushButton, PushButton, SubtitleLabel, TableWidget

from ..page_layout import page_layout
from ...cohort import CohortFilter, CohortLibrary, find_studies
from ..workers import Worker


class CohortPage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("cohortPage")
        self.host = window
        self.library = None
        self.studies = []
        root = page_layout(self)
        root.setContentsMargins(28, 20, 28, 16)
        root.addWidget(SubtitleLabel("Research cohorts"))
        saved = QHBoxLayout()
        self.saved = QComboBox()
        self.saved.setMinimumContentsLength(16)
        self.saved.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        saved.addWidget(self.saved, 1)
        for title, fn in [("Load", self._load), ("Remove", self._remove)]:
            button = PushButton(title)
            button.clicked.connect(fn)
            saved.addWidget(button)
        self.name = QLineEdit()
        self.name.setPlaceholderText("New name")
        saved.addWidget(self.name, 1)
        for title, freeze in [("Save filters", False), ("Freeze checked", True)]:
            button = PushButton(title)
            button.clicked.connect(lambda _, flag=freeze: self._save(flag))
            saved.addWidget(button)
        root.addLayout(saved)
        grid = QGridLayout()
        self.fields = {}
        for i, (key, label) in enumerate(
            [
                ("text", "Study name or ID"),
                ("attributes", "lab=NY; custom.group=A"),
                ("sample_rate", "Any channel · Hz"),
                ("event_code", "Event code · exact"),
                ("min_channels", "Min channels"),
                ("max_channels", "Max channels"),
                ("min_seconds", "Min shared seconds"),
                ("max_seconds", "Max shared seconds"),
                ("min_score", "Min score · 0–100"),
                ("max_score", "Max score · 0–100"),
            ]
        ):
            edit = QLineEdit()
            edit.setPlaceholderText(label)
            edit.setToolTip(label)
            self.fields[key] = edit
            grid.addWidget(edit, i // 4, i % 4)
        self.event_type = QComboBox()
        self.event_type.addItem("Any event type", "")
        for key in ["stimulus", "response", "artifact", "marker"]:
            self.event_type.addItem(key, key)
        grid.addWidget(self.event_type, 2, 2)
        reset = PushButton("Clear filters")
        reset.clicked.connect(self._reset)
        grid.addWidget(reset, 2, 3)
        root.addLayout(grid)
        help_text = QLabel(
            "Seconds count simultaneous recorded coverage across all channels. Scores use stored marks. Freezing saves IDs only, so later data edits remain visible."
        )
        help_text.setWordWrap(True)
        root.addWidget(help_text)
        actions = QHBoxLayout()
        for label, fn in [
            ("Search", self._search),
            ("Check all", lambda: self._check(True)),
            ("Uncheck all", lambda: self._check(False)),
            ("Open checked in Studies", self._open),
        ]:
            action = PrimaryPushButton(label) if label == "Search" else PushButton(label)
            action.clicked.connect(fn)
            actions.addWidget(action)
        actions.addStretch()
        root.addLayout(actions)
        self.table = TableWidget()
        columns = ["Use", "Study ID", "Name", "Channels", "Hz", "Shared s", "Events", "Score"]
        self.table.setColumnCount(len(columns))
        self.table.setHorizontalHeaderLabels(columns)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        root.addWidget(self.table, 1)
        self.status = QLabel()
        self.status.setWordWrap(True)
        root.addWidget(self.status)

    def set_connected(self, connected):
        client = self.host.client if connected else None
        if client is not getattr(self.library, "client", None):
            self.library = CohortLibrary(client) if client is not None else None
            self._reset()
            self._fill([])
            self.name.clear()
            self.status.clear()
            self._refresh()
        self.setEnabled(connected and not self.host.is_busy())

    def _refresh(self, name=None):
        self.saved.clear()
        if self.library is None:
            return
        try:
            for label, row in sorted(self.library.entries().items()):
                kind = "Fixed" if "ids" in row else "Search"
                self.saved.addItem(f"{kind} · {label}", label)
            if name:
                self.saved.setCurrentIndex(self.saved.findData(name))
        except (OSError, ValueError) as exc:
            self.status.setText(str(exc))

    def _reset(self):
        for field in self.fields.values():
            field.clear()
        self.event_type.setCurrentIndex(0)

    def _filters(self):
        values = {"event_type": self.event_type.currentData()}
        for key, field in self.fields.items():
            text = field.text().strip()
            if not text:
                continue
            if key == "attributes":
                attrs = {}
                for pair in text.split(";"):
                    if not pair.strip():
                        continue
                    k, sep, v = pair.partition("=")
                    if not sep or k.strip() in attrs:
                        raise ValueError("Use distinct attribute keys, e.g. lab=NY; condition=rest")
                    attrs[k.strip()] = v.strip()
                values[key] = attrs
            elif key in {"text", "event_code"}:
                values[key] = text
            elif key.endswith("channels"):
                values[key] = int(text)
            else:
                values[key] = float(text)
        return CohortFilter(**values)

    def _save(self, freeze):
        name = self.name.text().strip()
        try:
            if name in self.library.entries() and not self._confirm(f"Replace {name}?"):
                return
            if freeze:
                self.library.freeze(name, [s["study_id"] for s in self._selected()])
            else:
                self.library.save_search(name, self._filters())
            self._refresh(name)
            self.status.setText(f"Saved {name} for this source")
        except (ValueError, OSError) as exc:
            self.status.setText(str(exc))

    def _confirm(self, text):
        return QMessageBox.question(self, "Cohorts", text) == QMessageBox.StandardButton.Yes

    def _remove(self):
        name = self.saved.currentData()
        if name and self._confirm(f"Remove saved entry {name}? Study data is unchanged."):
            try:
                self.library.remove(name)
                self._refresh()
            except (OSError, ValueError, KeyError) as exc:
                self.status.setText(str(exc))

    def _load(self):
        name = self.saved.currentData()
        if not name:
            return
        try:
            row = self.library.entries()[name]
            self._reset()
            self.name.setText(name)
            for k, v in row.get("filters", {}).items():
                if k == "event_type":
                    self.event_type.setCurrentIndex(self.event_type.findData(v))
                elif k == "attributes":
                    self.fields[k].setText("; ".join(f"{a}={b}" for a, b in v.items()))
                elif v is not None:
                    self.fields[k].setText(str(v))
            self._run(name=name)
        except (OSError, ValueError, KeyError) as exc:
            self.status.setText(str(exc))

    def _search(self):
        try:
            self._run(filters=self._filters())
        except ValueError as exc:
            self.status.setText(str(exc))

    def _run(self, *, filters=None, name=None):
        client = self.host.require_client()
        if client is None:
            return
        query = self.host.query_client()
        library = self.library
        self._fill([])
        self.status.setText("Reading the catalog…")

        def job(on_progress):
            if name is not None:
                rows, missing = library.load(name, query=query, on_progress=on_progress)
            else:
                rows = find_studies(client, filters, query=query, on_progress=on_progress)
                missing = []
            return library, rows, missing

        worker = Worker(job)
        worker.finished_value.connect(self._done)
        worker.failed.connect(self._failed)
        worker.progress.connect(self._progress)
        self.host.set_busy(True)
        self.host.start_worker(worker)

    def _progress(self, message, progress):
        if self.library:
            self.status.setText(message)

    def _failed(self, message):
        self.host.set_busy(False)
        if self.library:
            self.status.setText(message)

    def _done(self, result):
        self.host.set_busy(False)
        library, rows, missing = result
        if library is not self.library:
            return
        self._fill(rows)
        note = f" · Missing IDs: {', '.join(missing)}" if missing else ""
        self.status.setText(f"{len(rows)} studies · — means the criterion was not queried" + note)

    def _fill(self, rows):
        self.studies = rows
        self.table.setRowCount(len(rows))
        for i, s in enumerate(rows):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Checked)
            self.table.setItem(i, 0, check)
            rates = ", ".join(f"{r:g}" for r in sorted({c["sample_rate"] for c in s["channels"]}))
            for col, value in enumerate(
                [
                    s["study_id"],
                    s["name"],
                    len(s["channels"]),
                    rates,
                    s.get("common_seconds", "—"),
                    s.get("matching_events", "—"),
                    s.get("quality_score", "—"),
                ],
                1,
            ):
                text = f"{value:.3f}" if isinstance(value, float) else str(value)
                self.table.setItem(i, col, QTableWidgetItem(text))

    def _check(self, checked):
        for i in range(len(self.studies)):
            self.table.item(i, 0).setCheckState(
                Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
            )

    def _selected(self):
        return [
            s
            for i, s in enumerate(self.studies)
            if self.table.item(i, 0).checkState() == Qt.CheckState.Checked
        ]

    def _open(self):
        rows = self._selected()
        if not rows:
            self.status.setText("Check at least one study")
            return
        target = self.host.browse_page
        target._fill_table(rows)
        target.study_table.selectAll()
        self.host.switchTo(target)
