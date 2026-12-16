"""Read EDF/BDF files into SourceFile."""

from __future__ import annotations

import os

import numpy as np
import pyedflib

from ..models import DT_INT16, DT_INT24, ChannelDef, Event, SourceFile


def read_edf(path: str) -> SourceFile:
    f = pyedflib.EdfReader(path)
    try:
        is_bdf = f.filetype in (pyedflib.FILETYPE_BDF, pyedflib.FILETYPE_BDFPLUS)
        data_type = DT_INT24 if is_bdf else DT_INT16
        n_signals = f.signals_in_file
        channels: list[ChannelDef] = []
        channel_lengths: dict[int, int] = {}

        lengths = f.getNSamples()
        for i in range(n_signals):
            dig_min = int(f.getDigitalMinimum(i))
            dig_max = int(f.getDigitalMaximum(i))
            phys_min = float(f.getPhysicalMinimum(i))
            phys_max = float(f.getPhysicalMaximum(i))
            scale = 1.0
            offset = 0.0
            if dig_max != dig_min:
                scale = (phys_max - phys_min) / (dig_max - dig_min)
                offset = phys_min - scale * dig_min

            spr = int(f.smp_per_record(i))
            ch = ChannelDef(
                label=f.getLabel(i).strip(),
                channel_id=i,
                sample_rate=float(f.getSampleFrequency(i)),
                data_type=data_type,
                unit=f.getPhysicalDimension(i).strip() or "uV",
                physical_min=phys_min,
                physical_max=phys_max,
                digital_min=dig_min,
                digital_max=dig_max,
                scale_factor=scale,
                offset=offset,
                transducer=f.getTransducer(i).strip(),
                prefilter=f.getPrefilter(i).strip(),
                samples_per_record=spr,
            )
            channels.append(ch)
            channel_lengths[i] = int(lengths[i])

        fmt = "bdf" if is_bdf else "edf"
        events = [
            Event(type="marker", onset=round(onset * 1_000_000),
                  duration=max(0, round(duration * 1_000_000)),
                  code=str(text), description=str(text), source=fmt + "+",
                  attributes={"duration_unknown": "true"} if duration < 0 else {})
            for onset, duration, text in zip(*f.readAnnotations())
        ]
        return SourceFile(
            events=events,
            close_callback=f.close,
            path=path,
            format=fmt,
            name=os.path.splitext(os.path.basename(path))[0],
            channels=channels,
            patient_id=f.getPatientCode().strip(),
            recording_id=f.getRecordingAdditional().strip(),
            # EDFLIB exposes the offset in 100 ns ticks.
            start_time=f.getStartdatetime().replace(microsecond=f.starttime_subsecond // 10),
            data_record_dur_sec=float(f.datarecord_duration),
            channel_lengths=channel_lengths,
            channel_reader=lambda channel_id, start, stop: _read_digital_range(
                f, channel_id, start, min(stop, channel_lengths[channel_id]), data_type
            ),
        )
    except BaseException:
        f.close()
        raise


def _read_digital_range(reader, signal_idx: int, start: int, stop: int, data_type: int) -> np.ndarray:
    n = max(0, stop - start)
    buf = np.empty(n, dtype=np.int32)
    if n:
        reader.read_digital_signal(signal_idx, start, n, buf)
    return buf.astype(np.int16) if data_type == DT_INT16 else buf
