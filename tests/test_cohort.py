from types import SimpleNamespace

import pytest

from eegdb_client.cohort import CohortFilter, CohortLibrary, find_studies, common_seconds


class Catalog:
    host = "example.invalid"
    port = 123
    database = "main"
    username = "tester"
    http_url = ""

    def __init__(self):
        self.items = ["a", "b", "c"]
        self.calls = []

    def list_studies(self):
        return [
            dict(
                study_id=sid,
                name="rest " + sid,
                attributes={"lab": "One" if sid != "b" else "Two", "custom": {"phase": "A"}},
                channels=[{"sample_rate": 100}, {"sample_rate": 200}],
            )
            for sid in self.items
        ]

    def get_study_for_download(self, sid):
        self.calls.append(("coverage", sid))
        return dict(
            channels=[
                dict(sample_rate=100, spans=[(0, 100), (200, 300)]),
                dict(sample_rate=200, spans=[(100, 500)]),
            ]
        )

    def read_events(self, sid, params):
        self.calls.append(("events", sid))
        return [SimpleNamespace(code="A" if sid == "a" else "ABC", type="stimulus")]

    def quality_score(self, sid):
        self.calls.append(("score", sid))
        return {"score": 86.0}


def test_multifilter_lazy_reads_and_common_clock():
    client = Catalog()
    assert len(find_studies(client, CohortFilter(sample_rate=200))) == 3
    assert not client.calls
    f = CohortFilter(
        attributes={"lab": "one", "custom.phase": "a"},
        min_channels=2,
        min_seconds=1,
        max_seconds=1,
        event_code="A",
        event_type="stimulus",
        min_score=80,
    )
    rows = find_studies(client, f, query=client)
    assert [s["study_id"] for s in rows] == ["a"]
    assert rows[0]["common_seconds"] == 1.0
    assert ("score", "c") not in client.calls
    assert ("coverage", "b") not in client.calls
    assert common_seconds([dict(sample_rate=1, spans=[])]) == 0
    with pytest.raises(ValueError):
        CohortFilter(min_score=101)


def test_membership_and_filters_isolated_by_database(tmp_path):
    client = Catalog()
    lib = CohortLibrary(client, root=tmp_path)
    lib.save_search("live", CohortFilter(text="rest"))
    lib.freeze("fixed", ["c", "a"])
    client.items = ["a", "d"]
    assert [s["study_id"] for s in lib.load("live")[0]] == ["a", "d"]
    rows, missing = lib.load("fixed")
    assert missing == ["c"] and [s["study_id"] for s in rows] == ["a"]
    assert client.username not in lib.path.read_text()
    other = Catalog()
    other.database = "other"
    assert not CohortLibrary(other, root=tmp_path).entries()
    lib.remove("fixed")
    assert list(lib.entries()) == ["live"]


def test_cohort_gui(monkeypatch, tmp_path):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    qt = pytest.importorskip("PyQt6.QtWidgets")
    pytest.importorskip("qfluentwidgets")
    from eegdb_client.ui.pages.cohort_page import CohortPage

    monkeypatch.setattr("eegdb_client.cohort.user_data_path", lambda *a, **kw: tmp_path)
    from PyQt6 import sip

    app = qt.QApplication.instance() or qt.QApplication([])
    host = qt.QWidget()
    host.client = Catalog()
    host.is_busy = lambda: False
    page = CohortPage(host)
    page.set_connected(True)
    page.fields["attributes"].setText("lab=One; custom.phase=A")
    page._fill(find_studies(host.client, page._filters()))
    assert [s["study_id"] for s in page._selected()] == ["a", "c"]
    page.name.setText("demo")
    page._save(True)
    assert page.library.entries()["demo"]["ids"] == ["a", "c"]
    page._check(False)
    assert not page._selected()
    page.set_connected(False)
    assert page.table.rowCount() == 0 and page.saved.count() == 0
    host.close()
    app.processEvents()
    # Dispose widgets before pytest's final GC runs Fluent's destroyed handlers.
    sip.delete(host)
