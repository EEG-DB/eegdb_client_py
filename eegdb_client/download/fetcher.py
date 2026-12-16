"""TCP download pipeline: query study -> ReadBatch / ReadCompressedBatch -> local file."""

from __future__ import annotations

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
import logging
import os
import tempfile
from typing import Callable, Optional

import numpy as np

from ..codec_local import LocalCodec, parse_block_codec
from ..transport.base import TransferClient, numpy_dtype
from .resume import DownloadCache, Prefix
from .writers.edf_writer import write_edf_from_study
from .writers.fif_writer import write_fif_from_study
from .writers.npz_writer import write_npz_from_study

ProgressCallback = Callable[[str, float], None]
logger = logging.getLogger(__package__)


def download_study(
    client: TransferClient,
    study_id: str,
    output_path: str,
    fmt: str = "edf",
    batch_size: int = 8192,
    on_progress: Optional[ProgressCallback] = None,
    *,
    local_decode: bool = False,
    block_codec: str = "balanced",
    resume_dir: str | os.PathLike | None = None,
    overwrite: bool = True,
) -> str:
    """Download a study to a local file.

    When ``local_decode`` is True, each batch uses TCP ReadCompressedBatch and is
    decoded locally via eegdb-codec (requires the native EEGDB codec library).
    """
    logger.info(
        "download started study_id=%s format=%s local_decode=%s",
        study_id,
        fmt,
        local_decode,
    )
    if not 1 <= batch_size <= 65536:
        raise ValueError("batch_size must be in 1..65536")
    study = getattr(client, "get_study_for_download", client.get_study)(study_id)
    channels = study.get("channels", [])
    if not channels:
        raise ValueError("study has no channels")

    is_meg = any(ch.get("type") in {"mag", "grad", "ref_meg"} for ch in channels)
    if is_meg and fmt.lower() in {"edf", "bdf"}:
        raise ValueError("MEG export requires FIF or NPZ to preserve magnetic units")
    codec = None
    codec_id = parse_block_codec(block_codec)
    if local_decode:
        codec = LocalCodec()

    ext = fmt.lower()
    if ext not in {"edf", "bdf", "npz", "fif"}:
        raise ValueError("unsupported download format")
    root, _ = os.path.splitext(output_path)
    if ext == "edf" and any(ch.get("data_type") == 2 for ch in channels):
        ext, output_path = "bdf", root + ".bdf"
    if ext == "fif":
        suffix = "_meg.fif" if is_meg else "_eeg.fif"
        if not output_path.endswith(suffix):
            output_path = root + suffix

    if not overwrite and os.path.lexists(output_path):
        raise FileExistsError(f"Choose a new filename. Output exists: {output_path}")
    cache = DownloadCache(resume_dir, study) if resume_dir is not None else None
    parent = os.path.dirname(os.path.abspath(output_path))
    with tempfile.TemporaryDirectory(dir=parent, prefix=".eegdb-download-") as temp_dir, ExitStack() as mappings:
        channel_data = {}
        for i, ch in enumerate(channels):
            ch_id = int(ch["channel_id"])
            data_type = int(ch.get("data_type", 1))
            if "spans" not in ch:
                count = _probe_channel_length(client, study_id, ch_id, data_type)
                ch.update(spans=[(0, count)] if count else [], valid_count=count)
            spans = ch["spans"]
            total = int(ch["valid_count"])
            cursor = packed = 0
            for start, stop in spans:
                if not cursor <= start < stop:
                    raise ValueError("invalid channel coverage")
                packed += stop - start
                cursor = stop
            if (packed != total or cursor != ch.get("end_index_exclusive", cursor)
                    or (spans and spans[0][0] != ch.get("start_index", spans[0][0]))):
                raise ValueError("inconsistent channel coverage")
            if ext != "npz" and (len(spans) != 1 or spans[0][0] != 0):
                raise ValueError("empty or sparse channels require NPZ export")
            channel_data[ch_id] = _download_channel_to_disk(
                client, study_id, ch_id, data_type, total, batch_size,
                str(cache.channel(ch_id)) if cache else os.path.join(temp_dir, f"channel-{ch_id}.bin"),
                generation=cache.generation if cache else None,
                progress=(lambda fraction: on_progress(f"Reading channel {ch_id}",
                          0.9 * (i + fraction) / len(channels))) if on_progress else None,
                local_decode=local_decode, block_codec=codec_id, codec=codec,
                spans=spans, mappings=mappings,
            )
            if on_progress:
                on_progress(f"Downloaded {ch.get('label', ch_id)}", 0.9 * (i + 1) / len(channels))

        origin = study.get("record_start_unix_us")
        stamp = study.get("record_start_time")
        if origin is None and stamp and not str(stamp).startswith("0001-"):
            origin = round(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() * 1_000_000)
        if origin is not None:
            study["record_start_time"] = datetime.fromtimestamp(origin / 1e6, timezone.utc).isoformat()
            study["record_start_unix_us"] = origin
        events = [replace(e, onset=e.onset - (origin or 0)) for e in client.read_events(study_id)]
        if "transfer_token" in study and client.transfer_token(study_id) != study["transfer_token"]:
            raise RuntimeError("study changed during download, retry after writes stop")
        staged = os.path.join(temp_dir, "result_" + ext + "." + ext)
        if ext == "npz":
            write_npz_from_study(staged, study, channel_data, events)
        elif ext == "fif":
            staged = os.path.join(temp_dir, os.path.basename(output_path))
            write_fif_from_study(staged, study, channel_data, events)
            if len([f for f in os.listdir(temp_dir) if f.endswith(".fif")]) != 1:
                raise ValueError("split FIF output requires a smaller recording or NPZ")
        else:
            write_edf_from_study(staged, study, channel_data, events, file_type=ext)
        mappings.close()
        if overwrite:
            os.replace(staged, output_path)
        else:
            # A second task may have finished while we were downloading.
            # Publish exclusively even if automatic format selection changed the suffix.
            try:
                os.link(staged, output_path)
            except FileExistsError:
                raise
            except OSError:
                # exFAT and some network volumes do not support hard links.
                with open(output_path, "xb"):
                    pass
                try:
                    os.replace(staged, output_path)
                except OSError:
                    os.unlink(output_path)
                    raise

    if cache:
        cache.finish()
    if on_progress:
        on_progress("Saved " + os.path.basename(output_path), 1.0)
    logger.info("download completed study_id=%s output=%s", study_id, output_path)
    return output_path


def _download_channel_to_disk(
    client: TransferClient,
    study_id: str,
    channel_id: int,
    data_type: int,
    total_samples: int,
    batch_size: int,
    temp_path: str,
    *,
    local_decode: bool,
    block_codec: int,
    codec: Optional[LocalCodec],
    spans: Optional[list] = None,
    mappings: Optional[ExitStack] = None,
    generation: str | None = None,
    progress=None,
) -> np.ndarray:
    if total_samples == 0:
        return np.empty(0, dtype=numpy_dtype(data_type))
    checkpoint = Prefix(temp_path, generation, total_samples, numpy_dtype(data_type)) if generation else None
    values = np.memmap(
        temp_path,
        dtype=numpy_dtype(data_type),
        mode="r+" if checkpoint and checkpoint.count else "w+",
        shape=(total_samples,),
    )
    if mappings is not None:
        mappings.callback(values._mmap.close)
    offset = 0
    try:
        for lo, hi in spans if spans is not None else [(0, total_samples)]:
            for start in range(lo, hi, batch_size):
                count = min(batch_size, hi - start)
                if checkpoint and offset < checkpoint.count:
                    skip = min(count, checkpoint.count - offset)
                    offset += skip
                    start += skip
                    count -= skip
                    if not count:
                        continue
                if local_decode:
                    if codec is None:
                        raise ValueError("local_decode requires a LocalCodec instance")
                    position, got, algorithm, compressed = client.read_compressed_batch(
                        study_id, channel_id, data_type, start, count, block_codec
                    )
                    batch = (
                        codec.decode(data_type, algorithm, got, compressed)
                        if got
                        else np.empty(0)
                    )
                else:
                    position, batch = client.read_batch(study_id, channel_id, data_type, start, count)
                    got = len(batch)
                if position != start or got != count or len(batch) != got:
                    raise ValueError(f"incomplete read of channel {channel_id} at index {start}")
                values[offset:offset + got] = batch
                offset += got
                if checkpoint and (offset - checkpoint.count) * values.itemsize >= 4 * 1024 * 1024:
                    checkpoint.commit(values, offset)
                if progress:
                    progress(offset / total_samples)
    finally:
        if checkpoint:
            checkpoint.commit(values, offset)
    if offset != total_samples:
        raise ValueError("download sample count mismatch")
    values.flush()
    return values[:offset]


def _probe_channel_length(
    client: TransferClient, study_id: str, channel_id: int, data_type: int
) -> int:
    """Probe dense sources without coverage metadata. Transport errors propagate."""
    def exists(count: int) -> bool:
        start, arr = client.read_batch(study_id, channel_id, data_type, count - 1, 1)
        if start != count - 1 or len(arr) > 1:
            raise ValueError("invalid length probe response")
        return len(arr) == 1

    lo, hi = 0, 1
    while exists(hi):
        lo, hi = hi, hi * 2
        if hi >= 1 << 64:
            raise OverflowError("channel length exceeds index range")
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if exists(mid):
            lo = mid
        else:
            hi = mid
    return lo
