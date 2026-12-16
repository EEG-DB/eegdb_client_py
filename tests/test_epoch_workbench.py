import pytest
import numpy as np

from eegdb_client.analysis.workbench import analyze_epochs

ORIGIN = 1700000000000000


class Query:
    def get_study(self, study_id):
        return dict(
            end_index=30,
            record_start_time="2023-11-14T22:13:20Z",
            channels=[dict(channel_id=2, label="Fz", sample_rate=1000, unit="uV")],
        )

    def query_channels(self, *args, idx_start, idx_end, **kwargs):
        return {
            "channels": [
                dict(channel_id=2, unit="uV", samples=(np.arange(idx_start, idx_end) ** 2).tolist())
            ]
        }

    def query_events(self, study_id):
        def stim(idx):
            return dict(type="stimulus", onset_us=ORIGIN + idx * 1000, trial_id=str(idx), code="A")

        return {
            "events": [
                stim(0),
                stim(4),
                stim(10),
                stim(20),
                dict(
                    type="response",
                    onset_us=ORIGIN + 7500,
                    trial_id="4",
                    code="yes",
                    attributes={"correct": "true"},
                ),
                dict(type="artifact", onset_us=ORIGIN + 20000, duration_us=500, code="blink"),
            ]
        }


def test_absolute_epoch_baseline_and_trial_review():
    r = analyze_epochs(Query(), "s", [2], pre_ms=1, post_ms=2, baseline_ms=(-1, 0))
    assert r.trials.status.tolist() == ["boundary", "accepted", "accepted", "artifact"]
    assert r.trials.iloc[1].reaction_ms == 3.5
    assert r.epochs.events[0]["sample_index"] == 4
    np.testing.assert_allclose(r.epochs.data[:, 0], [[0, 7, 16], [0, 19, 40]])
    np.testing.assert_allclose(r.averages["A"].mean, [[0, 13, 28]])
    np.testing.assert_allclose(r.averages["A"].sem, [[0, 6, 12]])
    assert len(r.erp_table()) == 3
    r = analyze_epochs(Query(), "s", pre_ms=1, post_ms=2, reject_artifact=False)
    assert r.averages["A"].count == 3
    assert r.epochs.metadata[-1]["has_artifact"]


def test_gap_and_filter():
    class Sparse(Query):
        def query_channels(self, *args, **kwargs):
            result = super().query_channels(*args, **kwargs)
            ch = result["channels"][0]
            ch.update(spans=[dict(start=0, end=3), dict(start=5, end=30)])
            del ch["samples"][3:5]
            return result

    r = analyze_epochs(Sparse(), "s", pre_ms=1, post_ms=2)
    assert r.trials.status.tolist() == ["boundary", "gap", "accepted", "artifact"]
    assert np.isnan(r.averages["A"].sem).all()
    assert not analyze_epochs(Query(), "s", codes=["B"]).averages
    with pytest.raises(ValueError, match="baseline"):
        analyze_epochs(Query(), "s", pre_ms=1, post_ms=2, baseline_ms=(-2, 0))


def test_trial_panel(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PyQt6.QtWidgets")
    pytest.importorskip("qfluentwidgets")
    from eegdb_client.ui.pages.analysis_page import AnalysisPage

    from PyQt6 import sip

    app = qt.QApplication.instance() or qt.QApplication([])
    parent = qt.QWidget()
    page = AnalysisPage(parent)
    panel = page.epochs
    panel.show_result(analyze_epochs(Query(), "s", pre_ms=1, post_ms=2))
    panel.canvas.draw()
    panel.trial.setCurrentIndex(2)
    assert "sample 4" in panel.detail.text()
    panel.canvas.draw()
    parent.close()
    app.processEvents()
    # Dispose widgets before pytest's final GC runs Fluent's destroyed handlers.
    sip.delete(parent)
