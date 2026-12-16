"""Time-aligned, bounded signal windows and display-only DSP."""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from ..analysis.data import _segments

MAX_SAMPLES = 2_000_000
REQUEST_SAMPLES = 100_000


@dataclass(frozen=True)
class Channel:
    id: int
    label: str
    rate: float
    unit: str


@dataclass(frozen=True)
class Trace:
    channel: Channel
    start: int
    values: np.ndarray

    def runs(self):
        """Only finite adjacent samples form a line or one filter input."""
        mask = np.isfinite(self.values)
        edges = np.flatnonzero(np.diff(mask, prepend=False, append=False))
        return zip(edges[::2], edges[1::2])


@dataclass(frozen=True)
class Window:
    study_id: str
    study: dict
    channels: list[Channel]
    offset: int
    start: float
    duration: float
    raw: list[Trace]


def channel_defs(study):
    channels = []
    for row in study.get("channels") or []:
        channel_id = int(row["channel_id"])
        rate = float(row["sample_rate"])
        if not math.isfinite(rate) or rate <= 0:
            raise ValueError(f"Invalid sampling rate for channel {channel_id}")
        channels.append(
            Channel(channel_id, row.get("label") or f"Ch {channel_id}", rate, row.get("unit") or "")
        )
    if not channels or len({ch.id for ch in channels}) != len(channels):
        raise ValueError("Study has no channels or duplicate channel IDs")
    return channels


def _ceil_index(seconds, rate):
    # Do not advance by one sample when time came from an integer index.
    return math.ceil(math.nextafter(seconds * rate, -math.inf))


def read_window(
    client,
    study_id,
    *,
    previous=None,
    offset=0,
    count=8,
    start=0.0,
    duration=10.0,
    channel_id=None,
    start_index=None,
    end_index=None,
    chosen=None,
):
    """Group visible channels by clock. Missing indices remain NaN in the display buffer."""
    study = previous.study if previous else client.get_study(study_id)
    definitions = channel_defs(study)
    by_id = {ch.id: ch for ch in definitions}
    channels = definitions if chosen is None else [by_id[i] for i in chosen]
    if not channels:
        raise ValueError("Select at least one channel")
    if channel_id is not None:
        if channel_id not in by_id:
            raise ValueError(f"Unknown channel {channel_id}")
        offset = channels.index(by_id[channel_id])
    offset = min(max(offset, 0), len(channels) - 1)
    shown = channels[offset : offset + count]
    if start_index is not None:
        start = start_index / shown[0].rate
    if end_index is not None:
        duration = end_index / shown[0].rate - start
    if not (math.isfinite(start) and math.isfinite(duration) and start >= 0 and duration > 0):
        raise ValueError("Choose a non-negative start and positive window length")
    groups = {}
    for ch in shown:
        groups.setdefault(ch.rate, []).append(ch)
    bounds = {r: (_ceil_index(start, r), _ceil_index(start + duration, r)) for r in groups}
    n = sum((bounds[r][1] - bounds[r][0]) * len(group) for r, group in groups.items())
    if n > MAX_SAMPLES:
        raise ValueError("Window exceeds 2 million samples. Reduce seconds or channels per page.")
    traces = {}
    for rate, group in groups.items():
        lo, hi = bounds[rate]
        ids = [ch.id for ch in group]
        values = {i: np.full(hi - lo, np.nan) for i in ids}
        units = {}
        block = max(1, REQUEST_SAMPLES // len(ids))
        for left in range(lo, hi, block):
            right = min(hi, left + block)
            result = client.query_channels(
                study_id, ids, idx_start=left, idx_end=right, physical=True
            )
            rows = result.get("channels") or []
            rows_by_id = {int(row["channel_id"]): row for row in rows}
            if rows and (len(rows_by_id) != len(rows) or rows_by_id.keys() != set(ids)):
                raise ValueError("Mismatched channel IDs in waveform response")
            for i, row in rows_by_id.items():
                unit = row.get("unit") or by_id[i].unit
                if units.setdefault(i, unit) != unit:
                    raise ValueError("Channel unit changed during read")
                for a, b, samples in _segments(row, left, right):
                    values[i][a - lo : b - lo] = samples
        for ch in group:
            traces[ch.id] = Trace(replace(ch, unit=units.get(ch.id, ch.unit)), lo, values[ch.id])
    return Window(
        study_id, study, channels, offset, start, duration, [traces[ch.id] for ch in shown]
    )


def transform(raw, reference=None, band=None, notch=None):
    """Operate on visible compatible channels, preserving gaps and raw samples."""
    if reference is not None:
        if len(raw) < 2 or len({(t.channel.rate, t.channel.unit) for t in raw}) != 1:
            raise ValueError(
                "Reference needs two or more visible channels with matching clocks and units"
            )
        if reference == "average":
            ref = np.mean([t.values for t in raw], axis=0)
        else:
            ref = next(t.values for t in raw if t.channel.id == reference)
        raw = [replace(t, values=t.values - ref) for t in raw]
    if not (band or notch):
        return raw
    from scipy.signal import butter, iirnotch, sosfiltfilt, tf2sos

    result = []
    for trace in raw:
        rate = trace.channel.rate
        if (band and band[-1] >= rate / 2) or (notch and notch >= rate / 2):
            raise ValueError(f"Filter must be below {rate / 2:g} Hz for {trace.channel.label}")
        sections = []
        if band:
            sections.append(butter(3, band, btype="bandpass", fs=rate, output="sos"))
        if notch:
            sections.append(tf2sos(*iirnotch(notch, 30, fs=rate)))
        sos = np.vstack(sections)
        filtered = np.full_like(trace.values, np.nan)
        for lo, hi in trace.runs():
            if hi - lo <= 3 * (2 * len(sos) + 1):
                raise ValueError(f"{trace.channel.label} contains a run too short for this filter")
            filtered[lo:hi] = sosfiltfilt(sos, trace.values[lo:hi])
        result.append(replace(trace, values=filtered))
    return result


def envelope_indices(values, pixels):
    """Keep both extrema in temporal order in each display column."""
    if len(values) <= 2 * pixels:
        return np.arange(len(values))
    block = math.ceil(len(values) / pixels)
    size = len(values) // block * block
    rows = values[:size].reshape(-1, block)
    offsets = np.arange(0, size, block)
    low = rows.argmin(axis=1) + offsets
    high = rows.argmax(axis=1) + offsets
    indices = np.column_stack((np.minimum(low, high), np.maximum(low, high))).ravel()
    if size < len(values):
        tail = values[size:]
        indices = np.r_[
            indices,
            size + min(tail.argmin(), tail.argmax()),
            size + max(tail.argmin(), tail.argmax()),
        ]
    return np.r_[0, indices, len(values) - 1]
