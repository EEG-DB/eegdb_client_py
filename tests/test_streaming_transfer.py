from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from eegdb_client.download.fetcher import _download_channel_to_disk
from eegdb_client.models import DT_INT16, ChannelDef, SourceFile
from eegdb_client.upload.pipeline import upload_source_file
from eegdb_client.upload.checkpoint import UploadCheckpoint


class UploadClient:
    def __init__(self) -> None:
        self.writes: list[tuple[int, int, np.ndarray]] = []

    def create_study(self, *args, **kwargs):
        return "study-1"

    def write_batch(self, study_id, channel_id, data_type, start, values):
        self.writes.append((channel_id, start, np.asarray(values).copy()))

    def flush_study(self, study_id):
        return None

    def read_events(self, study_id):
        return []

    def write_events(self, study_id, events):
        return None


class DownloadClient:
    def __init__(self) -> None:
        self.requests: list[tuple[int, int]] = []

    def read_batch(self, study_id, channel_id, data_type, start, count):
        self.requests.append((start, count))
        return start, np.arange(start, start + count, dtype=np.int16)


def test_upload_reads_source_in_bounded_windows_and_closes_it():
    reads: list[tuple[int, int, int]] = []
    closed: list[bool] = []

    def read(channel_id: int, start: int, stop: int) -> np.ndarray:
        reads.append((channel_id, start, stop))
        return np.arange(start, stop, dtype=np.int16)

    source = SourceFile(
        path="recording.edf",
        format="edf",
        name="recording",
        channels=[ChannelDef("Cz", 0, 2, DT_INT16)],
        channel_lengths={0: 5},
        channel_reader=read,
        close_callback=lambda: closed.append(True),
    )
    client = UploadClient()

    assert upload_source_file(client, source, batch_seconds=1, resume=False) == "study-1"
    assert reads == [(0, 0, 2), (0, 2, 4), (0, 4, 5)]
    assert [start for _, start, _ in client.writes] == [0, 2, 4]
    assert closed == [True]


def test_download_writes_batches_to_disk_backed_array(tmp_path: Path):
    client = DownloadClient()
    values = _download_channel_to_disk(
        client,
        "study-1",
        0,
        DT_INT16,
        10,
        4,
        str(tmp_path / "channel.bin"),
        local_decode=False,
        block_codec=0,
        codec=None,
    )

    assert isinstance(values.base, np.memmap)
    assert client.requests == [(0, 4), (4, 4), (8, 2)]
    np.testing.assert_array_equal(values, np.arange(10, dtype=np.int16))


def test_upload_aligns_mixed_sample_rates_by_duration():
    source = SourceFile(
        path="mixed.edf",
        format="edf",
        name="mixed",
        channels=[
            ChannelDef("slow", 0, 2, DT_INT16),
            ChannelDef("fast", 1, 4, DT_INT16),
        ],
        channel_data={
            0: np.arange(4, dtype=np.int16),
            1: np.arange(8, dtype=np.int16),
        },
    )
    client = UploadClient()

    upload_source_file(client, source, batch_seconds=1, resume=False)

    fast_writes = [(start, len(values)) for ch, start, values in client.writes if ch == 1]
    assert fast_writes == [(0, 4), (4, 4)]


def test_upload_resumes_after_last_complete_window(tmp_path: Path):
    source_path = tmp_path / "recording.edf"
    source_path.write_bytes(b"fixture")
    checkpoint_path = tmp_path / "upload.json"

    class InterruptedClient(UploadClient):
        host = "localhost"
        port = 8081
        database = "default"

        def write_batch(self, study_id, channel_id, data_type, start, values):
            if start == 2:
                raise ConnectionError("interrupted")
            super().write_batch(study_id, channel_id, data_type, start, values)

    def make_source() -> SourceFile:
        return SourceFile(
            path=str(source_path),
            format="edf",
            name="recording",
            channels=[ChannelDef("Cz", 0, 2, DT_INT16)],
            channel_data={0: np.arange(5, dtype=np.int16)},
        )

    first = InterruptedClient()
    try:
        upload_source_file(
            first,
            make_source(),
            batch_seconds=1,
            checkpoint_path=checkpoint_path,
        )
    except ConnectionError:
        pass
    else:
        raise AssertionError("expected interrupted upload")

    checkpoint = UploadCheckpoint.load(checkpoint_path)
    assert checkpoint.study_id == "study-1"
    assert checkpoint.next_indices == {"0": 2}

    class ResumedClient(UploadClient):
        host = "localhost"
        port = 8081
        database = "default"

        def get_study_for_download(self, study_id):
            assert study_id == "study-1"
            channel = ChannelDef("Cz", 0, 2, DT_INT16)
            return {"transfer_token": "v1", "channels": [
                dict(channel.to_dict(), valid_count=2, spans=[(0, 2)]),
            ]}

        def transfer_token(self, study_id):
            return "v1"

        def read_batch(self, study_id, cid, data_type, start, count):
            return start, first.writes[0][2]

    resumed = ResumedClient()
    study_id = upload_source_file(
        resumed,
        make_source(),
        batch_seconds=1,
        checkpoint_path=checkpoint_path,
    )

    assert study_id == "study-1"
    assert [start for _, start, _ in resumed.writes] == [2, 4]
    assert not checkpoint_path.exists()


def test_mixed_clocks_cover_each_source_index_once():
    for rate, seconds, batch in [(250, 1, .1), (12.25, 40, 10), (1, 1, .1)]:
        client = UploadClient()
        arrays = {0: np.arange(256 * seconds), 1: np.arange(int(rate * seconds))}
        source = SourceFile("mixed.edf", "edf", "mixed",
                            [ChannelDef("A", 0, 256), ChannelDef("B", 1, rate)],
                            channel_data=arrays)
        upload_source_file(client, source, batch_seconds=batch, resume=False)
        for cid, original in arrays.items():
            chunks = [a for channel, _, a in client.writes if channel == cid]
            np.testing.assert_array_equal(np.concatenate(chunks), original)


def test_download_uses_channel_spans_and_preserves_target_on_failure(tmp_path):
    import pytest
    from eegdb_client.download.fetcher import download_study, _probe_channel_length

    class Client(DownloadClient):
        def get_study(self, study_id):
            return {"num_samples": 2, "channels": [
                {"channel_id": 0, "valid_count": 2, "spans": [(0, 2)]},
                {"channel_id": 1, "valid_count": 5, "spans": [(0, 2), (8, 11)]},
            ]}

        def read_events(self, study_id):
            return []

    client = Client()
    target = str(tmp_path / "test.npz")
    download_study(client, "s", target, "npz", batch_size=2)
    with np.load(target) as data:
        np.testing.assert_array_equal(data["ch_1"], [0, 1, 8, 9, 10])
        np.testing.assert_array_equal(data["spans_1"], [[0, 2], [8, 11]])
    with pytest.raises(ValueError, match="sparse"):
        download_study(client, "s", target, "edf")
    with np.load(target) as data:
        assert len(data["ch_0"]) == 2
    for n in (0, 1, 3, 5, 12, 14):
        client.read_batch = lambda s, c, t, i, k: (i, [1] if i < n else [])
        assert _probe_channel_length(client, "s", 0, 1) == n

    def fail(*args):
        raise ConnectionError()

    client.read_batch = fail
    with pytest.raises(ConnectionError):
        _probe_channel_length(client, "s", 0, 1)


def test_changed_recording_does_not_replace_existing_download(tmp_path):
    import pytest
    from eegdb_client.download.fetcher import download_study

    class Client(DownloadClient):
        def get_study(self, study_id):
            return {"transfer_token": "a", "channels": [
                {"channel_id": 0, "valid_count": 2, "spans": [(0, 2)]},
            ]}

        def read_events(self, study_id):
            return []

        def transfer_token(self, study_id):
            return "b"

    target = tmp_path / "existing.npz"
    target.write_bytes(b"previous download")
    with pytest.raises(RuntimeError, match="changed"):
        download_study(Client(), "s", str(target), "npz")
    assert target.read_bytes() == b"previous download"
    assert list(tmp_path.iterdir()) == [target]


def test_resume_detects_same_length_overwrite_and_lost_ack(tmp_path):
    import pytest
    from eegdb_client.upload.pipeline import _verify_resume

    channel = ChannelDef("C", 0, 2)
    source = SourceFile("s", "edf", "s", [channel], channel_data={0: np.arange(6, dtype=np.int16)})
    checkpoint = UploadCheckpoint("s", 6, 0, "h", 1, "d", "s", "schema", next_window=1, next_indices={"0": 2})
    remote = dict(channel.to_dict(), valid_count=4, spans=[(0, 4)])
    study = {"transfer_token": "token", "channels": [remote]}
    client = DownloadClient()
    client.transfer_token = lambda sid: "token"
    client.read_batch = lambda *args: (0, np.array([7, 1, 2, 3], dtype=np.int16))
    with pytest.raises(ValueError, match="differs"):
        _verify_resume(client, source, checkpoint, study, {0: 6}, {0: 2})
    client.read_batch = DownloadClient().read_batch
    _verify_resume(client, source, checkpoint, study, {0: 6}, {0: 2})
    assert checkpoint.next_indices == {"0": 4}


@pytest.mark.parametrize("failure", ["partial", "lost_ack", "checkpoint"])
def test_window_checkpoint_recovers_all_committed_channels(tmp_path, monkeypatch, failure):
    path = tmp_path / "s.edf"
    path.write_bytes(b"fixture")
    checkpoint_path = tmp_path / "upload.json"
    channels = [ChannelDef(str(i), i, i + 2) for i in range(4)]
    data = {i: np.arange(3 * (i + 2), dtype=np.int16) for i in range(4)}
    remote = {i: np.empty(0, dtype=np.int16) for i in data}
    saved = []
    save = UploadCheckpoint.save

    def save_checkpoint(checkpoint, path):
        if checkpoint.next_window == 2 and failure == "checkpoint":
            raise OSError("interrupted")
        save(checkpoint, path)
        saved.append(checkpoint.next_window)

    monkeypatch.setattr(UploadCheckpoint, "save", save_checkpoint)

    class Client(UploadClient):
        def write_batch(self, study_id, cid, data_type, start, values):
            if failure == "partial" and cid == 2 and start == 4:
                raise ConnectionError("interrupted")
            assert start == len(remote[cid])  # no gaps or duplicate writes
            remote[cid] = np.concatenate((remote[cid], values))
            if failure == "lost_ack" and cid == 2 and start == 4:
                raise ConnectionError("interrupted")

        def get_study_for_download(self, study_id):
            return {"transfer_token": "v1", "channels": [
                dict(ch.to_dict(), valid_count=len(remote[i]), spans=[(0, len(remote[i]))])
                for i, ch in enumerate(channels)
            ]}

        def transfer_token(self, study_id):
            return "v1"

        def read_batch(self, study_id, cid, data_type, start, count):
            return start, remote[cid][start:start + count]

    def upload():
        source = SourceFile(str(path), "edf", "s", channels, channel_data=data)
        return upload_source_file(Client(), source, batch_seconds=1, checkpoint_path=checkpoint_path)

    with pytest.raises(OSError, match="interrupted"):
        upload()
    assert saved == [0, 1]
    assert UploadCheckpoint.load(checkpoint_path).next_indices == {
        str(i): i + 2 for i in range(4)
    }
    failure = None
    assert upload() == "study-1"
    assert saved == [0, 1, 2, 3]
    assert not checkpoint_path.exists()
    for cid, values in data.items():
        np.testing.assert_array_equal(remote[cid], values)
