"""Keep the navigation available even when a form exceeds the work area."""

from PyQt6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget


def page_layout(page: QWidget) -> QVBoxLayout:
    outer = QVBoxLayout(page)
    outer.setContentsMargins(0, 0, 0, 0)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    scroll.setFrameShape(QFrame.Shape.NoFrame)
    body = QWidget()
    scroll.setWidget(body)
    scroll.viewport().setAutoFillBackground(False)
    body.setAutoFillBackground(False)
    outer.addWidget(scroll)
    return QVBoxLayout(body)
