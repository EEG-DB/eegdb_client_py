"""Export requested raw channel ranges, without filling gaps or resampling."""

from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime, timezone
from fractions import Fraction
from math import ceil
import os
from pathlib import Path
import tempfile

import numpy as np

from ..backends import query_for
from ..download.writers.edf_writer import write_edf_from_study
from ..download.writers.fif_writer import write_fif_from_study
from ..download.writers.npz_writer import write_npz_from_study
from ..models import DT_INT24
from ..transport.base import numpy_dtype
from .migrate import _coverage, _samples, recording_origin


def _plan(study, channels, start, end, time_us):
    requested = list(channels) if channels is not None else [c["channel_id"] for c in study["channels"]]
    by_id = {c["channel_id"]: c for c in study["channels"]}
    if (not requested or len(set(requested)) != len(requested)
            or set(requested) - by_id.keys()):
        raise ValueError("select valid distinct channel IDs")
    if not isinstance(start, int) or not isinstance(end, int) or not 0 <= start < end:
        raise ValueError("select a nonempty half-open interval")
    rates = {cid: Fraction(str(by_id[cid]["sample_rate"])) for cid in requested}
    if min(rates.values()) <= 0:
        raise ValueError("invalid sample rate")
    if not time_us and len(set(rates.values())) != 1:
        raise ValueError("mixed sampling rates require a time range")
    clock = 1_000_000 if time_us else rates[requested[0]]
    left, right = Fraction(start, clock), Fraction(end, clock)
    coverage = _coverage(study)
    selected = []
    for cid in requested:
        lo, hi = ceil(left * rates[cid]), ceil(right * rates[cid])
        spans = [(max(lo, a), min(hi, b)) for a, b in coverage[cid] if a < hi and b > lo and lo < hi]
        selected.append(dict(by_id[cid], start_index=lo, end_index_exclusive=hi,
                             spans=spans, valid_count=sum(b - a for a, b in spans)))
    if not any(ch["valid_count"] for ch in selected):
        raise ValueError("no samples in selection")
    return selected, left, right


def _events(events, ids, origin, left_us, right_us, *, preserve):
    for event in events:
        if event.channel_id != 65535 and event.channel_id not in ids:
            continue
        onset = event.onset - origin
        if onset >= right_us or onset + max(event.duration, 1) <= left_us:
            continue
        if preserve:
            yield replace(event, onset=onset)
        else:
            lo = max(onset, left_us)
            hi = min(onset + event.duration, right_us)
            yield replace(event, onset=lo - left_us, duration=max(hi - lo, 0))


def _intersects(row, channels, left_us, right_us):
    candidates = [c for c in channels if row.get("channel_id") in (None, c["channel_id"])]
    if row.get("end_index", 0):
        return any(c["start_index"] < row["end_index"]
                   and row.get("start_index", 0) < c["end_index_exclusive"] for c in candidates)
    return bool(candidates and row.get("start_time_us", 0) < right_us
                and row.get("end_time_us", 0) > left_us)


def read_arrays(client, study_id, selected, base, maps, on_progress=None):
    data = {}
    for i, channel in enumerate(selected):
        cid = channel["channel_id"]
        count = channel["valid_count"]
        dtype = numpy_dtype(channel["data_type"])
        if not count:
            data[cid] = np.empty(0, dtype=dtype)
            continue
        packed = np.memmap(base / f"channel-{i}", dtype=dtype, mode="w+", shape=count)
        maps.callback(packed._mmap.close)
        data[cid] = packed
        offset = 0
        for a, b in channel["spans"]:
            for index in range(a, b, 65536):
                n = min(65536, b - index)
                packed[offset:offset + n] = _samples(client, study_id, channel, index, n)
                offset += n
        if on_progress:
            on_progress(f"Read channel {cid}", (i + 1) / len(selected) * 0.9)
    return data


def export_range(client, study_id, output, *, start, end, channels=None, time_us=False,
                 on_progress=None):
    """Export [start,end) in sample indices or recording-relative microseconds.

    NPZ retains original sample indices, recording-relative event times and
    overlapping annotations. EDF, BDF and FIF clip events and rebase the clock.
    """
    path = Path(output).expanduser()
    fmt = path.suffix.lower()
    if fmt not in (".npz", ".edf", ".bdf", ".fif"):
        raise ValueError("select an NPZ, EDF, BDF or FIF output path")
    src = client.get_study_for_download(study_id)
    selected, left, right = _plan(src, channels, start, end, time_us)
    origin = recording_origin(src)
    left_us, right_us = ceil(left * 1_000_000), ceil(right * 1_000_000)
    ids = [ch["channel_id"] for ch in selected]
    if fmt != ".npz":
        for ch in selected:
            rate = Fraction(str(ch["sample_rate"]))
            if (left * rate != ch["start_index"] or right * rate != ch["end_index_exclusive"]
                    or ch["spans"] != [(ch["start_index"], ch["end_index_exclusive"])]):
                raise ValueError("sparse or unaligned intervals require NPZ")
            if fmt in (".edf", ".bdf") and ch.get("type") in {"mag", "grad", "ref_meg"}:
                raise ValueError("MEG requires FIF or NPZ")
            if fmt == ".edf" and ch["data_type"] == DT_INT24:
                raise ValueError("INT24 requires BDF, FIF or NPZ")
    study = dict(src, channels=selected, num_channels=len(selected))
    if origin is not None:
        study["record_start_unix_us"] = origin
        adjusted = origin if fmt == ".npz" else origin + left_us
        study["record_start_time"] = datetime.fromtimestamp(adjusted / 1e6, timezone.utc).isoformat()
    events = list(_events(client.read_events(study_id), ids, origin or 0,
                          left_us, right_us, preserve=fmt == ".npz"))
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory, ExitStack() as maps:
        base = Path(directory)
        data = read_arrays(client, study_id, selected, base, maps, on_progress)
        staged = str(base / ("selection_raw" + fmt))
        if fmt == ".npz":
            marks = query_for(client).query_quality(study_id)["annotations"] or []
            metadata = dict(start=start, end=end, axis="relative_us" if time_us else "sample_index",
                            channels=selected, attributes=src.get("attributes") or {},
                            annotations=[row for row in marks if _intersects(row, selected, left_us, right_us)])
            write_npz_from_study(staged, study, data, events, selection=metadata)
        elif fmt == ".fif":
            if study.get("acquisition_metadata"):
                acq = dict(study["acquisition_metadata"])
                acq["first_sample"] = acq.get("first_sample", 0) + selected[0]["start_index"]
                study["acquisition_metadata"] = acq
            write_fif_from_study(staged, study, data, events)
            if len(list(base.glob("*.fif"))) != 1:
                raise ValueError("split FIF output requires a shorter interval or NPZ")
        else:
            write_edf_from_study(staged, study, data, events, file_type=fmt[1:])
        if client.transfer_token(study_id) != src["transfer_token"]:
            raise RuntimeError("study changed during export")
        os.replace(staged, path)
    return str(path)
