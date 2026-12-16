"""Write downloaded study data to EDF/BDF."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
from fractions import Fraction
from math import gcd, isclose, lcm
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

    preferred = Fraction(str(study.get("data_record_dur_sec") or 1))
    rates = []
    for ch in channels:
        rate = Fraction(str(ch["sample_rate"]))
        spr = ch.get("samples_per_record")
        if spr and preferred > 0 and isclose(float(rate * preferred), spr, rel_tol=1e-12):
            rate = Fraction(spr) / preferred
        rates.append(rate)
    counts = [len(channel_data[ch["channel_id"]]) for ch in channels]
    if min(rates) <= 0 or min(counts) <= 0:
        raise ValueError("EDF requires positive rates and nonempty channels")
    durations = {n / rate for n, rate in zip(counts, rates)}
    if len(durations) != 1:
        raise ValueError("EDF channels must have equal durations")
    total = durations.pop()
    duration = _record_duration(preferred, rates, counts, total)
    per_record = [int(duration * rate) for rate in rates]
    record_count = int(total / duration)
    ftype = pyedflib.FILETYPE_BDFPLUS if file_type == "bdf" else pyedflib.FILETYPE_EDFPLUS
    start = study.get("record_start_time")
    if isinstance(start, str):
        start = datetime.fromisoformat(start.replace("Z", "+00:00"))
    if not start or start.year == 1:
        start = datetime.now().replace(microsecond=0)
    duration_us = int(duration * 1_000_000)
    duration_text = _seconds(duration_us)
    if len(duration_text) > 8:
        raise ValueError("record duration exceeds EDF header width")
    annotations = [_annotation(event, start.microsecond) for event in events]
    # Keep the full 64-slot capacity when the first TAL fits next to the clock.
    per_slot = (len(events) + record_count - 1) // record_count
    slots = min(64, 1 + per_slot)
    if per_slot > 64:
        raise ValueError("too many annotations for EDF records")
    writer = pyedflib.EdfWriter(output_path, n_channels=n, file_type=ftype)
    try:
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
                "startdate": start.replace(microsecond=0),
                "birthdate": "",
            }
        )

        headers = []
        scales = []
        for ch, spr in zip(channels, per_record):
            if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                limit = 1 << (23 if file_type == "bdf" else 15)
                dig_min, dig_max = -limit, limit - 1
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

            unit = str(ch.get("unit", "uV")).replace("µV", "uV").replace("μV", "uV")
            scale = 1
            if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                unit, scale, phys_min, phys_max = _float_calibration(unit, phys_min, phys_max)
            scales.append(scale)
            headers.append(
                {
                    "label": str(ch.get("label", ""))[:16],
                    "dimension": unit,
                    "sample_frequency": spr,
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
            for ch, header, spr, scale in zip(channels, headers, per_record, scales):
                arr = channel_data[ch["channel_id"]]
                raw = np.asarray(arr[record * spr:(record + 1) * spr])
                lo, hi = header["digital_min"], header["digital_max"]
                if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                    pmin, pmax = header["physical_min"], header["physical_max"]
                    raw = np.rint((raw.astype(np.float64) * scale - pmin) * ((hi - lo) / (pmax - pmin)) + lo)
                if not np.isfinite(raw).all() or raw.min() < lo or raw.max() > hi:
                    raise ValueError("samples outside EDF calibration range")
                parts.append(raw.astype(np.int32))
            if writer.blockWriteDigitalSamples(np.concatenate(parts)) != 0:
                raise OSError("EDF record write failed")

    finally:
        writer.close()

    # pyedflib truncates fractional record durations and rounds event times to
    # 100 us. Write the exact duration and EDF+ time-stamped annotation lists
    # into its reserved fields. The digital samples stay in their original records.
    sample_bytes = 3 if file_type == "bdf" else 2
    signal_bytes = sum(per_record) * sample_bytes
    header_bytes = 256 * (1 + n + slots)
    with open(output_path, "r+b") as out:
        out.seek(256 + 216 * (n + slots) + 8 * n)
        widths = [int(out.read(8)) * sample_bytes for _ in range(slots)]
        if len(set(widths)) != 1 or any(len(a) > widths[0] for a in annotations):
            raise ValueError("annotation exceeds EDF signal capacity, use NPZ")
        record_bytes = signal_bytes + sum(widths)
        if out.seek(0, 2) != header_bytes + record_bytes * record_count:
            raise OSError("unexpected EDF record layout")
        out.seek(244)
        out.write(duration_text.ljust(8))
        if duration == 1 and not start.microsecond:
            record_count = (len(events) + per_slot - 1) // per_slot if events else 0
        for i in range(record_count):
            clock = b"+" + _seconds(start.microsecond + i * duration_us) + b"\x14\x14\0"
            first = i * per_slot
            fields = [clock, *annotations[first:first + per_slot]]
            if len(fields) > slots:
                fields[0] += fields.pop(1)
                if len(fields[0]) > widths[0]:
                    raise ValueError("annotation exceeds EDF signal capacity, use NPZ")
            out.seek(header_bytes + i * record_bytes + signal_bytes)
            out.write(b"".join(field.ljust(widths[0], b"\0") for field in fields))

    with pyedflib.EdfReader(output_path) as reader:
        if (reader.starttime_subsecond != start.microsecond * 10
                or round(reader.datarecord_duration * 1e6) != duration_us
                or list(reader.getNSamples()) != counts):
            raise OSError("EDF clock or sample count changed during export")
        for i, (ch, header, scale) in enumerate(zip(channels, headers, scales)):
            pmin, pmax = header["physical_min"], header["physical_max"]
            if (reader.getPhysicalDimension(i) != header["dimension"]
                    or not isclose(reader.getPhysicalMinimum(i), pmin, rel_tol=1e-12)
                    or not isclose(reader.getPhysicalMaximum(i), pmax, rel_tol=1e-12)):
                raise OSError("EDF calibration changed during export")
            if ch.get("data_type") in (DT_FLOAT32, DT_FLOAT64):
                step = (pmax - pmin) / (header["digital_max"] - header["digital_min"])
                samples = channel_data[ch["channel_id"]]
                for offset in range(0, len(samples), 65536):
                    expected = np.asarray(samples[offset:offset + 65536], dtype=np.float64) * scale
                    actual = reader.readSignal(i, start=offset, n=len(expected))
                    if (len(actual) != len(expected)
                            or not np.allclose(actual, expected, rtol=1e-12, atol=step * 0.500001)):
                        raise OSError("EDF physical samples changed beyond quantization tolerance")
        onsets, durations, labels = reader.readAnnotations()
        if len(labels) != len(events):
            raise OSError("EDF annotation count changed during export")
        for event, onset, length, label in zip(events, onsets, durations, labels):
            expected = -1 if event.attributes.get("duration_unknown") else event.duration
            if (round(onset * 1e6) != event.onset or label != (event.description or event.code)
                    or (-1 if length < 0 else round(length * 1e6)) != expected):
                raise OSError("EDF annotation changed during export")


def _float_calibration(unit, low, high):
    """Choose fixed-point EDF limits before converting physical samples to integers."""
    if not np.isfinite([low, high]).all() or high <= low:
        raise ValueError("invalid floating point calibration")
    units = {"V": 0, "mV": 3, "uV": 6}
    exponent = 0
    if unit in units:
        volts = max(abs(low), abs(high)) / 10 ** units[unit]
        target = "uV" if volts < 0.001 else "mV" if volts < 1 else "V"
        exponent = units[target] - units[unit]
        unit = target

    def limit(value, direction):
        value = Decimal(str(value)).scaleb(exponent)
        for places in range(6, -1, -1):
            rounded = value.quantize(
                Decimal(1).scaleb(-places), rounding=direction
            )
            if len(format(rounded, "f")) <= 8:
                return float(rounded)
        raise ValueError("physical range exceeds EDF header width, use NPZ")

    if max(abs(low), abs(high)) * 10 ** exponent >= 1e8:
        raise ValueError("physical range exceeds EDF header width, use NPZ")
    minimum, maximum = limit(low, ROUND_FLOOR), limit(high, ROUND_CEILING)
    # Do not let header rounding increase the quantization step by more than 1%.
    if maximum - minimum > 1.01 * (high - low) * 10 ** exponent:
        raise ValueError("physical range loses precision in EDF header, use NPZ")
    return unit, 10 ** exponent, minimum, maximum


def _seconds(us: int) -> bytes:
    whole, fraction = divmod(abs(us), 1_000_000)
    text = f"{whole}.{fraction:06d}".rstrip("0").rstrip(".")
    return (("-" if us < 0 else "") + text).encode("ascii")


def _annotation(event: Event, offset: int) -> bytes:
    text = (event.description or event.code).encode("utf-8")
    if not text or any(c in text for c in (0, 20, 21)):
        raise ValueError("invalid EDF annotation text")
    onset = event.onset + offset
    tal = (b"+" if onset >= 0 else b"") + _seconds(onset)
    if not event.attributes.get("duration_unknown"):
        if event.duration < 0:
            raise ValueError("negative EDF annotation duration")
        tal += b"\x15" + _seconds(event.duration)
    return tal + b"\x14" + text + b"\x14\0"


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
