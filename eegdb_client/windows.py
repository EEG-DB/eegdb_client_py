"""Batched signal reads. Sample indices always refer to the original recording."""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import math
from typing import Iterable, Mapping

import numpy as np

from .query_client import EEGDBQueryClient


_DTYPES = {
    "int16": np.int16,
    "int24": np.int32,
    "int64": np.int64,
    "float32": np.float32,
    "float64": np.float64,
    "physical": np.float64,
    "rereferenced": np.float64,
}
MAX_WINDOWS = 256


@dataclass(frozen=True)
class WindowChannel:
    """Packed samples with one half-open index range per contiguous run."""

    channel_id: int
    label: str
    unit: str
    data_type: str
    samples: np.ndarray
    spans: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class SignalWindow:
    study_id: str
    snapshot_id: str
    idx_start: int
    idx_end: int
    sample_rate: float
    references: tuple[int, ...]
    channels: tuple[WindowChannel, ...]

    def as_arrays(self, *, gaps: str = "error", dtype=np.float32) -> tuple[np.ndarray, np.ndarray]:
        """Return data and validity mask, each shaped (channels, samples).

        With gaps="mask", missing samples have zero fill and a False mask value.
        This explicit conversion to a common dtype can lose integer precision.
        """
        if gaps not in ("error", "mask"):
            raise ValueError("gaps must be 'error' or 'mask'")
        width = self.idx_end - self.idx_start
        if gaps == "error" and any(len(ch.samples) != width for ch in self.channels):
            raise ValueError("incomplete window, use gaps='mask' to retain missing positions")
        data = np.zeros((len(self.channels), width), dtype=dtype)
        valid = np.zeros(data.shape, dtype=bool)
        for row, ch in enumerate(self.channels):
            offset = 0
            for lo, hi in ch.spans:
                section = slice(lo - self.idx_start, hi - self.idx_start)
                data[row, section] = ch.samples[offset : offset + hi - lo]
                valid[row, section] = True
                offset += hi - lo
        return data, valid


def _channel(row, label, start, end, references):
    kind = row["data_type"]
    if kind not in _DTYPES or tuple(row.get("references", ())) != references:
        raise ValueError("unexpected channel data type or references")
    samples = np.asarray(row["samples"], dtype=_DTYPES[kind])
    if samples.shape != (row["sample_count"],):
        raise ValueError("unexpected sample count")
    spans = tuple((item["start"], item["end"]) for item in row.get("spans", ()))
    last, count = start, 0
    for lo, hi in spans:
        if type(lo) is not int or type(hi) is not int or not last <= lo < hi <= end:
            raise ValueError("invalid window spans")
        last, count = hi, count + hi - lo
    if count != len(samples):
        raise ValueError("window spans differ from sample count")
    return WindowChannel(row["channel_id"], label, row.get("unit", ""), kind, samples, spans)


def _window(request, result, snapshot_id):
    rate = float(result["sample_rate"])
    if not math.isfinite(rate) or rate <= 0:
        raise ValueError("invalid sample rate")
    if "idx_start" in request:
        start, end = request["idx_start"], request["idx_end"]
    else:
        clock = Fraction(str(rate)) / 1_000_000
        start, end = (math.ceil(request[field] * clock) for field in ("start_us", "end_us"))
    rows, labels = result["channels"], result["labels"]
    if (
        result["study_id"] != request["study_id"]
        or (result["idx_start"], result["idx_end"]) != (start, end)
        or not 0 <= start < end
        or len(rows) != len(labels)
        or [row["channel_id"] for row in rows] != list(request["channels"])
    ):
        raise ValueError("window response differs from requested recording, range or channels")
    refs = tuple(request.get("references", ()))
    channels = tuple(_channel(row, label, start, end, refs) for row, label in zip(rows, labels))
    if result["sample_count"] != sum(len(ch.samples) for ch in channels):
        raise ValueError("invalid window sample count")
    return SignalWindow(result["study_id"], snapshot_id, start, end, rate, refs, channels)


def read_windows(
    client: EEGDBQueryClient,
    windows: Iterable[Mapping],
    *,
    snapshot_id: str = "",
) -> list[SignalWindow]:
    """Read up to 256 windows in request order using a single database-scoped POST.

    Each mapping supplies study_id, channels and either idx_start/idx_end or
    recording-relative start_us/end_us. Optional fields are physical and references.
    Both intervals are half-open. Pass a snapshot_id to pin all reads to one dataset.
    """
    requests = list(windows)
    if not 1 <= len(requests) <= MAX_WINDOWS:
        raise ValueError(f"expected 1 to {MAX_WINDOWS} windows")
    if not isinstance(snapshot_id, str):
        raise ValueError("snapshot_id must be a string")
    response = client._request(
        "POST", "/api/v1/windows", body={"snapshot_id": snapshot_id, "windows": requests}
    )
    if response.get("snapshot_id", "") != snapshot_id or len(response["windows"]) != len(requests):
        raise ValueError("unexpected snapshot or window count")
    return [_window(req, row, snapshot_id) for req, row in zip(requests, response["windows"])]
