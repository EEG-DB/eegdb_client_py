import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

from eegdb_client.ui.pages.waveform_page import WaveformPage
from eegdb_client.ui.waveform_data import read_window
from eegdb_client.ui.waveform_marks import MarkDialog, read_marks, save_mark, selected_fields
from eegdb_client.ui.waveform_plot import Selection

_app = QApplication.instance() or QApplication([])
origin = 1_700_000_000_123_456


class Queries:
    def __init__(self):
        self.events = [
            dict(onset_us=origin + 123, code="hidden", channel_id=65535),
            dict(onset_us=origin + 4_000_000, code="S1", channel_id=0),
        ]
        self.quality = [
            dict(id=9, channel_id=2, start_index=240, end_index=265, severity="bad", type="spike")
        ]
        self.token = "a"

    def get_study(self, study_id):
        return dict(
            record_start_time="2023-11-14T22:13:20.123456Z",
            channels=[
                dict(channel_id=0, label="eeg", sample_rate=128),
                dict(channel_id=2, label="ecg", sample_rate=64),
            ],
        )

    def query_channels(self, study, ids, idx_start, idx_end, physical):
        return {
            "channels": [dict(channel_id=i, samples=[1.0] * (idx_end - idx_start)) for i in ids]
        }

    def query_events(self, study_id, **kwargs):
        return {"events": self.events}

    def query_quality(self, study_id, **kwargs):
        return {"annotations": self.quality}

    def transfer_token(self, study):
        return self.token

    def write_events(self, study, events):
        self.events.extend(event.to_dict() for event in events)

    def replace_events(self, study, events):
        self.events = events

    def add_quality_annotation(self, study, annotation):
        self.quality.append(dict(annotation, id=10))

    def update_quality_annotation(self, study, annotation_id, annotation):
        assert annotation_id == 10
        self.quality[-1] = annotation

    def delete_quality_annotation(self, study, annotation_id):
        assert annotation_id == 10
        self.quality.pop()


def test_relative_quality_absolute_events_and_clipped_view():
    q = Queries()
    view = read_window(q, "s", start=4, duration=1)
    marks = read_marks(q, view)
    assert [(m.kind, m.start, m.channel_id) for m in marks] == [
        ("Quality", 3.75, 2),
        ("Event", 4, 0),
    ]
    sel = Selection(2, 256, 272)
    quality = selected_fields(view, sel, "Quality")
    assert quality["start_time_us"] == 4_000_000 and quality["end_time_us"] == 4_250_000
    assert selected_fields(view, sel, "Event") == dict(
        channel_id=2, onset_us=origin + 4_000_000, duration_us=250_000
    )
    assert selected_fields(view, Selection(0, 512, 513), "Event")["duration_us"] == 0


def test_create_edit_delete_preserves_hidden_events_and_annotation_id():
    q = Queries()
    view = read_window(q, "s", start=4, duration=1)
    selection = Selection(0, 512, 516)
    event = MarkDialog(view, selection, "Event")
    event.code.setText("M")
    save_mark(q, q, "s", "Event", None, event.values())
    e = q.events[-1]
    assert e["onset_us"] == origin + 4_000_000 and e["channel_id"] == 0
    save_mark(q, q, "s", "Event", e, dict(e, code="other"))
    assert q.events[-1]["code"] == "other"
    with pytest.raises(ValueError, match="changed"):
        save_mark(q, q, "s", "Event", e, None)
    save_mark(q, q, "s", "Event", q.events[-1], None)
    assert [e["code"] for e in q.events] == ["hidden", "S1"]
    quality = MarkDialog(view, selection, "Quality")
    save_mark(q, q, "s", "Quality", None, quality.values())
    edit = MarkDialog(view, Selection(2, 260, 262), "Quality", q.quality[-1])
    edit.move.setChecked(True)
    edit.note.setText("checked")
    save_mark(q, q, "s", "Quality", q.quality[-1], edit.values())
    assert q.quality[-1]["start_index"] == 260
    assert q.quality[-1]["channel_id"] == 2
    save_mark(q, q, "s", "Quality", q.quality[-1], None)
    assert len(q.quality) == 1


def test_local_append_only_and_token_change():
    q = Queries()
    original = q.events[1]
    with pytest.raises(ValueError, match="appending"):
        save_mark(object(), q, "s", "Event", original, None)
    tokens = iter(["first", "changed"])
    q.transfer_token = lambda study: next(tokens)
    with pytest.raises(ValueError, match="changed"):
        save_mark(q, q, "s", "Event", original, None)
    assert len(q.events) == 2


def test_marks_render_on_matching_rows_and_clear_on_disconnect():
    class Host(QWidget):
        def is_busy(self):
            return False

        def query_client(self):
            return Queries()

        def set_busy(self, value):
            pass

        def start_worker(self, worker):
            worker.run()

    host = Host()
    page = WaveformPage(host)
    page.resize(1100, 720)
    page.open_study("s", 0, 512, 640)
    assert len(page.plot.marks) == 2 and page.mark_list.count() == 3
    page._highlight(2)
    assert page.plot.highlight == 1
    assert not page.plot.grab().isNull()
    page.set_connected(False)
    assert not page.plot.marks
    host.close()


def test_event_window_selection_uses_source_clock_and_export_handoff(monkeypatch):
    from PyQt6 import sip
    from types import SimpleNamespace
    from eegdb_client.ui.pages.waveform_page import MarkWindowDialog, selection_for_mark
    from eegdb_client.ui.waveform_marks import Mark

    q = Queries()
    view = read_window(q, "s", start=4, duration=1)
    quality, event = read_marks(q, view)
    assert selection_for_mark(view, quality, 2, 0, 0) == Selection(2, 240, 265)
    assert selection_for_mark(view, event, 0, 250, 500) == Selection(0, 480, 576)
    assert selection_for_mark(view, event, 0, 0, 0) == Selection(0, 512, 513)
    point = Mark("Event", 0.000123, 0.000123, None, q.events[0])
    assert selection_for_mark(view, point, 2, 200, 500) == Selection(2, 0, 33)
    interval = Mark(
        "Event", 4, 4.5, None, dict(onset_us=origin + 4_000_000, duration_us=500000, code="X")
    )
    assert selection_for_mark(view, interval, 2, 250, 250) == Selection(2, 240, 304)
    with pytest.raises(ValueError, match="marked channel"):
        selection_for_mark(view, event, 2, 0, 0)

    host = QWidget()
    captured = []
    host.transfer_page = SimpleNamespace(set_selection=lambda *args: captured.append(args))
    host.switchTo = lambda target: captured.append(target)
    page = WaveformPage(host)
    page.study_edit.setText("s")
    page._display(view)
    page._set_marks([interval])
    page.mark_list.setCurrentIndex(1)

    def choose(dialog):
        dialog.channel.setCurrentIndex(1)
        dialog.before.setValue(250)
        dialog.after.setValue(250)
        return True

    monkeypatch.setattr(MarkWindowDialog, "exec", choose)
    page._select_mark()
    assert page.plot.selection == Selection(2, 240, 304)
    page._export()
    assert captured == [("s", [2], 240, 304), host.transfer_page]
    sip.delete(host)
