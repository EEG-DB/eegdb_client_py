"""Opt-in end-to-end test. Requires a disposable, authenticated loopback TLS server.

The caller must provide a fresh test database with an archive and delete its data
directory afterwards. Snapshots and identity links intentionally outlive studies.
"""

import json
import os
from urllib.error import HTTPError
from urllib.parse import urlsplit
from uuid import uuid4

import numpy as np
import pytest

from eegdb_client.annotations import Annotations
from eegdb_client.datasets import Datasets
from eegdb_client.models import ChannelDef, DT_INT16
from eegdb_client.people import PersonRegistry
from eegdb_client.query_client import EEGDBQueryClient
from eegdb_client.transport import EEGDBTCPClient
from eegdb_client.windows import WindowDataset, read_windows


@pytest.fixture
def temporary_server():
    if os.getenv("EEGDB_TEST_DISPOSABLE_ARCHIVE") != "1":
        pytest.skip("requires an explicitly disposable, authenticated local archive")
    url = os.environ["EEGDB_TEST_HTTP_URL"]
    target = urlsplit(url)
    assert target.scheme == "https" and target.hostname == "127.0.0.1" and target.port
    tokens = json.loads(os.environ["EEGDB_TEST_TOKENS"])
    admin = EEGDBQueryClient(url, access_token=tokens["lead"], tls_verify=False)
    reader = EEGDBQueryClient(url, access_token=tokens["reader"], tls_verify=False)
    with EEGDBTCPClient(
        "127.0.0.1",
        int(os.environ["EEGDB_MEG_TEST_TCP_PORT"]),
        access_token=tokens["lead"],
        tls_verify=False,
    ) as tcp:
        yield tcp, admin, reader


def test_frozen_windows_after_live_changes(temporary_server):
    torch = pytest.importorskip("torch")
    from eegdb_client.torch import TorchWindowDataset, collate_windows

    tcp, admin, reader = temporary_server
    name = "window-tls-" + uuid4().hex
    members = []
    for i in range(2):
        sid = tcp.create_study(
            f"{name}-{i}",
            [ChannelDef("C3", i, 4).to_dict(), ChannelDef("C4", i + 1, 4).to_dict()],
            record_start_unix_us=1_700_000_000_000_000,
        )
        tcp.write_batch(sid, i, DT_INT16, 0, [0, i + 1])
        tcp.write_batch(sid, i, DT_INT16, 3, [3, 4, 5, 6, 7])
        tcp.write_batch(sid, i + 1, DT_INT16, 0, np.arange(8, dtype=np.int16))
        tcp.flush_study(sid)
        person = PersonRegistry(admin).link(sid, issuer=name, identifier=f"subject-{i}")
        assert person["state"] == "linked"
        annotations = Annotations(admin, sid)
        draft = annotations.create(
            name, [dict(label=f"point-{i}", start_us=1_000_000, end_us=1_000_000)]
        )
        annotations.publish(draft["set_id"], draft["revision"])
        members.append(dict(study_id=sid, set_id=draft["set_id"], revision=draft["revision"]))

    frozen = Datasets(admin).freeze(name, "v1", members, weights=(100, 0, 0), seed=42)
    snapshot = frozen["snapshot_id"]
    assert Datasets(reader).check(snapshot)["clear"]
    a, b = [member["study_id"] for member in members]
    tcp.write_batch(a, 0, DT_INT16, 0, [99])
    tcp.flush_study(a)
    tcp.delete_study(b)
    query = dict(study_id=a, channels=[0], start_us=0, end_us=1_000_000)
    assert read_windows(reader, [query])[0].channels[0].samples.tolist() == [99, 1, 3]
    with pytest.raises(HTTPError) as failed:
        read_windows(reader, [query], snapshot_id="unknown")
    assert failed.value.code == 404
    ds = WindowDataset.from_snapshot(
        reader, snapshot, split="train", channels=["C4", "C3"], window_samples=4, gaps="mask"
    )
    loader = torch.utils.data.DataLoader(
        TorchWindowDataset(ds), batch_size=4, collate_fn=collate_windows
    )
    (batch,) = list(loader)
    assert batch["data"].shape == (4, 2, 4)
    assert batch["data"][:, 1].tolist() == [[0, 1, 0, 3], [4, 5, 6, 7], [0, 2, 0, 3], [4, 5, 6, 7]]
    assert batch["valid"][0, 1].tolist() == [True, True, False, True]
    assert [m["study_id"] for m in batch["metadata"]] == [a, a, b, b]
    assert [[label["label"] for label in group] for group in batch["labels"]] == [
        [],
        ["point-0"],
        [],
        ["point-1"],
    ]
