import io
import json

import numpy as np
import pytest

from eegdb_client.query_client import EEGDBQueryClient
from eegdb_client.windows import read_windows


def test_batched_window_clock_types_and_gaps(monkeypatch):
    client = EEGDBQueryClient("http://localhost:8080", database="demo")
    requests = [
        dict(study_id="A", channels=[2, 0], idx_start=11, idx_end=15),
        dict(study_id="B", channels=[4], start_us=1, end_us=200_001, references=[5]),
    ]

    def serve(req):
        assert req.full_url == "http://localhost:8080/api/v1/databases/demo/windows"
        assert req.get_method() == "POST"
        assert json.loads(req.data) == {"snapshot_id": "v1", "windows": requests}
        a = dict(
            study_id="A",
            idx_start=11,
            idx_end=15,
            sample_rate=512,
            labels=["TRIG", "C3"],
            sample_count=3,
            channels=[
                dict(
                    channel_id=2,
                    data_type="int64",
                    samples=[2**54 + 7, 0, 4],
                    sample_count=3,
                    spans=[dict(start=11, end=13), dict(start=14, end=15)],
                ),
                dict(channel_id=0, unit="uV", data_type="int16", samples=[], sample_count=0),
            ],
        )
        b = dict(
            study_id="B",
            idx_start=1,
            idx_end=3,
            sample_rate=12.5,
            labels=["C4"],
            sample_count=2,
            channels=[
                dict(
                    channel_id=4,
                    unit="uV",
                    data_type="rereferenced",
                    samples=[1.5, 2],
                    sample_count=2,
                    spans=[dict(start=1, end=3)],
                    references=[5],
                )
            ],
        )
        return io.BytesIO(json.dumps({"snapshot_id": "v1", "windows": [a, b]}).encode())

    monkeypatch.setattr(client, "_open", serve)
    a, b = read_windows(client, requests, snapshot_id="v1")
    assert a.channels[0].samples.dtype == np.int64
    assert a.channels[0].samples.tolist() == [2**54 + 7, 0, 4]
    with pytest.raises(ValueError, match="incomplete"):
        a.as_arrays()
    data, mask = a.as_arrays(gaps="mask", dtype=np.int64)
    assert data.tolist() == [[2**54 + 7, 0, 0, 4], [0] * 4]
    assert mask.tolist() == [[True, True, False, True], [False] * 4]
    assert b.references == (5,) and b.channels[0].unit == "uV"
    assert b.channels[0].label == "C4"
    assert b.as_arrays()[0].tolist() == [[1.5, 2]]


@pytest.mark.parametrize("error", ["order", "clock", "spans", "snapshot", "count"])
def test_batch_rejects_inconsistent_response(monkeypatch, error):
    client = EEGDBQueryClient()
    request = dict(study_id="s", channels=[0], idx_start=0, idx_end=2)
    channel = dict(
        channel_id=0,
        data_type="int16",
        sample_count=2,
        samples=[1, 2],
        spans=[dict(start=0, end=2)],
    )
    window = {
        **request,
        "channels": [channel],
        "labels": ["Cz"],
        "sample_rate": 250,
        "sample_count": 2,
    }
    response = {"windows": [window], "snapshot_id": "snap"}
    if error == "order":
        window["study_id"] = "other"
    if error == "clock":
        window["idx_end"] = 3
    if error == "spans":
        channel["spans"] = [dict(start=0, end=1), dict(start=0, end=1)]
    if error == "snapshot":
        response["snapshot_id"] = "other"
    if error == "count":
        response["windows"] = []
    monkeypatch.setattr(client, "_request", lambda *a, **kw: response)
    with pytest.raises(ValueError):
        read_windows(client, [request], snapshot_id="snap")


def test_batch_rejects_invalid_size_before_network():
    for windows in ([], [{}] * 257):
        with pytest.raises(ValueError):
            read_windows(EEGDBQueryClient(), windows)
