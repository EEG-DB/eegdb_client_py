from contextlib import ExitStack

import numpy as np
import pytest

from eegdb_client.download.fetcher import _download_channel_to_disk
from eegdb_client.download.resume import DownloadCache


@pytest.mark.parametrize("mode", ["resume", "damaged", "changed"])
def test_partial_channel_reuse(tmp_path, mode):
    calls = []

    class Reader:
        def read_batch(self, sid, cid, dtype, start, count):
            calls.append((start, count))
            return start, np.arange(start, start + count, dtype=np.int16)

    def read(token, batch, progress=None):
        cache = DownloadCache(tmp_path, dict(study_id="s", transfer_token=token, channels=[]))
        with ExitStack() as stack:
            data = _download_channel_to_disk(Reader(), "s", 0, 1, 7, batch,
                str(cache.channel(0)), spans=[(0, 2), (5, 10)], local_decode=False,
                codec=None, block_codec=0, generation=cache.generation,
                progress=progress, mappings=stack)
            assert data.tolist() == [0, 1, 5, 6, 7, 8, 9]
        cache.finish()

    def pause(fraction):
        if len(calls) == 2:
            raise InterruptedError()

    with pytest.raises(InterruptedError):
        read("first", 2, pause)
    assert calls == [(0, 2), (5, 2)]
    if mode == "damaged":
        (tmp_path / "0.samples").write_bytes(bytes(14))
    calls.clear()
    read("next" if mode == "changed" else "first", 4)
    assert calls[0][0] == (7 if mode == "resume" else 0)
    assert not tmp_path.exists()
