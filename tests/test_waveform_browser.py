import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QWidget

from eegdb_client.ui.pages.waveform_page import WaveformPage
from eegdb_client.ui.waveform_data import Channel, Trace, envelope_indices, read_window, transform

_app = QApplication.instance() or QApplication([])


class Query:
    calls = []

    def get_study(self, study_id):
        return {
            "channels": [
                {
                    "channel_id": i,
                    "label": f"C{i}",
                    "sample_rate": 128 if i < 2 else 64,
                    "unit": "uV",
                }
                for i in range(12)
            ]
        }

    def query_channels(self, study_id, ids, idx_start, idx_end, physical):
        assert physical
        self.calls.append((ids, idx_start, idx_end))
        rows = []
        for i in ids:
            a, b = idx_start, idx_end
            spans = [{"start": a, "end": b}]
            if i == 1 and a == 0 and b > 16:
                spans = [{"start": 0, "end": 4}, {"start": 12, "end": b}]
            values = [j + i for span in spans for j in range(span["start"], span["end"])]
            rows.append({"channel_id": i, "spans": spans, "samples": values})
        return {"channels": rows[::-1]}


def test_windows_use_real_sample_clocks_and_only_visible_channels():
    client = Query()
    client.calls = []
    view = read_window(client, "s", count=3, channel_id=0, start_index=128, end_index=384)
    assert view.start == 1 and view.duration == 2
    assert client.calls == [([0, 1], 128, 384), ([2], 64, 192)]
    assert [t.start for t in view.raw] == [128, 128, 64]
    with pytest.raises(ValueError, match="matching"):
        transform(view.raw, "average")
    with pytest.raises(ValueError, match="exceeds"):
        read_window(client, "s", duration=86400)
    assert len(client.calls) == 2


def test_reference_preserves_gaps_in_both_rows_and_raw_data():
    view = read_window(Query(), "s", count=2, duration=1)
    left, right = transform(view.raw, reference=0)
    assert np.all(left.values == 0)
    np.testing.assert_array_equal(right.values[12:], 1)
    assert np.isnan(right.values[4:12]).all()
    a, b = transform(view.raw, reference="average")
    assert np.isnan(a.values[4:12]).all()
    assert b.values[12] == 0.5
    assert view.raw[0].values[12] == 12


def test_filter_does_not_bridge_gaps_and_envelope_preserves_extrema():
    x = np.sin(np.arange(4096) * 0.5)
    x[2300] = np.nan
    t = Trace(Channel(0, "Cz", 256, "uV"), 0, x)
    result = transform([t], band=(1.0, 40.0), notch=50.0)[0]
    assert np.isnan(result.values[2300])
    x[:2300] += 100
    result2 = transform([t], band=(1.0, 40.0), notch=50.0)[0]
    np.testing.assert_array_equal(result.values[2301:], result2.values[2301:])
    with pytest.raises(ValueError, match="below"):
        transform([t], notch=128)
    values = np.zeros(2048)
    values[981], values[982] = 10, -10
    indices = envelope_indices(values, 50)
    assert 981 in indices and 982 in indices and np.all(np.diff(indices) >= 0)
    assert len(indices) <= 102


class Host(QWidget):
    busy = False
    query = Query()

    def query_client(self):
        return self.query

    def is_busy(self):
        return self.busy

    def set_busy(self, busy):
        self.busy = busy

    def start_worker(self, worker):
        self.worker = worker
        worker.run()


def test_waveform_interactions_and_disconnect():
    host = Host()
    host.resize(1100, 720)
    page = WaveformPage(host)
    page.resize(host.size())
    host.show()
    page.open_study("s", 0, 128, 384)
    _app.processEvents()
    assert not host.busy and page.view.start == 1
    assert page.plot.grab().width() > 380
    area = page.plot._row(0)
    a = QPoint(int(area.left()), int(area.center().y()))
    b = QPoint(int(area.center().x()), a.y())
    QTest.mousePress(page.plot, Qt.MouseButton.LeftButton, pos=a)
    QTest.mouseRelease(page.plot, Qt.MouseButton.LeftButton, pos=b)
    assert page.plot.selection.start == 128
    assert page.plot.selection.end == 257
    page._fit()
    assert len(page.view.raw[0].values) == 129
    page._page(1)
    assert page.view.offset == 8
    page._step(1)
    assert page.view.start > 2
    page._zoom(0.5)
    assert page.view.duration < 1
    page.set_connected(False)
    assert page.view is None and not page.plot.traces and not page.study_edit.text()
    host.close()
