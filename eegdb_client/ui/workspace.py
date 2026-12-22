"""One database session per workspace. Child pages never look up a global connection."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QTabWidget, QSplitter, QMessageBox, QPushButton
from qfluentwidgets import InfoBar

from ..backends import TCPQueries, query_for
from ..transport import EEGDBStorageClient
from .pages.analysis_page import AnalysisPage
from .pages.browse_page import BrowsePage
from .pages.cohort_page import CohortPage
from .pages.maintenance_page import MaintenancePage
from .pages.quality_page import QualityPage
from .pages.review_page import ReviewPage
from .pages.task_page import TaskPage
from .pages.transfer_page import TransferPage
from .pages.upload_page import UploadPage
from .pages.waveform_page import WaveformPage
from .research_panel import ResearchPanel
from .workers import Worker


class DatabaseWorkspace(QTabWidget):
    def __init__(self, shell, client, title):
        super().__init__(shell)
        self.shell, self.client, self.title = shell, client, title
        self.studies = {}
        self._workers = set()
        self._busy = False
        self._refresh_pending = False
        self.setDocumentMode(True)
        self.setObjectName("sections")
        self.task_page = TaskPage(self)
        self.browse_page = BrowsePage(self)
        self.upload_page = UploadPage(self)
        self.transfer_page = TransferPage(self, export_only=True)
        self.quality_page = QualityPage(self)
        self.maintenance_page = MaintenancePage(self)
        self.cohort_page = CohortPage(self)
        for page, label in (
            (self.browse_page, "Studies"),
            (self.cohort_page, "Cohorts"),
            (self.quality_page, "Batch quality"),
            (self.upload_page, "Import"),
            (self.transfer_page, "Export"),
            (self.task_page, "Tasks"),
            (self.maintenance_page, "Maintenance"),
        ):
            self.addTab(page, label)
        self.task_page.studies_changed.connect(self._imported)
        self.currentChanged.connect(self._refresh_if_needed)
        self._sync_pages()

    def _imported(self):
        self._refresh_pending = True

    def _refresh_if_needed(self):
        if (
            self._refresh_pending
            and self.currentWidget() is self.browse_page
            and not self.is_busy()
            and self.is_connected()
            and not self.shell._closing
        ):
            self._refresh_pending = False
            self.browse_page._refresh_studies()

    def is_connected(self):
        return self.client.is_connected

    def require_client(self):
        if self.is_connected():
            return self.client
        self.handle_tcp_failure("Disconnected", "Close this database and reopen it.")
        return None

    def selected_study_id(self):
        return (self.browse_page._selected_study() or {}).get("study_id", "")

    def query_client(self):
        if isinstance(self.client, EEGDBStorageClient):
            return query_for(self.client)
        return TCPQueries(self.client)

    def is_busy(self):
        return self._busy or bool(self._workers) or bool(self.task_page.active)

    def set_busy(self, busy):
        self._busy = busy
        self._sync_pages()

    def _sync_pages(self):
        for i in range(self.count()):
            self.widget(i).set_connected(self.is_connected())
        for tab in self.studies.values():
            tab.setEnabled(self.is_connected() and not self.is_busy())
        self.setTabText(
            self.indexOf(self.task_page),
            "Tasks" + (f" ({len(self.task_page.active)})" if self.task_page.active else ""),
        )
        self.shell.update_status()
        self._refresh_if_needed()

    def start_worker(self, worker):
        self._workers.add(worker)

        def finished():
            self._workers.discard(worker)
            worker.deleteLater()
            self._sync_pages()

        worker.finished.connect(finished)
        worker.start()

    def run_job(self, fn, done, failed):
        if self.is_busy():
            return
        worker = Worker(lambda on_progress: fn())
        worker.finished_value.connect(done)
        worker.failed.connect(failed)
        self.start_worker(worker)
        self._sync_pages()

    def handle_tcp_failure(self, title, message):
        self.set_busy(False)
        InfoBar.error(title=title, content=message, parent=self.shell, duration=6500)

    def switchTo(self, page):
        self.shell.tabs.setCurrentWidget(self)
        self.setCurrentWidget(page)

    def show_study(self, study_id, *, analysis=False, **bounds):
        if self.is_busy() or not study_id:
            return
        tab = self.studies.get(study_id)
        if tab is None:
            name = (
                next(
                    (s.get("name") for s in self.browse_page._studies if s["study_id"] == study_id),
                    "",
                )
                or study_id
            )
            tab = StudyWorkspace(self, study_id, name)
            self.studies[study_id] = tab
            self.shell.add_tab(tab, name, f"{self.title} / {name} / {study_id}")
        self.shell.tabs.setCurrentWidget(tab)
        tab.setCurrentIndex(1 if analysis else 0)
        if not tab.wave.view or bounds:
            tab.wave.open_study(study_id, **bounds)
        return tab

    def release(self):
        self.client.close()
        self._sync_pages()


class StudyWorkspace(QTabWidget):
    def __init__(self, database, study_id, name):
        super().__init__(database.shell)
        self.database, self.study_id, self.name = database, study_id, name
        self.setObjectName("sections")
        self.setDocumentMode(True)
        self.wave = WaveformPage(database, bound=True)
        self.research = ResearchPanel(database, study_id, self.wave)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(self.wave)
        self.split.addWidget(self.research)
        self.split.setStretchFactor(0, 1)
        self.split.setChildrenCollapsible(False)
        self.research.hide()
        self.analysis = AnalysisPage(database)
        self.analysis.open_study(study_id)
        self.analysis.study.setReadOnly(True)
        self.quality = QualityPage(database, study_id=study_id)
        self.review = ReviewPage(database)
        self.review.study_edit.setText(study_id)
        self.review.study_edit.setReadOnly(True)
        for page, label in (
            (self.split, "Waveforms"),
            (self.analysis, "Analysis"),
            (self.quality, "Quality"),
            (self.review, "Review"),
        ):
            self.addTab(page, label)
        for page in (self.wave, self.analysis, self.quality, self.review):
            page.set_connected(True)
        self.labels_button = QPushButton("Annotations")
        self.labels_button.setObjectName("command")
        self.labels_button.setCheckable(True)
        self.labels_button.toggled.connect(self.toggle_labels)
        self.setCornerWidget(self.labels_button)
        self.currentChanged.connect(self._section)
        self._last_bounds = None
        self.wave.view_loaded.connect(self._update_analysis)

    def toggle_labels(self, checked):
        if checked:
            self.setCurrentIndex(0)
        self.research.setVisible(checked)
        if checked and not self.research.loaded:
            self.research.refresh()

    def _section(self, index):
        if index != 0:
            self.labels_button.setChecked(False)
        if index == 2 and not self.database.is_busy():
            self.quality.load_map()
        self._update_analysis()

    def _update_analysis(self):
        if self.currentIndex() == 1 and self.wave.view:
            sel = self.wave.plot.selection
            if sel:
                bounds = (sel.channel_id, sel.start, sel.end)
            else:
                trace = self.wave.view.raw[0]
                bounds = (trace.channel.id, trace.start, trace.start + len(trace.values))
            if bounds != self._last_bounds:
                self._last_bounds = bounds
                self.analysis.open_study(
                    self.study_id, channel_id=bounds[0], start_index=bounds[1], end_index=bounds[2]
                )

    def allow_close(self):
        if not self.research.dirty:
            return True
        return (
            QMessageBox.question(
                self,
                "Unsaved annotations",
                f"Discard unsaved edits for {self.name}?",
                QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            == QMessageBox.StandardButton.Discard
        )
