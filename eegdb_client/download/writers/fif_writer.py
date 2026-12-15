"""Write downloaded study data to FIF via MNE."""

from __future__ import annotations

import os
import tempfile
from datetime import datetime
from contextlib import ExitStack
from typing import Any, Dict, List

import mne
import numpy as np

from mne._fiff._digitization import DigPoint

from ...models import DT_INT16, DT_INT24, Event


def _si_values(channel, values, kind):
    if kind == "stim":
        return values
    dtype = channel.get("data_type")
    if dtype in (DT_INT16, DT_INT24):
        dmin, dmax = channel.get("digital_min", 0), channel.get("digital_max", 0)
        if dmin == dmax == 0:
            limit = 1 << (15 if dtype == DT_INT16 else 23)
            dmin, dmax = -limit, limit - 1
        pmin, pmax = channel.get("physical_min", 0), channel.get("physical_max", 0)
        if dmin >= dmax or pmin == pmax or not np.isfinite([pmin, pmax]).all():
            raise ValueError("invalid ADC calibration")
        values = pmin + (values.astype(np.float64) - dmin) * ((pmax - pmin) / (dmax - dmin))
    if kind in {"eeg", "eog", "ecg", "emg", "seeg", "ecog", "dbs", "bio"}:
        unit = channel.get("unit", "").strip().lower().replace("µ", "u").replace("μ", "u")
        factor = {"v": 1, "mv": 1e-3, "uv": 1e-6, "nv": 1e-9}.get(unit)
        if factor is None:
            raise ValueError(f"unsupported voltage unit {unit!r}")
        return values * factor
    return values


def write_fif_from_study(
    output_path: str,
    study: Dict[str, Any],
    channel_data: Dict[int, np.ndarray],
    events: List[Event],
) -> None:
    channels = study.get("channels", [])
    if not channels:
        raise ValueError("no channels")

    sfreq = float(channels[0].get("sample_rate", 256.0))
    ch_names = [str(ch.get("label", f"CH{ch['channel_id']}")) for ch in channels]
    acquisition = study.get("acquisition_metadata") or {}
    is_meg = any(ch.get("type") in {"mag", "grad", "ref_meg"} for ch in channels)
    sample_counts = {len(channel_data[ch["channel_id"]]) for ch in channels}
    if is_meg:
        if acquisition.get("version") != 1:
            raise ValueError("MEG FIF export requires acquisition metadata version 1")
    if len(sample_counts) != 1 or not sfreq > 0 or any(float(ch["sample_rate"]) != sfreq for ch in channels):
        raise ValueError("FIF export requires aligned channels with the same sampling rate")
    sample_count = min(sample_counts)
    with tempfile.TemporaryDirectory(prefix="eegdb-fif-") as temp_dir, ExitStack() as stack:
        data = np.memmap(
            os.path.join(temp_dir, "channels.bin"),
            dtype=np.float64,
            mode="w+",
            shape=(len(channels), sample_count),
        )
        stack.callback(data._mmap.close)
        ch_types = [(ch.get("type") or ("misc" if is_meg else "eeg")).lower() for ch in channels]
        for i, ch in enumerate(channels):
            for start in range(0, sample_count, 65536):
                end = min(start + 65536, sample_count)
                data[i, start:end] = _si_values(ch, channel_data[ch["channel_id"]][start:end], ch_types[i])
        data.flush()

        info = mne.create_info(ch_names=ch_names, sfreq=sfreq, ch_types=ch_types)
        if is_meg:
            _restore_acquisition(info, channels, acquisition)
        raw = mne.io.RawArray(data, info, first_samp=acquisition.get("first_sample", 0), copy=None)
        if acquisition.get("measurement_time"):
            raw.set_meas_date(datetime.fromisoformat(acquisition["measurement_time"]))
        elif study.get("record_start_time") and not str(study["record_start_time"]).startswith("0001-"):
            raw.set_meas_date(datetime.fromisoformat(study["record_start_time"].replace("Z", "+00:00")))
        # Trigger events derived from the original stimulus samples remain in
        # the stimulus channel. Writing them as annotations would duplicate them on re-import.
        annotations = [event for event in events if event.source != "mne-stim"] if is_meg else events
        if annotations:
            onsets = [e.onset / 1_000_000.0 for e in annotations]
            durations = [e.duration / 1_000_000.0 for e in annotations]
            descriptions = [e.description or e.code for e in annotations]
            raw.set_annotations(mne.Annotations(onsets, durations, descriptions))
        raw.save(output_path, fmt="double" if is_meg else "single", overwrite=True)


def _restore_acquisition(info: mne.Info, channels: list, acquisition: dict) -> None:
    fiff = mne.io.constants.FIFF
    units = {"T": fiff.FIFF_UNIT_T, "T/m": fiff.FIFF_UNIT_T_M, "V": fiff.FIFF_UNIT_V}
    sensors = {sensor["channel_id"]: sensor for sensor in acquisition.get("sensors", [])}
    bads = []
    for channel, target in zip(channels, info["chs"]):
        sensor = sensors.get(channel["channel_id"])
        if sensor is None:
            continue
        unit = channel.get("unit")
        if unit in units:
            target["unit"] = units[unit]
        target["coil_type"] = sensor["coil_type"]
        target["coord_frame"] = sensor["coordinate_frame"]
        if sensor.get("location"):
            target["loc"] = np.asarray(sensor["location"], dtype=np.float64)
        if sensor.get("bad"):
            bads.append(target["ch_name"])
    transform = acquisition.get("device_to_head")
    with info._unlock():
        info["bads"] = bads
        info["dev_head_t"] = (
            mne.transforms.Transform(transform["from"], transform["to"], transform["matrix"])
            if transform else None
        )
        info["dig"] = [
            DigPoint(
                kind=point["kind"],
                ident=point["ident"],
                coord_frame=point["coordinate_frame"],
                r=np.asarray(point["position"]),
            )
            for point in acquisition.get("digitization", [])
        ] or None
