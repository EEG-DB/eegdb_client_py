import numpy as np
import pytest

from eegdb_client.analysis.spectrum import analyze_spectrum


class Query:
    def get_study(self, study_id):
        return {
            "end_index": 1024,
            "channels": [
                {"channel_id": i, "label": f"C{i}", "sample_rate": 128, "unit": "uV"}
                for i in range(2)
            ],
        }

    def query_channels(self, study_id, channels, *, idx_start, idx_end, **kwargs):
        t = np.arange(idx_start, idx_end) / 128
        return {
            "channels": [
                {
                    "channel_id": i,
                    "samples": (2 * np.sin(2 * np.pi * (10 + 6 * i) * t)).tolist(),
                    "unit": "uV",
                }
                for i in channels
            ]
        }


def test_welch_power_and_stft():
    r = analyze_spectrum(Query(), "s", [1, 0], start=128, end=896)
    assert r.density.shape == (2, 5, 129)
    np.testing.assert_allclose(r.times, [2, 3, 4, 5, 6])
    np.testing.assert_allclose(r.frequencies[r.psd.argmax(axis=1)], [16, 10])
    np.testing.assert_allclose(r.psd.sum(axis=1) * 0.5, [2, 2])
    table = r.band_power()
    np.testing.assert_allclose(table[table.band == "alpha"].power, [0, 2], atol=1e-12)
    assert len(r.to_pandas()) == 258


def test_windows_do_not_cross_gaps():
    class Sparse(Query):
        def query_channels(self, *args, **kwargs):
            data = super().query_channels(*args, **kwargs)
            row = data["channels"][1]
            row["spans"] = [{"start": 0, "end": 300}, {"start": 400, "end": 1024}]
            del row["samples"][300:400]
            return data

    r = analyze_spectrum(Sparse(), "s")
    np.testing.assert_array_equal(r.starts, [0, 400, 528, 656])
    with pytest.raises(ValueError, match="window"):
        analyze_spectrum(Sparse(), "s", window_sec=6)


def test_analysis_gui_draws_both_panels(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    Qt = pytest.importorskip("PyQt6.QtWidgets")
    pytest.importorskip("qfluentwidgets")
    from eegdb_client.ui.pages.analysis_page import AnalysisPage

    from PyQt6 import sip

    app = Qt.QApplication.instance() or Qt.QApplication([])
    parent = Qt.QWidget()
    parent.is_busy = lambda: False
    page = AnalysisPage(parent)
    page.open_study("s")
    page.set_connected(True)
    panel = page.spectrum
    panel.show_result(analyze_spectrum(Query(), "s"))
    panel.channel.setCurrentIndex(1)
    panel.canvas.draw()
    assert len(panel.figure.axes) == 3
    generation = page._generation
    parent.client = object()
    page.set_connected(True)
    assert page._generation > generation
    assert panel.result is None and not page.study.text()
    page.open_study("two", channel_id=1, start_index=20, end_index=1024)
    assert page.channels.text() == "1" and page.start.text() == "20" and page.end.text() == "1024"
    page.set_connected(False)
    assert panel.result is None and not page.study.text()
    parent.close()
    app.processEvents()
    # Dispose widgets before pytest's final GC runs Fluent's destroyed handlers.
    sip.delete(parent)
