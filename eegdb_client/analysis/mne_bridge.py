"""MNE-Python interoperability for physical windows and accepted trials."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from .epochs import mne_events
from .selection import Selection
from .workbench import Workbench, recording_origin


def _info(selection, units, montage=None):
    import mne

    kinds = []
    factors = []
    for channel, unit in zip(selection.channels, units, strict=True):
        kind = (channel.get("type") or "eeg").lower()
        key = unit.strip().replace("µ", "u").replace("μ", "u")
        if kind in {"eeg", "eog", "ecg", "emg", "seeg", "ecog", "dbs", "bio"}:
            scale = {"v": 1, "mv": 1e-3, "uv": 1e-6, "nv": 1e-9}.get(key.lower())
        elif kind == "mag":
            scale = {"T": 1, "pT": 1e-12, "fT": 1e-15}.get(key)
        elif kind == "grad":
            scale = {"T/m": 1, "pT/m": 1e-12, "fT/cm": 1e-13}.get(key)
        elif kind in {"stim", "misc"}:
            scale = 1
        else:
            raise ValueError(f"Unsupported MNE channel type {kind!r}")
        if scale is None:
            raise ValueError(f"Unsupported unit {unit!r} for {kind}")
        kinds.append(kind)
        factors.append(scale)
    info = mne.create_info(selection.names, selection.rate, kinds)
    if set(kinds) & {"mag", "grad"}:
        from ..download.writers.fif_writer import _restore_acquisition

        acquisition = selection.study.get("acquisition_metadata") or {}
        if acquisition.get("version") != 1:
            raise ValueError("MEG requires acquisition metadata version 1")
        _restore_acquisition(info, selection.channels, acquisition)
    if montage:
        if isinstance(montage, str) and montage in {"standard_1020", "colin27_1020"}:
            # Older supported MNE versions only know the original name.
            names = mne.channels.get_builtin_montages()
            montage = "colin27_1020" if "colin27_1020" in names else "standard_1020"
        info.set_montage(montage, on_missing="raise")
    return _date(info, selection), np.asarray(factors)[:, None]


def _first_sample(selection):
    return int((selection.study.get("acquisition_metadata") or {}).get("first_sample") or 0)


def _date(obj, selection):
    origin = recording_origin(selection.study)
    if origin is not None:
        # MNE's measurement date refers to sample zero, even on cropped records.
        zero = origin / 1e6 - _first_sample(selection) / selection.rate
        obj.set_meas_date(datetime.fromtimestamp(zero, timezone.utc))
    return obj


def _annotations(query, study_id, sel, include_quality):
    import mne

    names = dict(zip(sel.ids, sel.names))
    start, end = sel.start / sel.rate, sel.end / sel.rate
    rows = []

    def add(lo, hi, text, channel):
        if lo >= end or hi < start or (hi == start and lo < start):
            return
        if channel is not None and channel != 65535:
            if channel not in names:
                return
            scope = [names[channel]]
        else:
            scope = []
        lo, hi = max(start, lo), min(end, hi)
        rows.append((lo - start, max(0.0, hi - lo), text, scope))

    origin = recording_origin(sel.study) or 0
    for e in query.query_events(study_id).get("events") or []:
        t = (e["onset_us"] - origin) / 1e6
        label = e.get("code") or e.get("description") or e["type"]
        if e.get("type") == "artifact":
            label = "BAD_" + label
        add(t, t + e.get("duration_us", 0) / 1e6, label, e.get("channel_id"))
    if include_quality:
        result = query.query_quality(study_id, idx_start=sel.start, idx_end=sel.end)
        for mark in result.get("annotations") or []:
            prefix = "BAD_" if mark["severity"] in ("bad", "unusable") else "quality_"
            add(
                mark["start_index"] / sel.rate,
                mark["end_index"] / sel.rate,
                prefix + mark["type"],
                mark.get("channel_id"),
            )
    if not rows:
        return mne.Annotations([], [], [])
    onset, duration, description, channels = zip(*rows)
    return mne.Annotations(onset, duration, description, ch_names=list(channels))


def to_mne_raw(
    query,
    study_id,
    channels=None,
    *,
    start=0,
    end=None,
    references=(),
    include_quality=True,
    montage=None,
):
    """Build a calibrated RawArray. Reject gaps instead of compressing its clock."""
    import mne

    sel = Selection.resolve(query, study_id, channels, start, end)
    run = next(sel.runs(query, study_id, references), None)
    if run is None or run.start_index != sel.start or run.end_index != sel.end:
        raise ValueError("Raw requires complete contiguous coverage on all selected channels")
    if not np.isfinite(run.data).all():
        raise ValueError("Raw contains nonfinite samples")
    info, scale = _info(sel, run.units, montage)
    raw = mne.io.RawArray(
        run.data * scale, info, first_samp=_first_sample(sel) + sel.start, verbose=False
    )
    raw.set_annotations(_annotations(query, study_id, sel, include_quality))
    return raw


def to_mne_epochs(result: Workbench, *, montage=None):
    """Preserve trigger samples, labels, trial metadata and baseline-corrected data."""
    import mne

    ep = result.epochs
    if not ep.events:
        raise ValueError("No accepted epochs")
    info, scale = _info(result.selection, ep.units, montage)
    offset = _first_sample(result.selection)
    triggers = [dict(e, sample_index=e["sample_index"] + offset) for e in ep.events]
    events, event_id = mne_events(triggers, ep.sample_rate)
    if len(set(events[:, 0])) != len(events):
        raise ValueError("MNE requires distinct trigger samples. Select one event code")
    obj = mne.EpochsArray(
        ep.data * scale,
        info,
        events=events,
        event_id=event_id,
        tmin=ep.tmin,
        metadata=pd.DataFrame(ep.metadata),
        baseline=None,
        verbose=False,
    )
    return obj


def to_mne_evoked(result: Workbench, condition: str, *, montage=None):
    """Create the mean for one condition with its actual accepted trial count."""
    import mne

    if condition not in result.averages:
        raise ValueError(f"No accepted epochs for {condition!r}")
    erp = result.averages[condition]
    info, scale = _info(result.selection, result.epochs.units, montage)
    evoked = mne.EvokedArray(
        erp.mean * scale,
        info,
        tmin=result.epochs.tmin,
        comment=str(condition),
        nave=erp.count,
        verbose=False,
    )
    return evoked


def save_fif(data, path):
    """Publish a single FIF after MNE finishes writing it, preserving any old file on failure."""
    import mne

    dest = Path(path)
    if dest.suffix.lower() != ".fif":
        raise ValueError("Choose a .fif filename")
    with TemporaryDirectory(dir=dest.parent) as tmp:
        staged = Path(tmp) / dest.name
        if isinstance(data, mne.Evoked):
            data.save(staged, overwrite=True, verbose=False)
        else:
            data.save(staged, fmt="double", overwrite=True, verbose=False)
        if len(list(Path(tmp).iterdir())) != 1:
            raise ValueError("Split FIF output is unsupported. Select a smaller interval")
        os.replace(staged, dest)
