"""Paginated QC heat map and cross-study review."""
from functools import partial

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (QAbstractItemView, QFileDialog, QHBoxLayout, QMessageBox,
                             QSpinBox, QTableWidgetItem, QWidget)
from qfluentwidgets import BodyLabel, LineEdit, PushButton, SubtitleLabel, TableWidget

from ..page_layout import page_layout
from ...quality import quality_report, quality_windows, save_report
from ..workers import Worker


class QualityPage(QWidget):
    def __init__(self, window, study_id=None):
        super().__init__(window)
        self.setObjectName("qualityPage")
        self.host = window
        self.study_id = study_id
        self.rows = []
        root = page_layout(self)
        root.addWidget(SubtitleLabel("Quality · channel × time"))
        top = QHBoxLayout()
        self.study = LineEdit()
        self.study.setPlaceholderText("Study ID or select in Studies")
        if study_id:
            self.study.setText(study_id)
            self.study.setReadOnly(True)
        top.addWidget(self.study)
        self.duration = QSpinBox()
        self.duration.setRange(1, 3600)
        self.duration.setValue(10)
        self.duration.setSuffix(" s / cell")
        self.page = QSpinBox()
        self.page.setRange(1, 1000000)
        self.page.setPrefix("Page ")
        top.addWidget(self.duration)
        top.addWidget(self.page)
        load = PushButton("Load map")
        load.clicked.connect(self.load_map)
        top.addWidget(load)
        root.addLayout(top)
        root.addWidget(BodyLabel("Stored annotations · green ≥90 / amber ≥60 / red <60 · blank = no samples · * = gaps"))
        self.grid = TableWidget()
        self.grid.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.grid.cellDoubleClicked.connect(self._jump)
        root.addWidget(self.grid, 2)
        actions = QHBoxLayout()
        for name, fn in [("Report selected studies", partial(self.report, False)),
                         ("Scan INT16 + report", partial(self.report, True)), ("Save CSV", self.save)]:
            button = PushButton("Report this study" if study_id and name.startswith("Report") else name)
            button.clicked.connect(lambda _, f=fn: f())
            actions.addWidget(button)
        root.addLayout(actions)
        self.summary = TableWidget()
        self.summary.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.summary.cellDoubleClicked.connect(self._show_study)
        root.addWidget(self.summary, 1)
        self.status = BodyLabel("Double-click a score to open waveforms. Batch actions use the Studies selection.")
        if study_id:
            self.status.setText("Double-click a score to inspect the corresponding waveform.")
        root.addWidget(self.status)

    def set_connected(self, connected):
        self.setEnabled(connected and not self.host.is_busy())
        if not connected:
            self.study.clear()
            self.rows = []
            self.status.clear()
            for table in (self.grid, self.summary):
                table.clear()
                table.setRowCount(0)
                table.setColumnCount(0)

    def run(self, fn, done):
        self.status.setText("Reading quality data…")
        self.host.set_busy(True)
        worker = Worker(fn)
        worker.progress.connect(lambda msg, frac: self.status.setText(f"{frac:.0%} · {msg}"))
        worker.finished_value.connect(done)
        worker.failed.connect(self.status.setText)
        worker.finished.connect(lambda: self.host.set_busy(False))
        self.host.start_worker(worker)

    def report(self, scan):
        studies = [] if self.study_id else self.host.browse_page._selected_studies()
        ids = [s["study_id"] for s in studies]
        if not ids and self.study.text().strip():
            ids = [self.study.text().strip()]
        if not ids:
            self.status.setText("Select studies in Studies first.")
            return
        if scan and QMessageBox.question(self, "Update quality annotations",
                f"Replace automatic detector results for {len(ids)} studies, starting with {ids[0]}? "
                "Manual marks are preserved.") != QMessageBox.StandardButton.Yes:
            return
        client = self.host.require_client()
        self.rows = []
        self.summary.setRowCount(0)
        self.run(lambda on_progress: quality_report(client, ids, scan=scan,
                                                    on_progress=on_progress), self._report)

    def _report(self, rows):
        self.rows = rows
        self.summary.setRowCount(len(rows))
        if rows:
            self.summary.setColumnCount(len(rows[0]))
            self.summary.setHorizontalHeaderLabels(list(rows[0]))
            for r, row in enumerate(rows):
                for c, v in enumerate(row.values()):
                    text = "—" if v is None else f"{v:.2f}" if isinstance(v, float) else str(v)
                    self.summary.setItem(r, c, QTableWidgetItem(text))
            self.summary.resizeColumnsToContents()
        self.status.setText(f"{len(rows)} channels · double-click a report row to load its map.")

    def _show_study(self, r, c):
        self.study.setText(self.rows[r]["study_id"])
        self.page.setValue(1)
        self.load_map()

    def load_map(self):
        sid = self.study.text().strip() or self.host.selected_study_id()
        if not sid:
            self.status.setText("Choose one study in Studies or enter a Study ID.")
            return
        self.study.setText(sid)
        client = self.host.require_client()
        seconds, page = self.duration.value(), self.page.value()-1
        self.grid.clearContents()
        self.run(lambda on_progress: quality_windows(client, sid, seconds, page),
                 lambda result: self._map(result, seconds, page))

    def _map(self, result, seconds, page):
        study, cells = result
        table = self.grid
        table.setRowCount(len(study["channels"]))
        table.setColumnCount(40)
        table.horizontalHeader().setDefaultSectionSize(72)
        table.setHorizontalHeaderLabels([f"{(40*page+i)*seconds}s" for i in range(40)])
        table.setVerticalHeaderLabels([f"{c['channel_id']} · {c['label']}" for c in study["channels"]])
        rows = {c["channel_id"]: i for i, c in enumerate(study["channels"])}
        for cell in cells:
            score = cell["score"]
            partial = cell["recorded"] < cell["end_index"]-cell["start_index"]
            item = QTableWidgetItem(f"{score:g}" + ("*" if partial else ""))
            item.setBackground(QColor("#197356" if score >= 90 else "#936100" if score >= 60 else "#b23445"))
            item.setForeground(QColor("white"))
            item.setToolTip(f"{cell['recorded']} samples · " + ", ".join(cell["issues"]))
            item.setData(Qt.ItemDataRole.UserRole, (study["study_id"], cell))
            table.setItem(rows[cell["channel_id"]], cell["column"], item)
        self.status.setText(f"{study['study_id']} · {len(cells)} windows · scores reflect available marks only.")

    def _jump(self, r, c):
        item = self.grid.item(r, c)
        if item:
            sid, cell = item.data(Qt.ItemDataRole.UserRole)
            self.host.show_study(sid, channel_id=cell["channel_id"], start_index=cell["start_index"],
                                 end_index=cell["end_index"])

    def save(self):
        if self.rows:
            path, _ = QFileDialog.getSaveFileName(self, "Save report", "quality.csv", "CSV (*.csv)")
            if path:
                try:
                    save_report(self.rows, path)
                    self.status.setText(path)
                except OSError as exc:
                    self.status.setText(str(exc))
