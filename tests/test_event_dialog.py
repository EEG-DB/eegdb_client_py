import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

from eegdb_client.ui.event_dialog import EventEditDialog


_app = QApplication.instance() or QApplication([])


def test_event_dialog_round_trip():
    app = QApplication.instance() or QApplication([])
    dialog = EventEditDialog(
        [
            {
                "event_id": "event-1",
                "type": "stimulus",
                "onset_us": 123,
                "duration_us": 4,
                "channel_id": 65535,
                "code": "S1",
                "description": "target",
                "trial_id": "trial-1",
                "source": "bids",
                "confidence": 0.9,
                "attributes": {"condition": "rare"},
            }
        ]
    )

    events = dialog.events()
    assert len(events) == 1
    assert events[0]["event_id"] == "event-1"
    assert events[0]["onset_us"] == 123
    assert events[0]["attributes"] == {"condition": "rare"}
    dialog.close()
    app.processEvents()


def test_review_captures_inputs_and_ignores_old_studies():
    from PyQt6.QtWidgets import QWidget
    from eegdb_client.ui.pages.review_page import ReviewPage

    app = QApplication.instance() or QApplication([])

    class Window(QWidget):
        def start_worker(self, worker):
            self.worker = worker

        def set_busy(self, busy):
            self.busy = busy

    class Client:
        def query_channel(self, study, channel, **kwargs):
            assert study == "A" and channel == 2
            return {"samples": [1, 3], "spans": [{"start": 0, "end": 1}, {"start": 2, "end": 3}]}

        def query_events(self, study):
            return {}

        def query_quality(self, study, **kwargs):
            return {}

    window = Window()
    page = ReviewPage(window)
    page._client = Client
    page.study_edit.setText("A")
    page.channel.setValue(2)
    page._load_review()
    page.study_edit.setText("B")
    page.channel.setValue(5)
    response = window.worker._fn(on_progress=None)
    assert response[2] == "review"
    page._on_result(response)
    assert not page.plot._x and not window.busy
    page.study_edit.setText("A")
    page.channel.setValue(2)
    page._load_review()
    page._on_result(window.worker._fn(on_progress=None))
    assert page.plot._x == [0, 2] and 1 in page.plot._breaks
    window.close()
    app.processEvents()
