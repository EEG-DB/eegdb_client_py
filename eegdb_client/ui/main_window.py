"""Fluent desktop main window: Connect / Upload / Browse."""

from __future__ import annotations

import logging
from typing import Optional

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import QApplication
from qfluentwidgets import (
    FluentIcon as FIF,
    FluentWindow,
    NavigationItemPosition,
    Theme,
    setTheme,
)

from ..backends import query_for
from ..transport.storage_client import EEGDBStorageClient
from ..transport.tcp_client import EEGDBTCPClient
from ..logging_config import configure_logging, install_exception_hook
from .pages.analysis_page import AnalysisPage
from .pages.waveform_page import WaveformPage
from .pages.browse_page import BrowsePage
from .pages.cohort_page import CohortPage
from .pages.maintenance_page import MaintenancePage
from .pages.connect_page import ConnectPage
from .pages.quality_page import QualityPage
from .pages.review_page import ReviewPage
from .pages.transfer_page import TransferPage
from .pages.upload_page import UploadPage
from .pages.task_page import TaskPage
from .workers import Worker

logger = logging.getLogger(__package__)


class MainWindow(FluentWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("EEGDB Client")
        available = self.screen().availableGeometry()
        self.resize(min(1100, available.width()), min(780, available.height()))

        self._client: Optional[EEGDBTCPClient | EEGDBStorageClient] = None
        self._worker: Optional[Worker] = None
        self._busy = False

        self.task_page = TaskPage(self)
        self.connect_page = ConnectPage(self)
        self.upload_page = UploadPage(self)
        self.transfer_page = TransferPage(self)
        self.browse_page = BrowsePage(self)
        self.review_page = ReviewPage(self)
        self.quality_page = QualityPage(self)
        self.waveform_page = WaveformPage(self)
        self.analysis_page = AnalysisPage(self)
        self.maintenance_page = MaintenancePage(self)
        self.cohort_page = CohortPage(self)

        self.addSubInterface(self.connect_page, FIF.CONNECT, "Connect")
        for page, icon, label in (
            (self.upload_page, FIF.UP, "Upload"),
            (self.task_page, FIF.DOWNLOAD, "Tasks"),
            (self.browse_page, FIF.SEARCH, "Browse"),
            (self.waveform_page, FIF.HEART, "Waveforms"),
            (self.analysis_page, FIF.PIE_SINGLE, "Analysis"),
            (self.transfer_page, FIF.SYNC, "Transfer"),
            (self.quality_page, FIF.TILES, "Quality"),
            (self.review_page, FIF.VIEW, "Review"),
            (self.maintenance_page, FIF.SETTING, "Maintenance"),
            (self.cohort_page, FIF.FILTER, "Cohorts"),
        ):
            self.addSubInterface(page, icon, label, NavigationItemPosition.SCROLL)

        self.navigationInterface.addItem(
            routeKey="theme",
            icon=FIF.CONSTRACT,
            text="Theme",
            onClick=self._toggle_theme,
            selectable=False,
            position=NavigationItemPosition.BOTTOM,
        )

        self.connect_page.connectionChanged.connect(self._on_connection_changed)
        self._sync_pages()
        self._theme_dark = False
        setTheme(Theme.AUTO)

    @property
    def client(self) -> Optional[EEGDBTCPClient | EEGDBStorageClient]:
        return self._client

    def show_study(self, study_id, *, analysis=False, **bounds):
        page = self.analysis_page if analysis else self.waveform_page
        self.switchTo(page)
        page.open_study(study_id, **bounds)

    def selected_study_id(self) -> str:
        return (self.browse_page._selected_study() or {}).get("study_id", "")

    def query_client(self):
        if not self.is_connected():
            raise RuntimeError("open a data source first")
        return query_for(self.client)

    def is_connected(self) -> bool:
        return self._client is not None and self._client.is_connected

    def is_busy(self) -> bool:
        return self._busy or bool(self.task_page.active) or (self._worker is not None and self._worker.isRunning())

    def set_client(self, client: Optional[EEGDBTCPClient | EEGDBStorageClient]) -> None:
        if self._client is not None and client is not self._client:
            self._client.close()
            self._client = None
            if client is not None:
                self._sync_pages()
        self._client = client
        self.browse_page._fill_table([])
        self.review_page.study_edit.clear()
        self.review_page.summary.clear()
        self.review_page.plot.set_series([])
        self.setWindowTitle("EEGDB Client" if client is None else f"EEGDB · {client.host} / {client.database}")
        self._sync_pages()

    def require_client(self) -> Optional[EEGDBTCPClient | EEGDBStorageClient]:
        if not self.is_connected():
            from qfluentwidgets import InfoBar, InfoBarPosition

            InfoBar.warning(
                title="Not connected",
                content="Open a local or remote database first.",
                parent=self,
                position=InfoBarPosition.TOP,
                duration=3000,
            )
            return None
        return self._client

    def set_busy(self, busy: bool) -> None:
        self._busy = busy
        self._sync_pages()

    def start_worker(self, worker: Worker) -> None:
        self._worker = worker
        worker.finished.connect(self._sync_pages)
        worker.start()

    def handle_tcp_failure(self, title: str, message: str) -> None:
        logger.error("%s: %s", title, message)
        if self.is_connected():
            self.set_client(None)
            self.connect_page.on_forced_disconnect(f"{title}: {message}")
        else:
            from qfluentwidgets import InfoBar, InfoBarPosition

            InfoBar.error(
                title=title,
                content=message,
                parent=self,
                position=InfoBarPosition.TOP,
                duration=5000,
            )
        self.set_busy(False)

    def _on_connection_changed(self, connected: bool) -> None:
        logger.info("connection state changed: connected=%s", connected)
        self._sync_pages()
        if connected:
            self.switchTo(self.browse_page)

    def _sync_pages(self) -> None:
        connected = self.is_connected()
        busy = self.is_busy()
        self.connect_page.set_busy(busy)
        self.task_page.set_connected(connected)
        self.upload_page.set_connected(connected)
        self.transfer_page.set_connected(connected)
        self.browse_page.set_connected(connected)
        self.review_page.set_connected(connected)
        self.maintenance_page.set_connected(connected)
        self.cohort_page.set_connected(connected)
        self.quality_page.set_connected(connected)
        for page in (self.waveform_page, self.analysis_page):
            page.set_connected(connected)
            page.setEnabled(connected and not busy)

    def _toggle_theme(self) -> None:
        self._theme_dark = not self._theme_dark
        setTheme(Theme.DARK if self._theme_dark else Theme.LIGHT)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.task_page.active:
            self.task_page.pause_all()
            self.task_page.status.setText("Pausing transfers before closing…")
            self.setEnabled(False)
            event.ignore()
            QTimer.singleShot(150, self.close)
            return
        logger.info("application window closing")
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait()
        self.set_client(None)
        super().closeEvent(event)


def run_app() -> None:
    import sys

    log_path = configure_logging()
    install_exception_hook()
    logger.info("GUI starting; log file: %s", log_path)
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings)
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
