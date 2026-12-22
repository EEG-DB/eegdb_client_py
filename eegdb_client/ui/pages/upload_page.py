"""Upload page: pick file, edit attributes, upload."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from PyQt6.QtWidgets import QFileDialog, QHBoxLayout, QScrollArea, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    StrongBodyLabel,
    SubtitleLabel,
)

from ..page_layout import page_layout
from ...models import StudyAttrs
from ...transfer.tasks import Task
from ..attrs_form import StudyAttrsForm

if TYPE_CHECKING:
    from ..workspace import DatabaseWorkspace


class UploadPage(QWidget):
    def __init__(self, window: DatabaseWorkspace) -> None:
        super().__init__(window)
        self.setObjectName("uploadPage")
        self._window = window

        root = page_layout(self)
        root.setContentsMargins(36, 24, 36, 24)
        root.setSpacing(16)

        root.addWidget(SubtitleLabel("Upload"))
        root.addWidget(BodyLabel("Select an EEG file, fill study attributes, then import into the connected database."))

        file_card = CardWidget()
        file_layout = QVBoxLayout(file_card)
        file_layout.setContentsMargins(16, 16, 16, 16)
        file_layout.setSpacing(10)
        file_layout.addWidget(StrongBodyLabel("Source file"))
        self.file_summary = BodyLabel("No file selected")
        file_layout.addWidget(self.file_summary)

        file_row = QHBoxLayout()
        self._paths = []
        self.file_edit = LineEdit()
        self.file_edit.setPlaceholderText(
            "Path to .edf / .bdf / .fif / .cdt / .vhdr / .set / .xdf …"
        )
        self.file_edit.setClearButtonEnabled(True)
        self.file_edit.textChanged.connect(self._on_file_path_changed)
        browse_btn = PushButton("Browse…")
        browse_btn.clicked.connect(self._pick_file)
        file_row.addWidget(self.file_edit, stretch=1)
        file_row.addWidget(browse_btn)
        file_layout.addLayout(file_row)
        root.addWidget(file_card)

        self.attrs_form = StudyAttrsForm()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.attrs_form)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        root.addWidget(scroll, stretch=1)

        action_row = QHBoxLayout()
        self.upload_btn = PrimaryPushButton("Upload")
        self.upload_btn.clicked.connect(self._start_upload)
        action_row.addWidget(self.upload_btn)
        action_row.addStretch()
        root.addLayout(action_row)


        self.set_connected(False)

    def set_connected(self, connected: bool) -> None:
        busy = self._window.is_busy()
        enabled = connected and not busy
        self.upload_btn.setEnabled(enabled)
        self.setEnabled(not busy)
        if not connected:
            self.attrs_form.set_attrs(StudyAttrs())
            self.file_edit.clear()
            self._paths = []

    def set_busy(self, busy: bool) -> None:
        self.set_connected(self._window.is_connected())

    def _pick_file(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select EEG file",
            "",
            "EEG files (*.edf *.bdf *.fif *.cdt *.ceo *.dap *.rs3 *.rs4 *.vhdr *.set *.xdf)",
        )
        if paths:
            self.file_edit.setText(paths[0])
            self._paths = paths
            if len(paths) > 1:
                self.file_summary.setText(f"{len(paths)} files · Same attributes for all · First file shown")

    def _on_file_path_changed(self, path: str) -> None:
        self._paths = []
        path = path.strip()
        if not path:
            self.file_summary.setText("No file selected")
            return
        if not os.path.isfile(path):
            self.file_summary.setText("File not found")
            return
        name = os.path.basename(path)
        size_mb = os.path.getsize(path) / (1024 * 1024)
        ext = os.path.splitext(name)[1].lstrip(".").upper() or "?"
        self.file_summary.setText(f"{name}  ·  {ext}  ·  {size_mb:.2f} MB")

    def _start_upload(self) -> None:
        path = self.file_edit.text().strip()
        if not path or not os.path.isfile(path):
            InfoBar.warning(
                title="Upload",
                content="Select a valid file.",
                parent=self._window,
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return
        client = self._window.require_client()
        if client is None:
            return

        attrs = self.attrs_form.get_attrs().to_dict()
        self._window.task_page.enqueue([
            Task("Upload", os.path.abspath(filename), attrs=attrs)
            for filename in self._paths or [path]
        ])
