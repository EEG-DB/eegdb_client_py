import numpy as np
import pytest

from eegdb_client.analysis import EEGDBTrials, iter_signal_chunks


class ChunkClient:
    def __init__(self):
        self.calls = []

    def get_study(self, study_id):
        return {"end_index": 5}

    def query_channels(
        self, study_id, channel_ids, *, idx_start, idx_end, physical, references
    ):
        self.calls.append((idx_start, idx_end))
        return {
            "channels": [
                {
                    "channel_id": channel_id,
                    "unit": "uV",
                    "samples": list(range(idx_start + channel_id, idx_end + channel_id)),
                }
                for channel_id in channel_ids
            ]
        }

    def query_trials(self, study_id, **filters):
        return {
            "study_id": study_id,
            "trials": [{"trial_id": "t1", "condition": "target", "correct": True}],
        }


def test_iter_signal_chunks_reads_aligned_bounded_ranges():
    client = ChunkClient()

    chunks = list(iter_signal_chunks(client, "s1", [0, 1], chunk_samples=2))

    assert client.calls == [(0, 2), (2, 4), (4, 5)]
    assert [(chunk.start_index, chunk.end_index) for chunk in chunks] == [
        (0, 2),
        (2, 4),
        (4, 5),
    ]
    np.testing.assert_array_equal(chunks[0].data, [[0, 1], [1, 2]])
    frame = chunks[0].to_pandas()
    assert frame.index.tolist() == [0, 1]
    assert frame.columns.tolist() == ["ch_0", "ch_1"]


def test_trials_container_converts_to_dataframe():
    trials = EEGDBTrials.from_server(ChunkClient(), "s1", condition="target")

    assert len(trials) == 1
    assert trials.to_pandas().loc[0, "trial_id"] == "t1"


def test_chunk_reference_generator_is_reused():
    seen = []

    class ReferencedClient(ChunkClient):
        def query_channels(self, *args, references, **kwargs):
            seen.append(list(references))
            return super().query_channels(*args, references=references, **kwargs)

    list(iter_signal_chunks(ReferencedClient(), "s", [0, 1], references=iter([2, 3]), chunk_samples=2))
    assert seen == [[2, 3]] * 3


def test_sparse_chunks_skip_empty_windows_and_intersect_by_absolute_index():
    class SparseClient(ChunkClient):
        def query_channels(self, *args, idx_start, **kwargs):
            if idx_start == 0:
                return {"channels": []}
            return {"channels": [
                {"channel_id": 1, "samples": [20, 21, 24, 25],
                 "spans": [{"start": 6, "end": 8}, {"start": 10, "end": 12}]},
                {"channel_id": 0, "samples": [10, 11, 12, 13, 14, 15],
                 "spans": [{"start": 6, "end": 12}]},
            ]}

    first, second = iter_signal_chunks(SparseClient(), "s", [0, 1], end=12, chunk_samples=6)
    assert first.to_pandas().index.tolist() == [6, 7]
    assert second.to_pandas().index.tolist() == [10, 11]
    np.testing.assert_array_equal(second.data, [[14, 15], [24, 25]])


@pytest.mark.parametrize("spans", [
    [{"start": 0, "end": 3}],
    [{"start": 1, "end": 2}, {"start": 1, "end": 2}],
    [{"start": 3, "end": 5}],
    None,
])
def test_chunk_rejects_ambiguous_or_inconsistent_spans(spans):
    class BadClient(ChunkClient):
        def query_channels(self, *args, **kwargs):
            return {"channels": [{"channel_id": 0, "samples": [1, 2], "spans": spans}]}

    with pytest.raises(ValueError, match="spans"):
        list(iter_signal_chunks(BadClient(), "s", [0], end=4))
