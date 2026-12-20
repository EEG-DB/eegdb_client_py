"""Connection settings page."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import urlsplit
from typing import TYPE_CHECKING

from PyQt6.QtCore import QSettings, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CardWidget,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    StrongBodyLabel,
    SubtitleLabel,
)

from ..page_layout import page_layout
from ...transport.storage_client import EEGDBStorageClient
from ..workers import Worker
from ...tls import default_https_url
from ...transport.tcp_client import EEGDBTCPClient

if TYPE_CHECKING:
    from ..main_window import MainWindow


class ConnectPage(QWidget):
    connectionChanged = pyqtSignal(bool)

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.setObjectName("connectPage")
        self._window = window
        self._settings = QSettings("eegdb", "eegdb_client")

        root = page_layout(self)
        root.setContentsMargins(36, 24, 36, 24)
        root.setSpacing(16)

        root.addWidget(SubtitleLabel("Data sources"))
        root.addWidget(BodyLabel("Open one database at a time. Stop any server using the same local directory first."))

        card = CardWidget()
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(20, 20, 20, 20)
        card_layout.setSpacing(14)

        form = QFormLayout()
        form.setSpacing(12)

        self.profile = QComboBox()
        self.profile.setEditable(True)
        self.profiles = json.loads(self._settings.value("profiles", "{}", type=str))
        self.profile.addItems(sorted(self.profiles))
        self.profile.setCurrentText("")
        self.forget = PushButton("Forget")
        self.forget.clicked.connect(self._forget)
        line = QHBoxLayout()
        line.addWidget(self.profile, 1)
        line.addWidget(self.forget)
        form.addRow("Profile (optional)", line)
        self.mode = QComboBox()
        self.mode.addItems(["Remote server", "Local directory"])
        form.addRow("Source", self.mode)
        self.path = LineEdit()
        self.path.setPlaceholderText("Existing database or new empty folder")
        self.pick = PushButton("Browse…")
        self.pick.clicked.connect(self._choose_directory)
        line = QHBoxLayout()
        line.addWidget(self.path, 1)
        line.addWidget(self.pick)
        form.addRow("Directory", line)
        self.http = LineEdit()
        self.http.setPlaceholderText("Default https://<host>:8080")
        self.ca = LineEdit()
        self.ca.setPlaceholderText("Optional path to a PEM certificate")
        self.host_edit = LineEdit()
        self.host_edit.setPlaceholderText("127.0.0.1")
        self.host_edit.setClearButtonEnabled(True)

        self.port_spin = SpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(8081)

        self.database_edit = LineEdit()
        self.database_edit.setPlaceholderText("default")
        self.database_edit.setClearButtonEnabled(True)

        self.username_edit = LineEdit()
        self.username_edit.setPlaceholderText("account username")
        self.username_edit.setClearButtonEnabled(True)

        self.password_edit = PasswordLineEdit()
        self.password_edit.setPlaceholderText("account password — not saved to disk")

        form.addRow(BodyLabel("Host"), self.host_edit)
        form.addRow("TCP port", self.port_spin)
        form.addRow("HTTPS endpoint", self.http)
        form.addRow("CA file", self.ca)
        form.addRow(BodyLabel("Database"), self.database_edit)
        form.addRow(BodyLabel("Username"), self.username_edit)
        form.addRow(BodyLabel("Password"), self.password_edit)
        card_layout.addLayout(form)

        self.status_label = StrongBodyLabel("Not connected")
        card_layout.addWidget(self.status_label)

        btn_row = QHBoxLayout()
        self.connect_btn = PrimaryPushButton("Connect")
        self.connect_btn.clicked.connect(self._toggle_connection)
        self.disconnect_btn = PushButton("Disconnect")
        self.disconnect_btn.clicked.connect(self._disconnect)
        self.disconnect_btn.setEnabled(False)
        btn_row.addWidget(self.connect_btn)
        btn_row.addWidget(self.disconnect_btn)
        btn_row.addStretch()
        card_layout.addLayout(btn_row)

        root.addWidget(card)
        root.addStretch()

        self.remote_fields = [self.host_edit, self.port_spin, self.http, self.ca, self.database_edit,
                              self.username_edit, self.password_edit]
        self._load_settings()
        self.profile.activated.connect(self._load_profile)
        self.mode.currentIndexChanged.connect(self._refresh_ui)
        self.profile.setCurrentText(self._settings.value("lastProfile", "", type=str))
        self._load_profile()
        self._refresh_ui()

    def client(self):
        return self._window.client

    def is_connected(self) -> bool:
        return self._window.is_connected()

    def set_busy(self, busy: bool) -> None:
        connected = self.is_connected()
        self.connect_btn.setEnabled(not busy and not connected)
        self.disconnect_btn.setEnabled(not busy and connected)
        editable = not (connected or busy)
        local = self.mode.currentIndex() == 1
        for field in self.remote_fields:
            field.setEnabled(editable and not local)
        for field in (self.path, self.pick):
            field.setEnabled(editable and local)
        for field in (self.profile, self.forget, self.mode):
            field.setEnabled(editable)

    def _choose_directory(self):
        path = QFileDialog.getExistingDirectory(self, "Open database or choose an empty folder")
        if path:
            self.path.setText(path)

    def _forget(self):
        name = self.profile.currentText().strip()
        if self.profiles.pop(name, None) is not None:
            self._settings.setValue("profiles", json.dumps(self.profiles))
            self.profile.removeItem(self.profile.findText(name))
            self.profile.setCurrentText("")
            self.password_edit.clear()

    def _load_profile(self, *_):
        profile = self.profiles.get(self.profile.currentText())
        self.password_edit.clear()
        if not profile:
            return
        self.mode.setCurrentIndex(int(profile["local"]))
        self.path.setText(profile.get("path", ""))
        self.host_edit.setText(profile.get("host", "127.0.0.1"))
        self.port_spin.setValue(profile.get("port", 8081))
        self.database_edit.setText(profile.get("database", "default"))
        self.username_edit.setText(profile.get("username", ""))
        self.http.setText(profile.get("http", ""))
        self.ca.setText(profile.get("ca_file", ""))

    def _load_settings(self) -> None:
        self.host_edit.setText(self._settings.value("host", "127.0.0.1", type=str) or "127.0.0.1")
        self.port_spin.setValue(int(self._settings.value("port", 8081)))
        self.database_edit.setText(self._settings.value("database", "default", type=str) or "default")
        self.username_edit.setText(self._settings.value("username", "", type=str) or "")

    def _save_settings(self) -> None:
        name = self.profile.currentText().strip()
        self._settings.setValue("lastProfile", name)
        local = self.mode.currentIndex() == 1
        if name:
            self.profiles[name] = (dict(local=True, path=str(self.client().path)) if local else
                dict(local=False, host=self.host_edit.text().strip(), port=self.port_spin.value(),
                     database=self.database_edit.text().strip(), username=self.username_edit.text().strip(),
                     http=self.http.text().strip(), ca_file=self.ca.text().strip()))
            self._settings.setValue("profiles", json.dumps(self.profiles))
            if self.profile.findText(name) == -1:
                self.profile.addItem(name)
            self.profile.setCurrentText(name)
        if local:
            return
        self._settings.setValue("host", self.host_edit.text().strip())
        self._settings.setValue("port", self.port_spin.value())
        self._settings.setValue("database", self.database_edit.text().strip())
        self._settings.setValue("username", self.username_edit.text().strip())

    def _toggle_connection(self) -> None:
        if self.is_connected():
            self._disconnect()
        else:
            self._connect()

    def _build_client(self):
        if self.mode.currentIndex() == 1:
            path = self.path.text().strip()
            if not path:
                raise ValueError("Choose a database directory")
            folder = Path(path).expanduser()
            if folder.exists() and not (folder / "meta" / "meta.db").is_file():
                if any(f.name != ".eegdb-client.lock" for f in folder.iterdir()):
                    raise ValueError("Choose an EEGDB directory or an empty folder")
            return EEGDBStorageClient(folder)
        host = self.host_edit.text().strip()
        if not host:
            raise ValueError("Enter a server host")
        url = self.http.text().strip() or default_https_url(host)
        parts = urlsplit(url)
        if (parts.scheme != "https" or not parts.hostname or parts.username is not None
                or parts.query or parts.fragment):
            raise ValueError("Use an HTTPS endpoint without credentials or query parameters")
        return EEGDBTCPClient(host, self.port_spin.value(),
                              database=self.database_edit.text().strip(),
                              username=self.username_edit.text().strip(),
                              password=self.password_edit.text(), http_url=url,
                              ca_file=self.ca.text().strip() or None)

    def _connect(self):
        try:
            client = self._build_client()
        except (ValueError, OSError) as exc:
            self._failed(str(exc))
            return
        self.status_label.setText("Opening…")
        self._window.set_busy(True)

        def job(on_progress):
            client.connect()
            return client

        worker = Worker(job)
        worker.finished_value.connect(self._opened)
        worker.failed.connect(self._failed)
        self._window.start_worker(worker)

    def _failed(self, message):
        self._window.set_busy(False)
        self.status_label.setText("Not connected")
        InfoBar.error(title="Open failed", content=message, parent=self._window,
                      position=InfoBarPosition.TOP, duration=5000)

    def _opened(self, client):
        self._window.set_client(client)
        self._save_settings()
        self.password_edit.clear()
        self.status_label.setText(f"Connected: {client.host} / {client.database}")
        self._window.set_busy(False)
        self.connectionChanged.emit(True)

    def _disconnect(self) -> None:
        self._window.set_client(None)
        self.status_label.setText("Not connected")
        self._refresh_ui()
        self.connectionChanged.emit(False)

    def on_forced_disconnect(self, reason: str = "") -> None:
        self.status_label.setText("Not connected")
        self._refresh_ui()
        self.connectionChanged.emit(False)
        if reason:
            InfoBar.error(
                title="Disconnected",
                content=reason,
                parent=self._window,
                position=InfoBarPosition.TOP,
                duration=5000,
            )

    def _refresh_ui(self) -> None:
        self.set_busy(self._window.is_busy())
