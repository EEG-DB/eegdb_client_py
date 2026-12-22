"""Browse / search / download studies."""

from __future__ import annotations

import os
import re
from typing import TYPE_CHECKING, Any

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QSplitter,
    QMessageBox,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CheckBox,
    ComboBox,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
    TableWidget,
    TextEdit,
)

from ..page_layout import page_layout
from ...transport.storage_client import EEGDBStorageClient
from ...transfer.tasks import Task
from ..study_dialog import StudyEditDialog

if TYPE_CHECKING:
    from ..workspace import DatabaseWorkspace


class BrowsePage(QWidget):
    def __init__(self, window: DatabaseWorkspace) -> None:
        super().__init__(window)
        self.setObjectName("browsePage")
        self._window = window
        self._studies: list[dict[str, Any]] = []

        root = page_layout(self)
        root.setContentsMargins(20, 16, 20, 14)
        root.setSpacing(12)

        title = QHBoxLayout()
        title.addWidget(SubtitleLabel("Studies"))
        self.counter = BodyLabel("")
        title.addWidget(self.counter)
        title.addStretch()
        self.filter = LineEdit()
        self.filter.setPlaceholderText("Filter by name or Study ID")
        self.filter.setMinimumWidth(240)
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        title.addWidget(self.filter)
        root.addLayout(title)

        search_row = QHBoxLayout()
        self.search_lab_edit = LineEdit()
        self.search_lab_edit.setPlaceholderText("lab (optional)")
        self.search_lab_edit.setClearButtonEnabled(True)
        self.search_paradigm_edit = LineEdit()
        self.search_paradigm_edit.setPlaceholderText("paradigm (optional)")
        self.search_paradigm_edit.setClearButtonEnabled(True)
        search_btn = PrimaryPushButton("Search")
        search_btn.clicked.connect(self._search_studies)
        refresh_btn = PushButton("Refresh")
        refresh_btn.clicked.connect(self._refresh_studies)
        search_row.addWidget(self.search_lab_edit)
        search_row.addWidget(self.search_paradigm_edit)
        search_row.addWidget(search_btn)
        search_row.addWidget(refresh_btn)
        for text, analysis in [("Open study", False), ("Analysis", True)]:
            button = PushButton(text)
            button.clicked.connect(lambda _, a=analysis: self._open_selected(a))
            search_row.addWidget(button)
        root.addLayout(search_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left = QWidget()
        left_layout = QVBoxLayout(left)
        left_layout.setContentsMargins(0, 0, 0, 0)
        self.study_table = TableWidget()
        self.study_table.setColumnCount(5)
        self.study_table.setHorizontalHeaderLabels(["Study ID", "Name", "Channels", "Samples", "Lab"])
        header = self.study_table.horizontalHeader()
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, width in [(0, 154), (2, 108), (3, 108), (4, 104)]:
            header.resizeSection(col, width)
        self.study_table.setEditTriggers(TableWidget.EditTrigger.NoEditTriggers)
        self.study_table.setBorderVisible(True)
        self.study_table.setBorderRadius(8)
        self.study_table.setSelectionBehavior(TableWidget.SelectionBehavior.SelectRows)
        self.study_table.setSelectionMode(TableWidget.SelectionMode.ExtendedSelection)
        self.study_table.cellDoubleClicked.connect(lambda *_: self._open_selected(False))
        self.study_table.itemSelectionChanged.connect(self._on_selection_changed)
        left_layout.addWidget(self.study_table)
        splitter.addWidget(left)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 0, 0, 0)
        right_layout.addWidget(StrongBodyLabel("Study details"))
        self.detail_view = TextEdit()
        self.detail_view.setReadOnly(True)
        self.detail_view.setPlaceholderText("Select a study to inspect attributes.")
        right_layout.addWidget(self.detail_view)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([700, 235])
        root.addWidget(splitter, stretch=1)

        dl_row = QHBoxLayout()
        dl_row.addWidget(BodyLabel("Format"))
        self.fmt_combo = ComboBox()
        self.fmt_combo.addItems(["edf", "bdf", "fif", "npz"])
        dl_row.addWidget(self.fmt_combo)

        self.local_decode_cb = CheckBox("Local decode (eegdb-codec)")
        self.codec_combo = ComboBox()
        self.codec_combo.addItems(["balanced", "fast", "smallest", "lz4", "zstd", "flac", "wavpack"])
        self.codec_combo.setEnabled(False)
        self.local_decode_cb.toggled.connect(self.codec_combo.setEnabled)
        dl_row.addWidget(self.local_decode_cb)
        self.codec_label = BodyLabel("Codec")
        dl_row.addWidget(self.codec_label)
        dl_row.addWidget(self.codec_combo)
        dl_row.addStretch()

        self.download_btn = PrimaryPushButton("Download selected")
        self.download_btn.clicked.connect(self._start_download)
        self.edit_btn = PushButton("Edit metadata")
        self.edit_btn.clicked.connect(self._edit_study)
        self.delete_btn = PushButton("Delete study")
        self.delete_btn.clicked.connect(self._delete_study)
        root.addLayout(dl_row)
        dl_row = QHBoxLayout()
        dl_row.addWidget(self.edit_btn)
        dl_row.addWidget(self.delete_btn)
        dl_row.addWidget(self.download_btn)
        dl_row.addStretch()
        root.addLayout(dl_row)

        self.status = BodyLabel("")
        root.addWidget(self.status)
        self.status.setWordWrap(True)

        self.set_connected(False)

    def set_connected(self, connected: bool) -> None:
        busy = self._window.is_busy()
        enabled = connected and not busy
        self.setEnabled(enabled)
        if not connected:
            self.status.clear()
            self.search_lab_edit.clear()
            self.search_paradigm_edit.clear()
        embedded = isinstance(self._window.client, EEGDBStorageClient)
        if embedded:
            self.local_decode_cb.setChecked(False)
        for widget in (self.local_decode_cb, self.codec_label, self.codec_combo):
            widget.setVisible(not embedded)
        self.local_decode_cb.setEnabled(not embedded)
        self.study_table.setEnabled(enabled)
        self.download_btn.setEnabled(enabled)
        single_selected = len(self._selected_studies()) == 1
        self.edit_btn.setEnabled(enabled and single_selected)
        self.delete_btn.setEnabled(enabled and single_selected)
        self.search_lab_edit.setEnabled(not busy)
        self.search_paradigm_edit.setEnabled(not busy)

    def set_busy(self, busy: bool) -> None:
        self.set_connected(self._window.is_connected())

    def _fill_table(self, studies: list) -> None:
        self.study_table.clearSelection()
        self._studies = list(studies)
        self.study_table.setRowCount(len(studies))
        for row, s in enumerate(studies):
            attrs = s.get("attributes") or {}
            lab = attrs.get("lab", "") if isinstance(attrs, dict) else ""
            self.study_table.setItem(row, 0, QTableWidgetItem(s.get("study_id", "")))
            self.study_table.setItem(row, 1, QTableWidgetItem(s.get("name", "")))
            self.study_table.setItem(row, 2, QTableWidgetItem(str(s.get("num_channels", ""))))
            self.study_table.setItem(row, 3, QTableWidgetItem(str(s.get("num_samples", ""))))
            self.study_table.setItem(row, 4, QTableWidgetItem(str(lab)))
            for col in (0, 1, 4):
                item = self.study_table.item(row, col)
                item.setToolTip(item.text())
        self.detail_view.clear()
        self._filter()

    def _filter(self):
        text = self.filter.text().strip().casefold()
        self.study_table.clearSelection()
        count = 0
        for i, study in enumerate(self._studies):
            visible = not text or any(text in str(study.get(k, "")).casefold() for k in ("name", "study_id"))
            self.study_table.setRowHidden(i, not visible)
            count += visible
        self.counter.setText(f"{count:,} of {len(self._studies):,}")
        self.status.setText("Double-click a study to open waveforms." if count else
                            "No matching studies." if text else "No studies found. Use Import to add recordings.")

    def _selected_study(self) -> dict[str, Any] | None:
        studies = self._selected_studies()
        if len(studies) != 1:
            return None
        return studies[0]

    def _selected_studies(self) -> list[dict[str, Any]]:
        rows = sorted({idx.row() for idx in self.study_table.selectedIndexes()})
        return [self._studies[row] for row in rows if 0 <= row < len(self._studies)]

    def _on_selection_changed(self) -> None:
        study = self._selected_study()
        self.set_connected(self._window.is_connected())
        if study is None:
            count = len(self._selected_studies())
            self.detail_view.setPlainText(f"{count} studies selected" if count else "")
            return
        lines = [
            f"Study ID: {study.get('study_id', '')}",
            f"Name: {study.get('name', '')}",
            f"Channels: {study.get('num_channels', '')}",
            f"Samples: {study.get('num_samples', '')}",
            "",
            "Attributes:",
        ]
        attrs = study.get("attributes") or {}
        if isinstance(attrs, dict) and attrs:
            for key, value in attrs.items():
                lines.append(f"  {key}: {value}")
        else:
            lines.append("  (none)")
        self.detail_view.setPlainText("\n".join(lines))
        self._window.transfer_page.set_study(study["study_id"])

    def _open_selected(self, analysis):
        study = self._selected_study()
        if study:
            self._window.show_study(study["study_id"], analysis=analysis)
        else:
            self.status.setText("Select one study first.")

    def _edit_study(self) -> None:
        study = self._selected_study()
        client = self._window.require_client()
        if study is None or client is None:
            return
        dialog = StudyEditDialog(study, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        name, attrs = dialog.values()
        try:
            client.update_study(study["study_id"], name=name, attrs=attrs)
        except Exception as exc:
            self._window.handle_tcp_failure("Update failed", str(exc))
            return
        self._refresh_studies()
        InfoBar.success(
            title="Study updated",
            content=study["study_id"],
            parent=self._window,
            position=InfoBarPosition.TOP,
            duration=3000,
        )

    def _delete_study(self) -> None:
        study = self._selected_study()
        client = self._window.require_client()
        if study is None or client is None:
            return
        study_id = study.get("study_id", "")
        if study_id in self._window.studies:
            self.status.setText("Close this study tab before deleting it.")
            return
        answer = QMessageBox.question(
            self,
            "Delete study",
            f"Permanently delete {study_id} and all of its signal data?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            client.delete_study(study_id)
        except Exception as exc:
            self._window.handle_tcp_failure("Delete failed", str(exc))
            return
        self._refresh_studies()
        InfoBar.success(
            title="Study deleted",
            content=study_id,
            parent=self._window,
            position=InfoBarPosition.TOP,
            duration=3000,
        )

    def _run_list(self, title: str, fn) -> None:
        client = self._window.require_client()
        if client is None:
            return
        self.status.setText("Loading studies…")
        self._window.run_job(lambda: fn(client), self._fill_table,
                             lambda error: self.status.setText(f"{title} failed · {error}"))

    def _refresh_studies(self) -> None:
        self._run_list("Browse", lambda client: client.list_studies())

    def _search_studies(self) -> None:
        attrs = {}
        if self.search_lab_edit.text().strip():
            attrs["lab"] = self.search_lab_edit.text().strip()
        if self.search_paradigm_edit.text().strip():
            attrs["paradigm"] = self.search_paradigm_edit.text().strip()
        if not attrs:
            self._refresh_studies()
            return
        self._run_list("Search", lambda client: client.search_studies(attrs))

    def _start_download(self) -> None:
        studies = self._selected_studies()
        if not studies:
            InfoBar.warning(
                title="Download",
                content="Select one or more studies.",
                parent=self._window,
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return
        client = self._window.require_client()
        if client is None:
            return

        fmt = self.fmt_combo.currentText()
        def filename(study):
            name = re.sub(r'[^A-Za-z0-9._-]', "_", str(study["study_id"])).strip(".")
            return f"{name or 'study'}.{fmt}"

        if len(studies) == 1:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save as a new file", filename(studies[0]), f"*.{fmt}"
            )
            if not path:
                return
            targets = [(studies[0]["study_id"], path)]
        else:
            directory = QFileDialog.getExistingDirectory(self, "Export selected studies")
            if not directory:
                return
            targets = [(s["study_id"], os.path.join(directory, filename(s))) for s in studies]

        self._window.task_page.enqueue([
            Task("Download", os.path.abspath(path), study_id=str(study_id), fmt=fmt,
                 local_decode=self.local_decode_cb.isChecked(), block_codec=self.codec_combo.currentText())
            for study_id, path in targets
        ])
