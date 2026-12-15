"""Write downloaded study data to EDF/BDF."""

from __future__ import annotations

from datetime import datetime
from fractions import Fraction
from math import gcd, lcm
from typing import Any, Dict, List

import numpy as np
import pyedflib

from ...models import DT_FLOAT32, DT_FLOAT64, DT_INT24, Event


def write_edf_from_study(
    output_path: str,
    study: Dict[str, Any],
    channel_data: Dict[int, np.ndarray],
    events: List[Event],
    file_type: str = "edf",
) -> None:
    channels = study.get("channels", [])
    n = len(channels)
    if n == 0:
        raise ValueError("no channels")

    rates = [Fraction(str(ch["sample_rate"])) for ch in channels]
    counts = [len(channel_data[ch["channel_id"]]) for ch in channels]
    if min(rates) <= 0 or min(counts) <= 0:
        raise ValueError("EDF requires positive rates and nonempty channels")
    durations = {n / rate for n, rate in zip(counts, rates)}
    if len(durations) != 1:
        raise ValueError("EDF channels must have equal durations")
    total = durations.pop()
    preferred = Fraction(str(study.get("data_record_dur_sec") or 1))
    duration = _record_duration(preferred, rates, counts, total)
    per_record = [int(duration * rate) for rate in rates]
    record_count = int(total / duration)
    ftype = pyedflib.FILETYPE_BDFPLUS if file_type == "bdf" else pyedflib.FILETYPE_EDFPLUS
    writer = pyedflib.EdfWriter(output_path, n_channels=n, file_type=ftype)
    try:
        start = study.get("record_start_time")
        if isinstance(start, str):
            start = datetime.fromisoformat(start.replace("Z", "+00:00"))
        if start and start.year == 1:
            start = None
        if duration != 1:
            writer.setDatarecordDuration(float(duration))
        if events:
            slots = (len(events) + record_count - 1) // record_count
            if slots > 64:
                raise ValueError("too many annotations for EDF records")
            writer.set_number_of_annotation_signals(slots)
        writer.setHeader(
            {
                "technician": "",
                "recording_additional": study.get("name", ""),
                "patientname": "",
                "patient_additional": "",
                "patientcode": study.get("patient_id", ""),
                "equipment": "",
                "admincode": "",
                "gender": "",
                "sex": "",
                "startdate": start or datetime.now(),
                "birthdate": "",
            }
        )

        headers = []
        for ch in channels:
            if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                dig_min = -32768
                dig_max = 32767
            else:
                if ch.get("data_type") == DT_INT24:
                    dig_min = int(ch.get("digital_min", -8388608))
                    dig_max = int(ch.get("digital_max", 8388607))
                else:
                    dig_min = int(ch.get("digital_min", -32768))
                    dig_max = int(ch.get("digital_max", 32767))
            phys_min = float(ch.get("physical_min", dig_min))
            phys_max = float(ch.get("physical_max", dig_max))
            if dig_min == dig_max == 0:
                limit = 1 << (23 if ch.get("data_type") == DT_INT24 else 15)
                dig_min, dig_max = -limit, limit - 1
            if phys_max == phys_min or dig_max <= dig_min:
                raise ValueError("invalid signal calibration")

            sr = float(ch.get("sample_rate", 256.0))
            headers.append(
                {
                    "label": str(ch.get("label", ""))[:16],
                    "dimension": str(ch.get("unit", "uV"))[:8],
                    "sample_frequency": sr,
                    "physical_min": phys_min,
                    "physical_max": phys_max,
                    "digital_min": dig_min,
                    "digital_max": dig_max,
                    "transducer": str(ch.get("transducer", ""))[:80],
                    "prefilter": str(ch.get("prefilter", ""))[:80],
                }
            )

        writer.setSignalHeaders(headers)
        if any(writer.get_smp_per_record(i) != spr for i, spr in enumerate(per_record)):
            raise ValueError("EDF cannot represent requested sample rates")
        for record in range(record_count):
            parts = []
            for ch, header, spr in zip(channels, headers, per_record):
                arr = channel_data[ch["channel_id"]]
                raw = np.asarray(arr[record * spr:(record + 1) * spr])
                lo, hi = header["digital_min"], header["digital_max"]
                if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                    pmin, pmax = header["physical_min"], header["physical_max"]
                    raw = np.rint((raw.astype(np.float64) - pmin) * ((hi - lo) / (pmax - pmin)) + lo)
                if not np.isfinite(raw).all() or raw.min() < lo or raw.max() > hi:
                    raise ValueError("samples outside EDF calibration range")
                parts.append(raw.astype(np.int32))
            if writer.blockWriteDigitalSamples(np.concatenate(parts)) != 0:
                raise OSError("EDF record write failed")

        for e in events:
            seconds = -1 if e.attributes.get("duration_unknown") else e.duration / 1_000_000
            if writer.writeAnnotation(e.onset / 1_000_000, seconds, e.description or e.code) != 0:
                raise OSError("EDF annotation write failed")
    finally:
        writer.close()


def _record_duration(preferred, rates, counts, total):
    # A record must occupy an integer number of 10-us ticks and contain
    # whole samples on every clock. Never pad the last record.
    quantum = lcm(*[(rate / 100000).denominator for rate in rates])
    ticks = total * 100000
    if ticks.denominator != 1 or ticks % quantum:
        raise ValueError("recording cannot be represented exactly in EDF")
    for candidate in (preferred, Fraction(1), Fraction(quantum, 100000)):
        if (Fraction(1, 1000) <= candidate <= 60 and not total % candidate
                and not (candidate * 100000) % quantum):
            return candidate
    # Handle sub-millisecond quanta by finding a divisor of all channel counts.
    common = gcd(*counts)
    for multiple in range(1, 101):
        candidate = Fraction(quantum * multiple, 100000)
        if candidate >= Fraction(1, 1000) and not total % candidate and common % int(total / candidate) == 0:
            return candidate
    raise ValueError("no whole EDF record duration fits these samples")
