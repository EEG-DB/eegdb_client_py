"""A stacked strip chart. Source indices remain intact through plotting and selection."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PyQt6.QtCore import QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PyQt6.QtWidgets import QWidget

from .waveform_data import Trace, Window, envelope_indices


@dataclass(frozen=True)
class Selection:
    channel_id: int
    start: int
    end: int


class WaveformPlot(QWidget):
    readout = pyqtSignal(str)
    navigate = pyqtSignal(float, float)

    def __init__(self):
        super().__init__()
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMinimumSize(380, 265)
        self.view: Window | None = None
        self.traces: list[Trace] = []
        self.selection: Selection | None = None
        self.gain = 1.0
        self.marks = []
        self.research = []
        self.highlight = -1
        self._anchor = None
        self._cursor = None
        self._cache = None

    def set_view(self, view, traces):
        self.view, self.traces = view, traces
        self.selection = self._anchor = self._cursor = None
        self.refresh()

    def refresh(self):
        self._cache = None
        self.update()

    def area(self):
        return QRectF(self.rect()).adjusted(110, 26, -15, -29)

    def _x(self, seconds):
        area = self.area()
        return area.left() + (seconds - self.view.start) * area.width() / self.view.duration

    def _time(self, x):
        area = self.area()
        ratio = (x - area.left()) / area.width()
        return self.view.start + max(0, min(1, ratio)) * self.view.duration

    def _row(self, i):
        area = self.area()
        height = area.height() / len(self.traces)
        return QRectF(area.left(), area.top() + i * height, area.width(), height)

    def _cursor_at(self, pos):
        if not self.traces or not self.area().contains(pos):
            return None
        row = int((pos.y() - self.area().top()) * len(self.traces) / self.area().height())
        return self._point(min(row, len(self.traces) - 1), pos.x())

    def _point(self, row, x):
        t = self.traces[row]
        if not len(t.values):
            return None
        sample = math.floor(self._time(x) * t.channel.rate + 0.5)
        return row, max(t.start, min(sample, t.start + len(t.values) - 1))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._anchor = self._cursor_at(event.position())
            self._select(event.position().x())
        elif event.button() == Qt.MouseButton.RightButton:
            self.selection = None
            self.readout.emit("")
            self.update()

    def mouseMoveEvent(self, event):
        self._cursor = self._cursor_at(event.position())
        if self._anchor:
            self._select(event.position().x())
        elif self._cursor:
            row, i = self._cursor
            t = self.traces[row]
            value = t.values[i - t.start]
            text = f"{value:.6g} {t.channel.unit}" if np.isfinite(value) else "gap"
            self.readout.emit(f"{t.channel.label}    {i / t.channel.rate:.6f} s    #{i}    {text}")
        self.update()

    def leaveEvent(self, event):
        self._cursor = None
        self.update()

    def mouseReleaseEvent(self, event):
        if self._anchor:
            self._select(event.position().x())
            self._anchor = None

    def _select(self, x):
        if not self._anchor:
            return
        row, first = self._anchor
        _, last = self._point(row, x)
        t = self.traces[row]
        lo, hi = min(first, last), max(first, last) + 1
        self.selection = Selection(t.channel.id, lo, hi)
        self.readout.emit(
            f"{t.channel.label}    [{lo}, {hi})    {(hi - lo) / t.channel.rate:.6g} s"
        )
        self.update()

    def wheelEvent(self, event):
        if self.traces and event.angleDelta().y():
            scale = 0.5 if event.angleDelta().y() > 0 else 2.0
            self.navigate.emit(scale, self._time(event.position().x()))
            event.accept()

    def resizeEvent(self, event):
        self.refresh()

    def paintEvent(self, event):
        painter = QPainter(self)
        if not self.traces:
            painter.setPen(self.palette().text().color())
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, "Open a study to view signals"
            )
            return
        if self._cache is None or self._palette_key != self.palette().cacheKey():
            self._palette_key = self.palette().cacheKey()
            ratio = self.devicePixelRatioF()
            self._cache = QPixmap(self.size() * ratio)
            self._cache.setDevicePixelRatio(ratio)
            self._cache.fill(self.palette().base().color())
            layer = QPainter(self._cache)
            self._draw_traces(layer)
            self._draw_marks(layer)
            layer.end()
        painter.drawPixmap(0, 0, self._cache)
        if self.selection:
            s = self.selection
            for i, t in enumerate(self.traces):
                if t.channel.id == s.channel_id:
                    row = self._row(i)
                    left = self._x(s.start / t.channel.rate)
                    right = self._x(s.end / t.channel.rate)
                    painter.fillRect(
                        QRectF(left, row.top(), max(2, right - left), row.height()).intersected(
                            row
                        ),
                        QColor(30, 147, 238, 65),
                    )
        if self._cursor:
            i, sample = self._cursor
            x = self._x(sample / self.traces[i].channel.rate)
            painter.setPen(QPen(QColor("#e79620"), 1))
            painter.drawLine(QPointF(x, self.area().top()), QPointF(x, self.area().bottom()))

    def _draw_traces(self, p):
        area = self.area()
        base = self.palette().text().color()
        subtle = QColor(base)
        subtle.setAlpha(32)
        # Round steps keep labels readable as the time scale changes.
        spacing = self.view.duration / max(2, int(area.width() / 95))
        decade = 10 ** math.floor(math.log10(spacing))
        step = next(v * decade for v in (1, 2, 5, 10) if v * decade >= spacing)
        for tick in range(
            math.ceil(self.view.start / step),
            math.ceil((self.view.start + self.view.duration) / step),
        ):
            time = tick * step
            x = self._x(time)
            p.setPen(QPen(subtle, 1))
            p.drawLine(QPointF(x, area.top()), QPointF(x, area.bottom()))
            p.setPen(base)
            p.drawText(
                QRectF(x - 44, area.bottom() + 3, 88, 22),
                Qt.AlignmentFlag.AlignCenter,
                f"{time:.{max(0, -math.floor(math.log10(step)))}f} s",
            )
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ink = QColor("#68c9ef" if self.palette().base().color().lightness() < 128 else "#00699c")
        for i, t in enumerate(self.traces):
            row = self._row(i)
            y = row.center().y()
            p.setPen(QPen(subtle, 1))
            p.drawLine(QPointF(row.left(), y), QPointF(row.right(), y))
            p.setPen(base)
            label = p.fontMetrics().elidedText(t.channel.label, Qt.TextElideMode.ElideRight, 97)
            p.drawText(
                QRectF(6, y - 17, 99, 33 if row.height() < 34 else 18),
                Qt.AlignmentFlag.AlignVCenter,
                label,
            )
            finite = t.values[np.isfinite(t.values)]
            if len(finite) == 0:
                p.drawText(QPointF(row.left() + 9, y - 4), "No samples")
                continue
            mid = float(np.median(finite))
            peak = float(np.max(np.abs(finite - mid))) or 1.0
            scale = peak / self.gain
            if row.height() >= 34:
                font = p.font()
                small = p.font()
                small.setPixelSize(11)
                p.setFont(small)
                p.drawText(
                    QRectF(6, y, 100, 17),
                    Qt.AlignmentFlag.AlignVCenter,
                    f"±{scale:.3g} {t.channel.unit}",
                )
                p.setFont(font)
            p.save()
            p.setClipRect(row)
            p.setPen(QPen(ink, 1.2))
            for lo, hi in t.runs():
                values = t.values[lo:hi]
                pixels = max(
                    1, math.ceil(len(values) * row.width() / (t.channel.rate * self.view.duration))
                )
                idx = envelope_indices(values, pixels)
                xs = (idx + lo + t.start) / t.channel.rate - self.view.start
                xs = row.left() + xs * row.width() / self.view.duration
                ys = y - (values[idx] - mid) * row.height() * 0.42 / scale
                path = QPainterPath()
                path.moveTo(float(xs[0]), float(ys[0]))
                for x, v in zip(xs[1:], ys[1:]):
                    path.lineTo(float(x), float(v))
                if len(xs) == 1:
                    p.drawEllipse(QPointF(float(xs[0]), float(ys[0])), 1.5, 1.5)
                else:
                    p.drawPath(path)
            p.restore()

    def _draw_marks(self, p):
        label_right = 0
        area = self.area()
        rows = {t.channel.id: self._row(i) for i, t in enumerate(self.traces)}
        colors = {"info": "#4eabc0", "warning": "#dd9220", "bad": "#da563b", "unusable": "#af3f89"}
        for index, mark in enumerate(self.marks + self.research):
            if mark.channel_id is not None and mark.channel_id not in rows:
                continue
            if mark.end < self.view.start or mark.start >= self.view.start + self.view.duration:
                continue
            row = rows.get(mark.channel_id, area)
            x = max(row.left(), self._x(mark.start))
            right = min(row.right(), self._x(mark.end))
            active = index == self.highlight
            if mark.kind in ("Event", "Research"):
                color = QColor("#7750d7" if mark.kind == "Research" else "#16a286")
                if x > label_right:
                    p.setPen(color)
                    text = p.fontMetrics().elidedText(
                        str(mark.data.get("code") or mark.data.get("label", "")), Qt.TextElideMode.ElideRight, 100
                    )
                    p.drawText(QPointF(x, 18), text)
                    label_right = x + p.fontMetrics().horizontalAdvance(text) + 10
            else:
                color = QColor(colors.get(mark.data.get("severity"), "#dd9220"))
            tint = QColor(color)
            tint.setAlpha(94 if active else 52)
            p.fillRect(QRectF(x, row.top(), max(2, right - x), row.height()).intersected(row), tint)
            p.setPen(QPen(color, 3 if active else 1))
            p.drawLine(QPointF(x, row.top()), QPointF(x, row.bottom()))
