"""Shared helpers for MNE Raw -> SourceFile conversion."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import List

import mne
import numpy as np

from ..models import DT_FLOAT32, DT_FLOAT64, ChannelDef, Event, SourceFile


def raw_to_source_file(raw: mne.io.BaseRaw, path: str, fmt: str) -> SourceFile:
    channels: List[ChannelDef] = []
    channel_lengths: dict[int, int] = {}
    channel_types = raw.get_channel_types()
    is_meg = any(kind in {"mag", "grad", "ref_meg"} for kind in channel_types)
    dtype = np.float64 if is_meg else np.float32
    data_type = DT_FLOAT64 if is_meg else DT_FLOAT32

    for i, name in enumerate(raw.ch_names):
        ch = raw.info["chs"][i]
        unit = _unit_name(ch["unit"], default="" if is_meg else "uV")
        physical_min, physical_max = _channel_extrema(raw, i)
        channels.append(
            ChannelDef(
                label=name,
                channel_id=i,
                sample_rate=float(raw.info["sfreq"]),
                data_type=data_type,
                type=channel_types[i],
                unit=unit,
                physical_min=physical_min,
                physical_max=physical_max,
            )
        )
        channel_lengths[i] = int(raw.n_times)

    events = _annotations_to_events(raw, offset=raw.first_time)
    if is_meg:
        events.extend(_stimulus_events(raw, channel_types))
        events.sort(key=lambda event: event.onset)

    return SourceFile(
        path=path,
        format=fmt,
        name=os.path.splitext(os.path.basename(path))[0],
        channels=channels,
        events=events,
        patient_id=str(raw.info.get("subject_info") or ""),
        recording_id=raw.info.get("description") or "",
        start_time=(raw.info["meas_date"] + timedelta(seconds=raw.first_time) if raw.info.get("meas_date") else None),
        data_record_dur_sec=1.0,
        channel_lengths=channel_lengths,
        channel_reader=lambda channel_id, start, stop: raw.get_data(
            picks=[channel_id], start=start, stop=stop
        )[0].astype(dtype, copy=False),
        close_callback=raw.close,
        acquisition_metadata=_meg_acquisition(raw, channel_types) if is_meg else None,
    )


def _channel_extrema(
    raw: mne.io.BaseRaw, channel_id: int, chunk_samples: int = 1_000_000
) -> tuple[float, float]:
    minimum, maximum = float("inf"), float("-inf")
    for start in range(0, int(raw.n_times), chunk_samples):
        values = raw.get_data(
            picks=[channel_id],
            start=start,
            stop=min(start + chunk_samples, raw.n_times),
        )[0]
        if values.size:
            minimum = min(minimum, float(np.min(values)))
            maximum = max(maximum, float(np.max(values)))
    if not np.isfinite(minimum) or not np.isfinite(maximum):
        return -1.0, 1.0
    if minimum == maximum:
        return minimum - 1.0, maximum + 1.0
    return minimum, maximum


def _unit_name(unit: int, default: str) -> str:
    mapping = {
        mne.io.constants.FIFF.FIFF_UNIT_V: "V",
        mne.io.constants.FIFF.FIFF_UNIT_T: "T",
        mne.io.constants.FIFF.FIFF_UNIT_T_M: "T/m",
    }
    return mapping.get(unit, default)


def _annotations_to_events(raw: mne.io.BaseRaw, offset: float = 0) -> List[Event]:
    if raw.annotations is None or len(raw.annotations) == 0:
        return []
    events: List[Event] = []
    for onset, duration, desc in zip(raw.annotations.onset, raw.annotations.duration, raw.annotations.description):
        events.append(
            Event(
                onset=round((onset - offset) * 1_000_000),
                duration=round(duration * 1_000_000),
                channel_id=0xFFFF,
                type="marker",
                code=str(desc),
                description=str(desc),
                source="mne",
            )
        )
    return events


def _stimulus_events(raw: mne.io.BaseRaw, channel_types: list[str]) -> List[Event]:
    events = []
    for i, kind in enumerate(channel_types):
        if kind != "stim":
            continue
        transitions = mne.find_events(
            raw, stim_channel=raw.ch_names[i], consecutive=True,
            shortest_event=1, initial_event=True, verbose=False,
        )
        for sample, _, code in transitions:
            events.append(Event(
                onset=round((int(sample) - raw.first_samp) * 1_000_000 / raw.info["sfreq"]),
                channel_id=i,
                type="marker",
                code=str(code),
                source="mne-stim",
            ))
    return events


def _meg_acquisition(raw: mne.io.BaseRaw, channel_types: list[str]) -> dict:
    info = raw.info
    data = {
        "version": 1,
        "modalities": ["meg", "eeg"] if "eeg" in channel_types else ["meg"],
        "first_sample": int(raw.first_samp),
        "sensors": [
            {
                "channel_id": i,
                "coil_type": int(channel["coil_type"]),
                "coordinate_frame": int(channel["coord_frame"]),
                "location": [float(value) if np.isfinite(value) else None for value in channel["loc"]],
                "bad": channel["ch_name"] in info["bads"],
            }
            for i, channel in enumerate(info["chs"])
        ],
        "digitization": [
            {
                "kind": int(point["kind"]),
                "ident": int(point["ident"]),
                "coordinate_frame": int(point["coord_frame"]),
                "position": np.asarray(point["r"]).tolist(),
            }
            for point in (info["dig"] or [])
        ],
    }
    if info["meas_date"] is not None:
        data["measurement_time"] = info["meas_date"].isoformat()
    if info["dev_head_t"] is not None:
        transform = info["dev_head_t"]
        data["device_to_head"] = {
            "from": int(transform["from"]),
            "to": int(transform["to"]),
            "matrix": np.asarray(transform["trans"]).tolist(),
        }
    return data
