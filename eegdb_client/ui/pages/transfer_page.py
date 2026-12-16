"""Background study transfer and export tools."""

from PyQt6.QtWidgets import (
    QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QLineEdit, QPlainTextEdit,
    QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)
from qfluentwidgets import LineEdit, PrimaryPushButton, ProgressBar, PushButton, SubtitleLabel

from ...transfer.migrate import migrate_study
from ...transfer.selection import export_range
from ...transport import EEGDBStorageClient, EEGDBTCPClient
from ..workers import Worker


class TransferPage(QWidget):
    def __init__(self, window):
        super().__init__(window)
        self.setObjectName("transferPage")
        self._window = window
        root = QVBoxLayout(self)
        root.setContentsMargins(32, 20, 32, 20)
        root.addWidget(SubtitleLabel("Transfer & export"))
        self.study = LineEdit()
        self.study.setPlaceholderText("Source Study ID on the current connection")
        root.addWidget(self.study)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs)
        self._migration_tab()
        self._selection_tab()
        self.progress = ProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        root.addWidget(self.output, 1)
        self.set_connected(False)

    def _migration_tab(self):
        page = QWidget()
        self.tabs.addTab(page, "Copy study")
        layout = QFormLayout(page)
        self.backend = QComboBox()
        self.backend.addItems(["Local storage", "TLS server"])
        layout.addRow("Destination", self.backend)
        stack = QStackedWidget()
        self.backend.currentIndexChanged.connect(stack.setCurrentIndex)
        layout.addRow(stack)
        local, tcp = QWidget(), QWidget()
        stack.addWidget(local)
        stack.addWidget(tcp)
        self.path, self.library = LineEdit(), LineEdit()
        self.library.setPlaceholderText("Optional native library path")
        form = QFormLayout(local)
        form.addRow("Directory", self._browse(self.path, "folder"))
        form.addRow("Storage library", self.library)
        server = QFormLayout(tcp)
        self.host, self.port, self.database = LineEdit(), LineEdit(), LineEdit()
        self.port.setText("8081")
        self.database.setText("default")
        self.url, self.username, self.password = LineEdit(), LineEdit(), LineEdit()
        self.url.setPlaceholderText("Default https://host:8080")
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        for label, field in [("Host", self.host), ("TCP port", self.port), ("Database", self.database),
                             ("HTTPS URL", self.url), ("User", self.username), ("Password", self.password)]:
            server.addRow(label, field)
        self.manifest = LineEdit()
        self.manifest.setPlaceholderText("Select the same JSON file to resume or verify")
        layout.addRow("Manifest", self._browse(self.manifest, "JSON (*.json)"))
        self.copy_button = PrimaryPushButton("Copy and verify")
        self.copy_button.clicked.connect(self._copy)
        layout.addRow(self.copy_button)

    def _browse(self, field, kind):
        line = QHBoxLayout()
        line.addWidget(field)
        button = PushButton("Browse…")
        line.addWidget(button)

        def choose():
            if kind == "folder":
                path = QFileDialog.getExistingDirectory(self, "Select directory")
            else:
                path, _ = QFileDialog.getSaveFileName(self, "Choose file", field.text(), kind)
            if path:
                field.setText(path)

        button.clicked.connect(choose)
        return line

    def set_study(self, study_id):
        self.study.setText(str(study_id))

    def set_connected(self, connected):
        self._connected = connected
        self.set_busy(self._window.is_busy())
        if not connected:
            self.study.clear()
            self.channel_ids.clear()
            self.left.clear()
            self.right.clear()
            self.filename.clear()
            self.manifest.clear()
            self.output.clear()
            self.password.clear()
            self.progress.setValue(0)

    def set_busy(self, busy):
        self.tabs.setEnabled(self._connected and not busy)
        self.study.setEnabled(self._connected and not busy)

    def _copy(self):
        source = self._window.require_client()
        study_id, manifest = self.study.text().strip(), self.manifest.text().strip()
        if source is None or not study_id or not manifest:
            self.output.setPlainText("Select a study and a local manifest file.")
            return
        try:
            if self.backend.currentIndex() == 0:
                if not self.path.text().strip():
                    raise ValueError("Choose a target directory")
                destination = EEGDBStorageClient(self.path.text().strip(),
                                                 library_path=self.library.text().strip() or None)
            else:
                host = self.host.text().strip()
                if not host:
                    raise ValueError("Enter the target server host")
                destination = EEGDBTCPClient(host, int(self.port.text()), database=self.database.text(),
                                             username=self.username.text(), password=self.password.text(),
                                             http_url=self.url.text().strip() or f"https://{host}:8080")
        except ValueError as exc:
            self.output.setPlainText(str(exc))
            return

        def job(on_progress):
            with destination as target:
                result = migrate_study(source, target, study_id, manifest, on_progress=on_progress)
            return "\n".join([f"Verified Study {result['target_id']}", manifest, *result["warnings"]])

        self._start(job)

    def _start(self, job):
        if self._window.is_busy():
            return
        self._window.set_busy(True)
        self.progress.setValue(0)
        self.output.setPlainText("Working…")
        worker = Worker(job)
        worker.progress.connect(self._progress)
        worker.finished_ok.connect(self._done)
        worker.failed.connect(self._failed)
        self._window.start_worker(worker)

    def _progress(self, message, fraction):
        self.output.setPlainText(message)
        self.progress.setValue(int(fraction * 100))

    def _done(self, result):
        self._progress(result, 1)
        self._window.set_busy(False)

    def _failed(self, message):
        self._progress("Transfer failed — " + message, 0)
        self._window.set_busy(False)

    def _selection_tab(self):
        self.selection = QWidget()
        self.tabs.addTab(self.selection, "Export range")
        form = QFormLayout(self.selection)
        self.channel_ids = LineEdit()
        self.channel_ids.setPlaceholderText("Comma-separated channel IDs, blank for all")
        form.addRow("Channels", self.channel_ids)
        self.axis = QComboBox()
        self.axis.addItems(["Sample indices", "Microseconds since recording start"])
        form.addRow("Interval", self.axis)
        self.left, self.right = LineEdit(), LineEdit()
        form.addRow("Start (included)", self.left)
        form.addRow("End (excluded)", self.right)
        self.filename = LineEdit()
        self.filename.setPlaceholderText("NPZ retains gaps, annotations and original indices")
        form.addRow("Output", self._browse(self.filename, "Signals (*.npz *.edf *.bdf *.fif)"))
        button = PrimaryPushButton("Export raw signals")
        button.clicked.connect(self._export_selection)
        form.addRow(button)

    def set_selection(self, study_id, channel_ids, start, end):
        self.set_study(study_id)
        self.tabs.setCurrentWidget(self.selection)
        self.axis.setCurrentIndex(0)
        self.channel_ids.setText(", ".join(str(cid) for cid in channel_ids))
        self.left.setText(str(start))
        self.right.setText(str(end))
        self.filename.clear()

    def _export_selection(self):
        client = self._window.require_client()
        study_id, filename = self.study.text().strip(), self.filename.text().strip()
        if client is None or not study_id or not filename:
            self.output.setPlainText("Select a study and an output file.")
            return
        try:
            text = self.channel_ids.text().strip()
            ids = [int(part) for part in text.split(",")] if text else None
            start, end = int(self.left.text()), int(self.right.text())
        except ValueError:
            self.output.setPlainText("Use whole numbers for channel IDs and range bounds.")
            return
        time_us = self.axis.currentIndex() == 1

        def job(on_progress):
            return export_range(client, study_id, filename, start=start, end=end, time_us=time_us,
                                channels=ids, on_progress=on_progress)

        self._start(job)
