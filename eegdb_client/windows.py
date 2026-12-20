"""Batched signal reads. Sample indices always refer to the original recording."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass
from fractions import Fraction
import math
import operator
from typing import Iterable, Mapping

import numpy as np

from .datasets import Datasets
from .query_client import EEGDBQueryClient
from .transport.base import numpy_dtype
from .transport.tcp_client import EEGDBTCPClient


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


def _tcp_window(window):
    channels = []
    for ch in window.channels:
        dtype = numpy_dtype(ch.data_type).newbyteorder("<")
        kind = "int24" if dtype.name == "int32" else dtype.name
        if ch.reference_channel_ids:
            kind = "rereferenced"
        elif ch.physical:
            kind = "physical"
        channels.append(dict(
            channel_id=ch.channel_id, unit=ch.unit, data_type=kind,
            references=list(ch.reference_channel_ids), sample_count=ch.sample_count,
            samples=np.frombuffer(ch.samples_le, dtype=dtype),
            spans=[dict(start=s.start_index, end=s.start_index + s.sample_count) for s in ch.spans],
        ))
    return dict(study_id=window.study_id, idx_start=window.idx_start, idx_end=window.idx_end,
                sample_rate=window.sample_rate, labels=window.labels, channels=channels,
                sample_count=window.sample_count)


def read_windows(
    client: EEGDBQueryClient | EEGDBTCPClient,
    windows: Iterable[Mapping],
    *,
    snapshot_id: str = "",
) -> list[SignalWindow]:
    """Read up to 256 windows in request order using a single database-scoped request.

    Each mapping supplies study_id, channels and either idx_start/idx_end or
    recording-relative start_us/end_us. Optional fields are physical and references.
    Both intervals are half-open. Pass a snapshot_id to pin all reads to one dataset.
    """
    requests = list(windows)
    if not 1 <= len(requests) <= MAX_WINDOWS:
        raise ValueError(f"expected 1 to {MAX_WINDOWS} windows")
    if not isinstance(snapshot_id, str):
        raise ValueError("snapshot_id must be a string")
    if isinstance(client, EEGDBTCPClient):
        reply = client.windows(requests, snapshot_id)
        response = dict(snapshot_id=reply.snapshot_id, windows=[_tcp_window(w) for w in reply.windows])
    else:
        response = client._request(
            "POST", "/api/v1/windows", body={"snapshot_id": snapshot_id, "windows": requests}
        )
    if response.get("snapshot_id", "") != snapshot_id or len(response["windows"]) != len(requests):
        raise ValueError("unexpected snapshot or window count")
    return [_window(req, row, snapshot_id) for req, row in zip(requests, response["windows"])]


class _Recording:
    """One index entry per recording. Labels stay on the exact sample clock."""

    def __init__(self, member, selected, rate):
        self.study_id = member["study_id"]
        self.subject_id = member["subject_id"]
        self.ids = tuple(ch["channel_id"] for ch in selected)
        self.end = min(ch["end_index_exclusive"] for ch in selected)
        # Compare the rational time of a sample with integer label microseconds
        # by cross-multiplication. A point covers only its own instant.
        clock = Fraction(str(rate))
        self.tick = clock.denominator * 1_000_000
        self.labels = sorted(
            (
                deepcopy(label)
                for label in member.get("labels") or []
                if label.get("channel_id") is None or label["channel_id"] in self.ids
            ),
            key=lambda label: label["start_us"],
        )
        self.starts, self.ends, self.max_ends = [], [], []
        for label in self.labels:
            start, end = label["start_us"], label["end_us"]
            if not 0 <= start <= end:
                raise ValueError("invalid snapshot label interval")
            lo = start * clock.numerator
            hi = max(lo + 1, end * clock.numerator)
            self.starts.append(lo)
            self.ends.append(hi)
            self.max_ends.append(max(hi, self.max_ends[-1] if self.max_ends else 0))

    def labels_in(self, start, end):
        lo, hi = start * self.tick, end * self.tick
        left = bisect_right(self.max_ends, lo)
        right = bisect_left(self.starts, hi)
        return [deepcopy(self.labels[i]) for i in range(left, right) if self.ends[i] > lo]


def _select_channels(member, requested):
    selected = []
    for key in requested:
        field = "label" if isinstance(key, str) else "channel_id"
        matches = [ch for ch in member["channels"] if ch[field] == key]
        if len(matches) != 1:
            raise ValueError(f"missing or ambiguous channel {key!r} in {member['study_id']}")
        selected.append(matches[0])
    if len({ch["channel_id"] for ch in selected}) != len(selected):
        raise ValueError("requested channels must be distinct")
    return selected


class WindowDataset:
    """Lazy map-style dataset over one split of a frozen manifest.

    Use from_snapshot to load the manifest, or pass a previously
    fetched manifest to the constructor. Indexing a window fetches only that
    range. get_batch supports random ordering, including duplicate indices.
    """

    @classmethod
    def from_snapshot(cls, client: EEGDBQueryClient | EEGDBTCPClient, snapshot_id: str, **kwargs):
        if not snapshot_id:
            raise ValueError("snapshot_id is required")
        manifest = Datasets(client).get(snapshot_id)
        if manifest.get("snapshot_id") != snapshot_id:
            raise ValueError("snapshot ID differs from request")
        return cls(client, manifest, **kwargs)

    def __init__(
        self,
        client: EEGDBQueryClient | EEGDBTCPClient,
        manifest: Mapping,
        *,
        split: str,
        channels: Iterable[str | int],
        window_samples: int,
        stride_samples: int | None = None,
        gaps: str = "error",
        request_size: int = 32,
    ):
        self.client = client
        self.snapshot_id = manifest["snapshot_id"]
        self.version = manifest["version"]
        if not isinstance(self.snapshot_id, str) or not self.snapshot_id:
            raise ValueError("snapshot_id is required")
        if split not in ("train", "validation", "test"):
            raise ValueError("split must be train, validation or test")
        self.split = split
        if isinstance(channels, str):
            raise ValueError("supply a sequence of channel names or IDs")
        requested = tuple(channels)
        if not requested or any(type(key) not in (str, int) for key in requested):
            raise ValueError("channel names or IDs are required")
        self.window_samples = operator.index(window_samples)
        self.stride_samples = (
            self.window_samples if stride_samples is None else operator.index(stride_samples)
        )
        self.request_size = operator.index(request_size)
        if (
            min(self.window_samples, self.stride_samples) <= 0
            or not 1 <= self.request_size <= MAX_WINDOWS
        ):
            raise ValueError("positive window, stride and request_size (1 to 256) required")
        if gaps not in ("error", "mask"):
            raise ValueError("gaps must be 'error' or 'mask'")
        self.gaps = gaps
        self._records = []
        self._offsets = [0]
        subjects = {}
        for member in manifest["members"]:
            subject, partition = member["subject_id"], member["split"]
            if not subject or subjects.setdefault(subject, partition) != partition:
                raise ValueError("missing subject or subject assigned to multiple splits")
            if partition != split:
                continue
            selected = _select_channels(member, requested)
            rate = float(selected[0]["sample_rate"])
            if (
                not math.isfinite(rate)
                or rate <= 0
                or any(float(ch["sample_rate"]) != rate for ch in selected)
            ):
                raise ValueError("selected channels require one positive sample rate")
            names = tuple(ch["label"] for ch in selected)
            units = tuple(ch.get("unit", "") for ch in selected)
            if self._records and (rate, names, units) != (
                self.sample_rate,
                self.channels,
                self.units,
            ):
                raise ValueError("recordings must share sample rate, channel labels and units")
            self.sample_rate, self.channels, self.units = rate, names, units
            record = _Recording(member, selected, rate)
            count = max(0, 1 + (record.end - self.window_samples) // self.stride_samples)
            self._records.append(record)
            self._offsets.append(self._offsets[-1] + count)
        if not self._offsets[-1]:
            raise ValueError("no full-length windows in the requested split")

    def __len__(self):
        return self._offsets[-1]

    def _locate(self, index):
        index = operator.index(index)
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        pos = bisect_right(self._offsets, index) - 1
        record = self._records[pos]
        start = (index - self._offsets[pos]) * self.stride_samples
        query = dict(
            study_id=record.study_id,
            channels=record.ids,
            physical=True,
            idx_start=start,
            idx_end=start + self.window_samples,
        )
        return record, query

    def __getitem__(self, index):
        return self.get_batch([index])[0]

    def get_batch(self, indices: Iterable[int]) -> list[dict]:
        """Read selected windows in bounded HTTP batches, preserving input order."""
        items = [self._locate(i) for i in indices]
        output = []
        for pos in range(0, len(items), self.request_size):
            part = items[pos : pos + self.request_size]
            windows = read_windows(
                self.client, [req for _, req in part], snapshot_id=self.snapshot_id
            )
            for (record, _), win in zip(part, windows):
                if (
                    win.sample_rate != self.sample_rate
                    or tuple(ch.label for ch in win.channels) != self.channels
                    or any(unit and ch.unit != unit for unit, ch in zip(self.units, win.channels))
                ):
                    raise ValueError("signal metadata differs from frozen manifest")
                if any(
                    ch.data_type not in ("float32", "float64", "physical") for ch in win.channels
                ):
                    raise ValueError(
                        "WindowDataset requires physical signals, use read_windows for integer channels"
                    )
                data, valid = win.as_arrays(gaps=self.gaps)
                if not np.isfinite(data).all():
                    raise ValueError("window contains values outside float32 range")
                output.append(
                    dict(
                        data=data,
                        valid=valid,
                        labels=record.labels_in(win.idx_start, win.idx_end),
                        metadata=dict(
                            snapshot_id=self.snapshot_id,
                            version=self.version,
                            split=self.split,
                            subject_id=record.subject_id,
                            study_id=record.study_id,
                            idx_start=win.idx_start,
                            idx_end=win.idx_end,
                            channel_ids=record.ids,
                            channels=self.channels,
                            sample_rate=self.sample_rate,
                            units=tuple(ch.unit for ch in win.channels),
                        ),
                    )
                )
        return output

    def iter_batches(self, batch_size: int):
        """Yield lists of samples, including the final short batch."""
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        for i in range(0, len(self), batch_size):
            yield self.get_batch(range(i, min(len(self), i + batch_size)))
