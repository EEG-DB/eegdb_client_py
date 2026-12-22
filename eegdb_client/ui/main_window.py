"""EEGDB Studio: independent database sessions and study documents."""

from __future__ import annotations

import logging
from pathlib import Path

from PyQt6.QtCore import QSettings, Qt, QTimer, QPointF
from PyQt6.QtGui import QAction, QColor, QIcon, QKeySequence, QPainter, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTabWidget,
    QToolButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FluentIcon as FIF, InfoBar, Theme, setTheme, setThemeColor

from ..backends import source_key
from ..catalog import database_paths, new_database_path
from ..logging_config import configure_logging, install_exception_hook
from ..transport import EEGDBStorageClient
from .pages.connect_page import ConnectPage
from .workers import Worker
from .workspace import DatabaseWorkspace, StudyWorkspace

logger = logging.getLogger(__package__)


def logo():
    pix = QPixmap(72, 72)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#007e78"))
    p.drawRoundedRect(1, 1, 70, 70, 18, 18)
    p.setPen(
        QPen(
            QColor("white"),
            4,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
    )
    p.drawPolyline(
        QPolygonF(
            [
                QPointF(x, y)
                for x, y in [(10, 37), (20, 37), (26, 25), (34, 54), (43, 15), (50, 37), (62, 37)]
            ]
        )
    )
    p.end()
    return QIcon(pix)


def action_button(text, icon, fn):
    button = QPushButton(text)
    button.setIcon(icon.icon())
    button.setObjectName("command")
    button.setCursor(Qt.CursorShape.PointingHandCursor)
    button.clicked.connect(lambda _: fn())
    return button


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        setTheme(Theme.LIGHT)
        setThemeColor("#007e78")
        self.setWindowTitle("EEGDB Studio")
        self.setWindowIcon(logo())
        rect = self.screen().availableGeometry()
        self.resize(min(1380, rect.width()), min(900, rect.height()))
        self.settings = QSettings("eegdb", "eegdb_client")
        self.databases = {}
        self.sources = {}
        self._opening = set()
        self._closing = False
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.header = QFrame()
        self.header.setObjectName("header")
        bar = QHBoxLayout(self.header)
        bar.setContentsMargins(16, 10, 16, 10)
        mark = QLabel()
        mark.setPixmap(self.windowIcon().pixmap(32, 32))
        bar.addWidget(mark)
        title = QLabel("EEGDB Studio")
        title.setObjectName("brand")
        bar.addWidget(title)
        self.explorer_button = action_button("", FIF.MENU, self.toggle_explorer)
        self.explorer_button.setToolTip("Toggle Explorer")
        self.explorer_button.setCheckable(True)
        self.explorer_button.setChecked(True)
        bar.addWidget(self.explorer_button)
        bar.addWidget(action_button("Local folder", FIF.FOLDER, self.pick_root))
        bar.addWidget(action_button("Connect server", FIF.CONNECT, self.connect_server))
        bar.addStretch()
        self.tasks = action_button("Tasks", FIF.DOWNLOAD, self.show_tasks)
        bar.addWidget(self.tasks)
        bar.addWidget(action_button("Focus", FIF.FULL_SCREEN, self.focus_mode))
        root.addWidget(self.header)
        self.split = QSplitter()
        root.addWidget(self.split, 1)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(10, 12, 10, 12)
        heading = QHBoxLayout()
        label = QLabel("EXPLORER")
        label.setObjectName("eyebrow")
        heading.addWidget(label)
        heading.addStretch()
        for icon, hint, fn in [
            (FIF.SYNC, "Refresh source", self.refresh),
            (FIF.ADD, "New local database", self.new_database),
            (FIF.CLOSE, "Remove from Explorer (open databases stay connected)", self.remove_source),
        ]:
            tool = QToolButton()
            tool.setToolTip(hint)
            tool.setIcon(icon.icon())
            tool.clicked.connect(lambda _, callback=fn: callback())
            heading.addWidget(tool)
        side.addLayout(heading)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(17)
        self.tree.setUniformRowHeights(True)
        self.tree.itemActivated.connect(self.activate)
        self.tree.setExpandsOnDoubleClick(False)
        side.addWidget(self.tree, 1)
        self.empty = QLabel("Add a folder or server to browse databases.")
        self.empty.setWordWrap(True)
        self.empty.setObjectName("hint")
        side.insertWidget(1, self.empty)
        side.addWidget(action_button("New local database", FIF.ADD, self.new_database))
        self.split.addWidget(self.sidebar)
        self.tabs = QTabWidget()
        self.tabs.setObjectName("documents")
        self.tabs.setMovable(True)
        self.tabs.setTabsClosable(True)
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setExpanding(False)
        self.tabs.tabBar().setElideMode(Qt.TextElideMode.ElideMiddle)
        self.tabs.tabCloseRequested.connect(self.close_tab)
        self.split.addWidget(self.tabs)
        self.split.setStretchFactor(1, 1)
        self.split.setSizes([244, self.width() - 244])
        self.split.setCollapsible(1, False)
        self.connect_page = ConnectPage(self)
        self.tabs.addTab(self.connect_page, FIF.HOME.icon(), "Sources")
        tabbar = self.tabs.tabBar()
        for pos in tabbar.ButtonPosition:
            tabbar.setTabButton(0, pos, None)
        self.tabs.currentChanged.connect(self._document_changed)
        self.status = QLabel()
        self.status.setObjectName("status")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        root.addWidget(self.status)
        for key, callback in [
            ("Ctrl+W", lambda: self.close_tab(self.tabs.currentIndex())),
            ("F11", self.focus_mode),
            ("Ctrl+O", self.pick_root),
            ("Esc", self.exit_focus),
        ]:
            action = QAction(self)
            action.setShortcut(QKeySequence(key))
            action.triggered.connect(lambda _, fn=callback: fn())
            self.addAction(action)
        self.setStyleSheet(STYLE)
        self.update_status()
        for path in self.settings.value("studio/roots", [], type=list):
            if Path(path).is_dir():
                self.add_root(path, remember=False)

    def toggle_explorer(self):
        self.sidebar.setVisible(self.explorer_button.isChecked())
        if self.split.sizes()[0] == 0:
            self.split.setSizes([244, self.width() - 244])

    def _adapt_explorer(self):
        show = self.width() >= 1024 or self.tabs.currentWidget() is self.connect_page
        self.explorer_button.setChecked(show)
        self.sidebar.setVisible(show and not self.header.isHidden())

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if (event.oldSize().width() < 1024) != (event.size().width() < 1024):
            self._adapt_explorer()

    def _document_changed(self):
        if self.width() < 1024:
            self._adapt_explorer()
        db = self.active_database()
        if db:
            for parent, source in self.sources.values():
                local = isinstance(source, Path)
                if local != isinstance(db.client, EEGDBStorageClient):
                    continue
                if not local and self.server_key(source) != self.server_key(db.client):
                    continue
                target = db.client.path if local else db.client.database
                for index in range(parent.childCount()):
                    child = parent.child(index)
                    if child.data(0, Qt.ItemDataRole.UserRole) == target:
                        self.tree.setCurrentItem(child)
                        break
        self.update_status()

    def focus_mode(self):
        focus = not self.header.isHidden()
        self.sidebar.setVisible(not focus and self.explorer_button.isChecked())
        for item in (self.header, self.tabs.tabBar(), self.status):
            item.setVisible(not focus)

    def exit_focus(self):
        if self.header.isHidden():
            self.focus_mode()

    def show_tasks(self):
        db = self.active_database()
        if db:
            db.switchTo(db.task_page)

    def connect_server(self):
        self.tabs.setCurrentWidget(self.connect_page)
        self.connect_page.mode.setCurrentIndex(0)
        self.connect_page.host_edit.setFocus()

    def active_database(self):
        tab = self.tabs.currentWidget()
        if isinstance(tab, StudyWorkspace):
            return tab.database
        if isinstance(tab, DatabaseWorkspace):
            return tab
        return None

    def update_status(self):
        db = self.active_database()
        tab = self.tabs.currentWidget()
        self.tasks.setEnabled(bool(db))
        total = sum(len(d.task_page.active) for d in self.databases.values())
        self.tasks.setText(f"Tasks ({total})" if total else "Tasks")
        source = db.title if db else "Sources"
        if db and isinstance(db.client, EEGDBStorageClient):
            path = db.client.path
            source = f"{path.parent.name} / {path.name}"
        if isinstance(tab, StudyWorkspace):
            source += f"   /   {tab.name}   ·   {tab.study_id}"
        count = len(self.databases)
        self.status.setText(
            f"  {count} open database{'s' if count != 1 else ''}     |     {source}"
        )
        self.status.setToolTip(self.tabs.tabToolTip(self.tabs.currentIndex()) or source)
        self.empty.setVisible(not self.sources)

    def add_tab(self, page, title, tip):
        icon = FIF.HEART if isinstance(page, StudyWorkspace) else FIF.FOLDER
        i = self.tabs.addTab(page, icon.icon(), title)
        self.tabs.setTabToolTip(i, tip)
        if isinstance(page, StudyWorkspace):
            self._study_titles(page.name)
        self.tabs.setCurrentIndex(i)

    def _study_titles(self, name):
        matches = [
            s for db in self.databases.values() for s in db.studies.values() if s.name == name
        ]
        for study in matches:
            client = study.database.client
            db = client.path.name if isinstance(client, EEGDBStorageClient) else client.database
            label = f"{name} · {db}" if len(matches) > 1 else name
            self.tabs.setTabText(self.tabs.indexOf(study), label)

    def start_worker(self, worker):
        self._opening.add(worker)
        self.connect_page.set_busy(True)
        self.tree.setEnabled(False)

        def finished():
            self._opening.discard(worker)
            worker.deleteLater()
            self.connect_page.set_busy(bool(self._opening))
            self.tree.setEnabled(not self._opening)

        worker.finished.connect(finished)
        worker.start()

    def error(self, message):
        InfoBar.error(title="Data source", content=message, parent=self, duration=6000)

    def pick_root(self):
        folder = QFileDialog.getExistingDirectory(self, "Select a local database root")
        if folder:
            self.add_root(folder)

    def remember_roots(self):
        self.settings.setValue(
            "studio/roots", [str(k) for k in self.sources if isinstance(k, Path)]
        )

    def add_root(self, folder, remember=True):
        try:
            path = Path(folder).expanduser().resolve(strict=True)
            paths = database_paths(path)
        except (ValueError, OSError) as exc:
            self.error(str(exc))
            return False
        self.populate(path, path.name or str(path), path, paths)
        if remember:
            self.remember_roots()
        return True

    @staticmethod
    def server_key(client):
        return (client.host, client.port, client.username, client.http_url, client.ca_file)

    def add_server(self, client, names, profile=""):
        key = self.server_key(client)
        label = profile or f"{client.username}@{client.host}:{client.port}"
        self.populate(key, label, client, names)

    def populate(self, key, label, source, entries):
        if key in self.sources:
            item = self.sources[key][0]
            item.takeChildren()
        else:
            item = QTreeWidgetItem(self.tree)
            item.setData(0, Qt.ItemDataRole.UserRole, key)
        self.sources[key] = (item, source)
        local = isinstance(source, Path)
        item.setIcon(0, (FIF.FOLDER if local else FIF.CONNECT).icon())
        item.setText(0, label)
        item.setToolTip(0, str(key))
        for entry in entries:
            child = QTreeWidgetItem(item, [entry.name if local else entry])
            child.setIcon(0, FIF.DOCUMENT.icon())
            child.setData(0, Qt.ItemDataRole.UserRole, entry)
            child.setToolTip(0, str(entry))
        item.setExpanded(True)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        if not self.header.isHidden():
            self.explorer_button.setChecked(True)
            self.toggle_explorer()
        self.update_status()
        self.status.setText(
            f"  {label}    ·    {len(entries)} databases    ·    Double-click to open"
        )

    def current_source(self):
        item = self.tree.currentItem()
        if item is not None:
            return self.sources[(item.parent() or item).data(0, Qt.ItemDataRole.UserRole)][1]
        return None

    def refresh(self):
        source = self.current_source()
        if isinstance(source, Path):
            self.add_root(source)
        elif source is not None and not self._opening:
            label = (self.tree.currentItem().parent() or self.tree.currentItem()).text(0)
            worker = Worker(lambda on_progress: source.list_databases())
            worker.finished_value.connect(lambda names: self.add_server(source, names, label))
            worker.failed.connect(self.error)
            self.start_worker(worker)

    def remove_source(self):
        item = self.tree.currentItem()
        if item is None or self._opening:
            return
        item = item.parent() or item
        key = item.data(0, Qt.ItemDataRole.UserRole)
        self.sources.pop(key)
        self.tree.takeTopLevelItem(self.tree.indexOfTopLevelItem(item))
        self.remember_roots()
        self.update_status()

    def new_database(self):
        root = self.current_source()
        if not isinstance(root, Path) or (root / "meta" / "meta.db").is_file():
            folder = QFileDialog.getExistingDirectory(self, "Choose a parent folder")
            if not folder:
                return
            root = Path(folder)
        name, ok = QInputDialog.getText(self, "New database", f"Database name in {root}")
        if ok:
            try:
                self.open_client(EEGDBStorageClient(new_database_path(root, name)), root)
            except (ValueError, OSError) as exc:
                self.error(str(exc))

    def activate(self, item, column):
        if item.parent() is None:
            item.setExpanded(not item.isExpanded())
            return
        source = self.sources[item.parent().data(0, Qt.ItemDataRole.UserRole)][1]
        entry = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(source, Path):
            if not (entry / "meta" / "meta.db").is_file():
                self.error("Database moved or removed. Refresh the folder.")
                return
            client = EEGDBStorageClient(entry)
        else:
            client = source.for_database(entry)
        self.open_client(client)

    def open_client(self, client, root=None):
        opened = self.databases.get(source_key(client))
        if opened:
            self.tabs.setCurrentWidget(opened)
            return

        def opened_database(result):
            if root is not None:
                self.add_root(root)
            self.add_database(result)

        def connect(on_progress):
            client.connect()
            return client

        worker = Worker(connect)
        worker.finished_value.connect(opened_database)
        worker.failed.connect(self.error)
        self.start_worker(worker)

    def add_database(self, client):
        key = source_key(client)
        if key in self.databases:
            db = self.databases[key]
            if db.client is not client:
                client.close()
            self.tabs.setCurrentWidget(db)
            return db
        if isinstance(client, EEGDBStorageClient):
            name, title = client.path.name, str(client.path)
        else:
            name = client.database
            title = f"{client.username}@{client.host}:{client.port} / {name}"
        db = DatabaseWorkspace(self, client, title)
        self.databases[key] = db
        self.add_tab(db, name, title)
        db.browse_page._refresh_studies()
        return db

    def close_tab(self, index):
        tab = self.tabs.widget(index)
        if not isinstance(tab, (StudyWorkspace, DatabaseWorkspace)):
            return
        db = tab.database if isinstance(tab, StudyWorkspace) else tab
        if db.is_busy():
            self.status.setText("  Wait for the database operation to finish or pause its tasks.")
            return
        children = [tab] if tab is not db else list(db.studies.values())
        if any(not child.allow_close() for child in children):
            return
        for child in children:
            db.studies.pop(child.study_id)
            self.tabs.removeTab(self.tabs.indexOf(child))
            self._study_titles(child.name)
            child.deleteLater()
        if tab is db:
            self.databases.pop(source_key(db.client))
            db.release()
            self.tabs.removeTab(self.tabs.indexOf(db))
            db.deleteLater()
        self.update_status()

    def closeEvent(self, event):
        if not self._closing:
            if any(
                not s.allow_close() for db in self.databases.values() for s in db.studies.values()
            ):
                event.ignore()
                return
            self._closing = True
            self.setEnabled(False)
        for db in self.databases.values():
            if db.task_page.active:
                db.task_page.pause_all()
        if self._opening or any(db.is_busy() for db in self.databases.values()):
            event.ignore()
            QTimer.singleShot(120, self.close)
            return
        for db in self.databases.values():
            db.release()
        super().closeEvent(event)


STYLE = """
QMainWindow, QFrame#header { background: #ffffff; }
QFrame#header {border-bottom: 1px solid #dce4e9;}
QLabel#brand {font-size:17px; font-weight:700; color:#122735; padding: 0 6px;}
QLabel#eyebrow {font-size:11px; font-weight:700; color:#526678; padding-left:7px;}
QLabel#hint {color:#607383; padding:12px 7px;}
QLabel#status {background:#eaf2f3; color:#305456; padding:5px; font-size:12px;}
QFrame#sidebar, QTreeWidget {background:#f2f6f8; border:none; color:#243846;}
QTreeWidget::item {height:33px; border-radius:5px; padding-left:3px;}
QTreeWidget::item:selected {background:#d5edea; color:#145b58;}
QTreeWidget::item:hover {background:#e5eeef;}
QToolButton {background:transparent; border:0; padding:5px;}
QPushButton#command {
 border:1px solid #d8e0e5; background:white; border-radius:6px; color:#244353; padding:6px 11px;}
QPushButton#command:hover,QToolButton:hover {background:#e7f3f2;}
QPushButton#command:checked {background:#dcf3ef; color:#00665e; border-color:#b6dfd8;}
QPushButton#command:disabled {color:#899aa6;}
QSplitter::handle {background:#dde6eb; width:1px;}
QTabWidget::pane {border:0; background:white;}
QTabWidget#documents > QTabBar::tab {padding:10px 15px; color:#435b69; background:#f0f4f6; border-right:1px solid #dbe5ea;}
QTabWidget#documents > QTabBar::tab:selected {background:white; border-top:2px solid #00847b; color:#124c48;}
QTabWidget#sections > QTabBar::tab {padding:11px 14px; background:white; color:#506270;}
QTabWidget#sections > QTabBar::tab:selected {border-bottom:2px solid #00847b; color:#00756e; font-weight:600;}
"""


def run_app():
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
