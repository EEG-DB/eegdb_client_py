import json
from io import BytesIO
from unittest.mock import patch

import pytest

from eegdb_client.annotations import Annotations
from eegdb_client.query_client import EEGDBQueryClient


def annotation_client():
    client = EEGDBQueryClient(database="lab 1", access_token="demo")
    requests = []

    def capture(request):
        assert request.get_header("Authorization") == "Bearer demo"
        requests.append(
            (request.method, request.full_url, json.loads(request.data) if request.data else None)
        )
        return BytesIO(b'{"versions": [{"revision": 1}], "tasks": [{"task_id": "t"}]}')

    return client, requests, patch.object(client, "_open", capture)


def test_annotation_revision_requests():
    client, requests, capture = annotation_client()
    a = Annotations(client, "study 1")
    labels = [{"label": "blink", "start_us": 0, "end_us": 5000}]
    base = "https://127.0.0.1:8080/api/v1/databases/lab%201/studies/study%201/annotation-sets"
    with capture:
        a.create("a", iter(labels))
        a.revise("x", 1, labels)
        a.publish("x", 2)
        a.get("x", 1)
        assert a.history("x") == [{"revision": 1}]
        with pytest.raises(ValueError):
            a.get("..")
    assert requests == [
        ("POST", base, {"name": "a", "labels": labels}),
        ("POST", base + "/x/revisions", {"base_revision": 1, "labels": labels}),
        ("POST", base + "/x/publish", {"revision": 2}),
        ("GET", base + "/x?revision=1", None),
        ("GET", base + "?set_id=x", None),
    ]


def test_annotation_task_requests():
    client, requests, capture = annotation_client()
    a = Annotations(client, "s")
    labels = [{"label": "blink", "start_us": 0, "end_us": 5000}]
    base = "https://127.0.0.1:8080/api/v1/databases/lab%201/studies/s/annotation-tasks"
    with capture:
        with pytest.raises(TypeError):
            a.create_task("mark", "one")
        a.create_task("mark", ("one", "two"))
        assert a.list_tasks() == [{"task_id": "t"}]
        a.get_task("t")
        a.submit("t", [])
        a.review("t", iter(labels), note="agreed")
        a.publish_consensus("t")
    assert requests == [
        ("POST", base, {"name": "mark", "annotators": ["one", "two"]}),
        ("GET", base, None),
        ("GET", base + "/t", None),
        ("POST", base + "/t/submit", {"labels": []}),
        ("POST", base + "/t/review", {"labels": labels, "note": "agreed"}),
        ("POST", base + "/t/publish", None),
    ]
