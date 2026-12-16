"""Write downloaded study arrays to a NumPy .npz archive."""

from __future__ import annotations

import json
from typing import Any, Dict, List

import numpy as np

from ...models import Event


def write_npz_from_study(
    output_path: str,
    study: Dict[str, Any],
    channel_data: Dict[int, np.ndarray],
    events: List[Event],
    *,
    selection: dict | None = None,
) -> None:
    channels = study.get("channels", [])
    if not channels:
        raise ValueError("no channels")

    arrays: Dict[str, Any] = {
        "study_id": np.asarray(study.get("study_id", "")),
        "name": np.asarray(study.get("name", "")),
        "channel_ids": np.asarray([int(ch["channel_id"]) for ch in channels], dtype=np.int32),
        "labels": np.asarray([str(ch.get("label", "")) for ch in channels]),
        "sample_rates": np.asarray([float(ch.get("sample_rate", 0.0)) for ch in channels], dtype=np.float64),
        "data_types": np.asarray([int(ch.get("data_type", 0)) for ch in channels], dtype=np.uint8),
    }

    if selection is not None:
        arrays["selection_json"] = np.asarray(json.dumps(selection, allow_nan=False))
    if study.get("acquisition_metadata") is not None:
        arrays["acquisition_metadata_json"] = np.asarray(
            json.dumps(study["acquisition_metadata"], allow_nan=False)
        )
    if "record_start_unix_us" in study:
        arrays["record_start_unix_us"] = np.int64(study["record_start_unix_us"])
    for field in ("digital_min", "digital_max", "physical_min", "physical_max"):
        arrays[field] = np.asarray([ch.get(field, 0) for ch in channels])
    arrays["channel_types"] = np.asarray([str(ch.get("type", "")) for ch in channels])
    arrays["units"] = np.asarray([str(ch.get("unit", "")) for ch in channels])

    for ch in channels:
        ch_id = int(ch["channel_id"])
        spans = ch.get("spans", [(0, len(channel_data[ch_id]))])
        arrays[f"spans_{ch_id}"] = np.asarray(spans, dtype=np.uint64).reshape(-1, 2)
        arrays[f"ch_{ch_id}"] = np.asarray(channel_data[ch_id])

    if events:
        arrays["event_onset"] = np.asarray([e.onset for e in events], dtype=np.int64)
        arrays["event_duration"] = np.asarray([e.duration for e in events], dtype=np.int64)
        arrays["event_channel_id"] = np.asarray([e.channel_id for e in events], dtype=np.uint16)
        arrays["event_code"] = np.asarray([e.code for e in events])
        arrays["event_description"] = np.asarray([e.description for e in events])

        for field in ("event_id", "type", "trial_id", "source"):
            key = "event_id" if field == "event_id" else "event_" + field
            arrays[key] = np.asarray([getattr(e, field) for e in events], dtype=str)
        arrays["event_confidence"] = np.asarray([e.confidence for e in events], dtype=np.float64)
        arrays["event_attributes_json"] = np.asarray([
            json.dumps(e.attributes, ensure_ascii=False, sort_keys=True, allow_nan=False)
            for e in events
        ])

    np.savez_compressed(output_path, **arrays)
