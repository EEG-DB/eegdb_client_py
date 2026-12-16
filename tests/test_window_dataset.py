import numpy as np
import pytest

from eegdb_client.windows import WindowDataset


def recording(study_id, subject, channel, split="train"):
    return dict(
        subject_id=subject,
        study_id=study_id,
        split=split,
        channels=[
            dict(
                channel_id=channel, label="C3", sample_rate=12.5, unit="uV", end_index_exclusive=8
            ),
            dict(
                channel_id=channel + 1,
                label="C4",
                sample_rate=12.5,
                unit="uV",
                end_index_exclusive=6,
            ),
        ],
        labels=[
            dict(label="point", start_us=320_000, end_us=320_000),
            dict(label="long", start_us=0, end_us=1_000_000),
            dict(label="partial", start_us=1, end_us=160_000, channel_id=channel),
            dict(label="other", start_us=0, end_us=1_000_000, channel_id=99),
        ],
    )


class SnapshotClient:
    def __init__(self):
        self.manifest = dict(
            snapshot_id="ss",
            version=7,
            members=[
                recording("a", "p1", 0),
                recording("held", "p2", 0, "test"),
                recording("b", "p3", 7),
            ],
        )
        self.posts = []
        self.gap = False

    def _request(self, method, path, body=None):
        if method == "GET":
            assert path == "/api/v1/datasets/ss"
            return self.manifest
        assert method == "POST" and path == "/api/v1/windows" and body["snapshot_id"] == "ss"
        self.posts.append(body["windows"])
        results = []
        for query in body["windows"]:
            assert query["physical"]
            sid = query["study_id"]
            member = next(m for m in self.manifest["members"] if m["study_id"] == sid)
            start, end = query["idx_start"], query["idx_end"]
            rows, names = [], []
            for cid in query["channels"]:
                ch = next(ch for ch in member["channels"] if ch["channel_id"] == cid)
                names.append(ch["label"])
                lo = start + int(self.gap)
                rows.append(
                    dict(
                        channel_id=cid,
                        data_type="physical",
                        unit=ch["unit"],
                        sample_count=end - lo,
                        samples=list(range(lo, end)),
                        spans=[dict(start=lo, end=end)],
                    )
                )
            results.append(
                dict(
                    study_id=sid,
                    idx_start=start,
                    idx_end=end,
                    sample_rate=12.5,
                    labels=names,
                    channels=rows,
                    sample_count=sum(c["sample_count"] for c in rows),
                )
            )
        return dict(windows=results, snapshot_id="ss")


def dataset(client, **kwargs):
    return WindowDataset.from_snapshot(
        client,
        "ss",
        split="train",
        window_samples=4,
        stride_samples=2,
        channels=["C4", "C3"],
        **kwargs,
    )


def test_lazy_batch_resolves_channel_ids_and_half_open_labels():
    client = SnapshotClient()
    ds = dataset(client, request_size=2)
    assert len(ds) == 4 and client.posts == []
    a, last, middle = ds.get_batch([0, -1, 1])
    assert [len(batch) for batch in client.posts] == [2, 1]
    assert a["data"].shape == (2, 4) and a["data"].dtype == np.float32
    assert a["valid"].all()
    assert a["metadata"]["channel_ids"] == (1, 0)
    assert last["metadata"]["channel_ids"] == (8, 7)
    assert last["metadata"]["subject_id"] == "p3" and last["metadata"]["version"] == 7
    assert [x["label"] for x in a["labels"]] == ["long", "partial"]
    assert [x["label"] for x in middle["labels"]] == ["long", "point"]
    assert middle["metadata"]["idx_start"] == 2
    assert [len(batch) for batch in ds.iter_batches(3)] == [3, 1]
    assert all(q["study_id"] != "held" for batch in client.posts for q in batch)
    with pytest.raises(IndexError):
        ds[4]


def test_point_on_start_and_explicit_gap_policy():
    client = SnapshotClient()
    client.gap = True
    with pytest.raises(ValueError, match="incomplete window"):
        dataset(client)[0]
    ds = WindowDataset(
        client, client.manifest, split="test", channels=[0], window_samples=4, gaps="mask"
    )
    second = ds[1]
    assert second["metadata"]["study_id"] == "held"
    assert second["valid"].tolist() == [[False, True, True, True]]
    assert second["data"].tolist() == [[0, 5, 6, 7]]
    assert [x["label"] for x in second["labels"]] == ["long", "point"]


@pytest.mark.parametrize("error", ["split", "rate", "unit", "collision", "snapshot", "stride"])
def test_invalid_manifest_and_stride_fail_before_read(error):
    client = SnapshotClient()
    a, held, b = client.manifest["members"]
    if error == "split":
        held["subject_id"] = a["subject_id"]
    elif error == "rate":
        b["channels"][0]["sample_rate"] = 100
    elif error == "unit":
        b["channels"][1]["unit"] = "V"
    elif error == "collision":
        b["channels"][1]["label"] = "C3"
    elif error == "snapshot":
        client.manifest["snapshot_id"] = ""
    with pytest.raises(ValueError):
        WindowDataset.from_snapshot(
            client,
            "ss",
            split="train",
            channels=["C3", "C4"],
            window_samples=4,
            stride_samples=0 if error == "stride" else 1,
        )
    assert client.posts == []


def test_long_recording_creates_only_one_index_entry_per_recording():
    client = SnapshotClient()
    for ch in client.manifest["members"][0]["channels"]:
        ch["end_index_exclusive"] = 10**10
    ds = dataset(client)
    assert len(ds) == 5_000_000_001
    assert len(ds._records) == 2
    assert ds[-3]["metadata"]["idx_end"] == 10**10
    assert len(client.posts) == 1


def test_torch_adapter_is_optional(monkeypatch):
    import sys
    from eegdb_client.torch import TorchWindowDataset

    monkeypatch.setitem(sys.modules, "torch", None)
    client = SnapshotClient()
    windows = dataset(client)
    with pytest.raises(ImportError, match=r"eegdb-client\[torch\]"):
        TorchWindowDataset(windows)
    assert windows[0]["data"].dtype == np.float32


def test_torch_dataloader_reads_batched_windows_and_keeps_ragged_labels():
    torch = pytest.importorskip("torch")
    from eegdb_client.torch import TorchWindowDataset, collate_windows

    client = SnapshotClient()
    client.gap = True
    client.manifest["members"][2]["labels"] = []
    windows = TorchWindowDataset(dataset(client, gaps="mask"))
    loader = torch.utils.data.DataLoader(
        windows, batch_size=3, sampler=[2, 0, 2, 1], collate_fn=collate_windows
    )
    batch, tail = list(loader)
    assert tuple(batch["data"].shape) == (3, 2, 4)
    assert batch["data"].dtype == torch.float32
    assert batch["valid"].dtype == torch.bool
    assert batch["valid"][0, 0].tolist() == [False, True, True, True]
    assert [m["study_id"] for m in batch["metadata"]] == ["b", "a", "b"]
    assert [len(labels) for labels in batch["labels"]] == [0, 2, 0]
    assert [len(request) for request in client.posts] == [3, 1]
    assert torch.equal(tail["data"][0], windows[1]["data"])
