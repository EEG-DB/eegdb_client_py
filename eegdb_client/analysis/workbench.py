"""Event-aligned physical signals and per-condition ERPs for either query backend."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from datetime import datetime
from typing import Iterable

import numpy as np
import pandas as pd

from .epochs import EEGDBEpochs
from .selection import Selection


def recording_origin(study):
    """Unix microseconds for absolute event clocks, or None for relative events."""
    if study.get("record_start_unix_us") is not None:
        return int(study["record_start_unix_us"])
    stamp = study.get("record_start_time")
    if not stamp or str(stamp).startswith("0001-"):
        return None
    parsed = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("record_start_time must include its timezone")
    return round(parsed.timestamp() * 1e6)


@dataclass
class ERP:
    condition: str
    count: int
    mean: np.ndarray
    std: np.ndarray
    sem: np.ndarray


@dataclass
class Workbench:
    """One trial table row per selected trigger, including excluded epochs."""

    selection: Selection
    epochs: EEGDBEpochs
    trials: pd.DataFrame
    averages: dict[str, ERP]

    def erp_table(self) -> pd.DataFrame:
        frames = []
        for label, erp in self.averages.items():
            for i, ch in enumerate(self.epochs.channel_ids):
                frames.append(
                    pd.DataFrame(
                        dict(
                            condition=label,
                            count=erp.count,
                            channel_id=ch,
                            channel=self.epochs.channel_names[i],
                            unit=self.epochs.units[i],
                            time_ms=self.epochs.time_axis_ms,
                            mean=erp.mean[i],
                            std=erp.std[i],
                            sem=erp.sem[i],
                        )
                    )
                )
        return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _trial_info(events):
    grouped = {}
    for event in events:
        tid = event.get("trial_id")
        if not tid:
            continue
        group = grouped.setdefault(tid, {})
        group.setdefault(event["type"], event)
    rows = {}
    for tid, group in grouped.items():
        stimulus = group.get("stimulus", {})
        response = group.get("response", {})
        attrs = stimulus.get("attributes") or {}
        delay = None
        if stimulus and response:
            dt = response["onset_us"] - stimulus["onset_us"]
            if dt >= 0:
                delay = dt / 1000
        rows[tid] = dict(
            condition=attrs.get("condition") or attrs.get("trial_type") or stimulus.get("code", ""),
            stimulus_code=stimulus.get("code", ""),
            response_code=response.get("code", ""),
            correct=(response.get("attributes") or {}).get("correct", ""),
            reaction_ms=delay,
        )
    return rows


def analyze_epochs(
    query,
    study_id: str,
    channels: Iterable[int] | None = None,
    *,
    start: int = 0,
    end: int | None = None,
    event_type: str = "stimulus",
    codes: Iterable[str] = (),
    pre_ms: int = 200,
    post_ms: int = 800,
    baseline_ms: tuple[float, float] | None = None,
    reject_artifact: bool = True,
    references: Iterable[int] = (),
    max_samples: int | None = None,
) -> Workbench:
    """Select triggers in [start,end), reject incomplete windows and average by condition.

    Codes match exactly. The baseline is half-open, in milliseconds relative to
    the trigger. Standard deviation and SEM are undefined for a single trial.
    """
    sel = Selection.resolve(query, study_id, channels, start, end)
    rate = sel.rate
    if pre_ms < 0 or post_ms < 0:
        raise ValueError("Use nonnegative pre and post windows")
    pre, post = (int(np.floor(v * rate / 1000 + 0.5)) for v in (pre_ms, post_ms))
    if pre + post == 0:
        raise ValueError("The epoch contains no samples")
    width = pre + post
    if max_samples and (max(width, sel.end - start) * len(sel.ids) > max_samples):
        raise ValueError("Choose a smaller analysis interval or fewer channels")
    times = (np.arange(width) - pre) * 1000 / rate
    if baseline_ms is not None:
        a, b = baseline_ms
        mask = (times >= a) & (times < b)
        if not (-pre_ms <= a < b <= post_ms and mask.any()):
            raise ValueError("Choose a baseline containing samples inside the epoch")
    codes = {codes} if isinstance(codes, str) else set(codes)
    events = sorted(query.query_events(study_id).get("events") or [], key=lambda e: e["onset_us"])
    origin = recording_origin(sel.study) or 0
    info = _trial_info(events)
    # Prefix maxima handle nested artifacts in logarithmic time per trigger.
    artifacts = [e for e in events if e["type"] == "artifact"]
    onsets = [e["onset_us"] for e in artifacts]
    ends = np.maximum.accumulate(
        [e["onset_us"] + max(1, e.get("duration_us", 0)) for e in artifacts]
    )
    runs = list(sel.runs(query, study_id, references))
    starts = [r.start_index for r in runs]
    units = runs[0].units if runs else [ch.get("unit", "") for ch in sel.channels]
    rows, accepted, metadata, data = [], [], [], []
    for event in events:
        if event["type"] != event_type or (codes and event.get("code") not in codes):
            continue
        onset = event["onset_us"]
        center = int(np.floor((onset - origin) * rate / 1e6 + 0.5))
        if not start <= center < sel.end:
            continue
        lo, hi = center - pre, center + post
        j = bisect_right(onsets, onset + post_ms * 1000 - 1)
        artifact = bool(j and ends[j - 1] > onset - pre_ms * 1000)
        tid = event.get("trial_id", "")
        attrs = event.get("attributes") or {}
        row = dict(info.get(tid, {}))
        row.update(
            trial_id=tid,
            event_code=event.get("code", ""),
            event_type=event_type,
            event_onset_us=onset,
            sample_index=center,
            has_artifact=artifact,
            condition=row.get("condition")
            or attrs.get("condition")
            or attrs.get("trial_type")
            or event.get("code")
            or event_type,
        )
        i = bisect_right(starts, lo) - 1
        if lo < start or hi > sel.end:
            row["status"] = "boundary"
        elif artifact and reject_artifact:
            row["status"] = "artifact"
        elif i < 0 or runs[i].end_index < hi:
            row["status"] = "gap"
        else:
            run = runs[i]
            values = run.data[:, lo - run.start_index : hi - run.start_index]
            if not np.isfinite(values).all():
                row["status"] = "nonfinite"
            else:
                if max_samples and (len(data) + 1) * len(sel.ids) * width > max_samples:
                    raise ValueError("Too many epochs. Narrow the range or select event codes")
                if baseline_ms is not None:
                    values = values - values[:, mask].mean(axis=1, keepdims=True)
                row["status"] = "accepted"
                row["epoch_index"] = len(data)
                accepted.append(dict(event, sample_index=center))
                data.append(values)
                metadata.append(row)
        rows.append(row)
    epochs = EEGDBEpochs(
        study_id=study_id,
        data=np.stack(data) if data else np.empty((0, len(sel.ids), width)),
        sample_rate=rate,
        time_axis_ms=times,
        channel_ids=sel.ids,
        channel_names=sel.names,
        events=accepted,
        units=units,
        metadata=metadata,
        rejected_count=len(rows) - len(data),
    )
    groups = {}
    for i, row in enumerate(metadata):
        groups.setdefault(row["condition"], []).append(i)
    averages = {}
    for label, indices in groups.items():
        x = epochs.data[indices]
        std = x.std(axis=0, ddof=1) if len(x) > 1 else np.full(x.shape[1:], np.nan)
        averages[label] = ERP(label, len(x), x.mean(axis=0), std, std / np.sqrt(len(x)))
    return Workbench(sel, epochs, pd.DataFrame(rows), averages)
