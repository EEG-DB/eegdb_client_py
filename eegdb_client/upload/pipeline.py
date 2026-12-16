"""TCP upload pipeline: SourceFile -> CreateStudy -> WriteBatch -> Events -> Flush.

Batches are written in time-interleaved order (all channels for window t, then t+1),
matching EDF import's multi-channel time blocks so memtable flush can form the same
SSTable block shape.

FLOAT channels are uploaded as-is; compression / µV lossy quantize is done by the
EEGDB server via eegdb-codec (pkg/codec), not the Python client.
Download may optionally use TCP ReadCompressedBatch + local eegdb_codec decode
(--local-decode).
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
from fractions import Fraction
from dataclasses import replace
from datetime import timezone
import os
from collections import Counter
from pathlib import Path
from typing import Callable, Optional


from ..models import SourceFile, StudyAttrs
from ..transport.base import TransferClient, sample_array
from .checkpoint import (
    UploadCheckpoint,
    default_checkpoint_path,
    source_identity,
)

ProgressCallback = Callable[[str, float], None]
logger = logging.getLogger(__package__)


def _source_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        while chunk := stream.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def upload_source_file(
    client: TransferClient,
    source: SourceFile,
    attrs: Optional[StudyAttrs] = None,
    batch_seconds: float = 10.0,
    on_progress: Optional[ProgressCallback] = None,
    *,
    resume: bool = True,
    checkpoint_path: str | os.PathLike[str] | None = None,
) -> str:
    """Upload a source in bounded windows and release its backing reader."""
    try:
        return _upload_source_file(
            client,
            source,
            attrs,
            batch_seconds,
            on_progress,
            resume,
            checkpoint_path,
        )
    finally:
        source.close()


def _upload_source_file(
    client: TransferClient,
    source: SourceFile,
    attrs: Optional[StudyAttrs],
    batch_seconds: float,
    on_progress: Optional[ProgressCallback],
    resume: bool,
    checkpoint_path: str | os.PathLike[str] | None,
) -> str:
    logger.info(
        "upload started file=%s format=%s channels=%s",
        os.path.basename(source.path),
        source.format,
        len(source.channels),
    )
    attrs_dict = (attrs or StudyAttrs()).to_dict()
    channels = [ch.to_dict() for ch in source.channels]
    duration = Fraction(str(batch_seconds))
    if duration <= 0:
        raise ValueError("batch_seconds must be positive")
    steps = {ch.channel_id: Fraction(str(ch.sample_rate)) * duration for ch in source.channels}
    if len(steps) != len(channels) or any(step <= 0 for step in steps.values()):
        raise ValueError("expected unique channel IDs and positive sample rates")
    totals = {cid: source.channel_length(cid) for cid in steps}
    origin = None
    if source.start_time is not None:
        start = source.start_time
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        origin = round(start.timestamp() * 1_000_000)
    schema = hashlib.sha256(json.dumps(
        [channels, totals, str(duration), origin, source.data_record_dur_sec], sort_keys=True, allow_nan=False
    ).encode()).hexdigest()
    identity = source_identity(source.path) if source.path and os.path.isfile(source.path) else None
    source_meta = {
        "original_name": os.path.basename(source.path),
        "format": source.format,
        "size_bytes": identity["source_size"] if identity else 0,
    }
    if identity:
        source_meta["sha256"] = _source_sha256(source.path)
        if source_identity(source.path) != identity:
            raise ValueError("source file changed while hashing")

    checkpoint_file = Path(checkpoint_path) if checkpoint_path else default_checkpoint_path(source.path, client)
    checkpoint: UploadCheckpoint | None = None
    if resume and checkpoint_file.is_file():
        checkpoint = UploadCheckpoint.load(checkpoint_file)
        checkpoint.validate(source.path, client)
        if checkpoint.schema != schema:
            raise ValueError("source channels or batch duration changed since checkpoint")
        existing = client.get_study_for_download(checkpoint.study_id)
        original_hash = (existing.get("source_file") or {}).get("sha256")
        if original_hash and original_hash.lower() != source_meta.get("sha256"):
            raise ValueError("source file SHA-256 changed since checkpoint")
        if not existing.get("transfer_token"):
            raise ValueError("resume requires verified target coverage and a transfer token")
        _verify_resume(client, source, checkpoint, existing, totals, steps)
        if source.acquisition_metadata is not None and not existing.get("acquisition_metadata"):
            raise ValueError("MEG checkpoint refers to a Study without acquisition metadata; upload without resume")
        study_id = checkpoint.study_id
        if on_progress:
            on_progress(f"Resuming study {study_id}", 0.05)
    else:
        create_options = {"source_file": source_meta, "record_start_unix_us": origin,
                          "data_record_dur_sec": source.data_record_dur_sec}
        if source.acquisition_metadata is not None:
            create_options["acquisition_metadata"] = source.acquisition_metadata
        study_id = client.create_study(source.name, channels, attrs_dict, **create_options)
        if resume:
            checkpoint = UploadCheckpoint(
                **(identity or source_identity(source.path)),
                schema=schema,
                host=str(getattr(client, "host", "")),
                port=int(getattr(client, "port", 0)),
                database=str(getattr(client, "database", "default")),
                study_id=study_id,
            )
            checkpoint.save(checkpoint_file)
        if on_progress:
            on_progress("Study created", 0.05)

    if not channels:
        client.flush_study(study_id)
        if resume:
            checkpoint_file.unlink(missing_ok=True)
        return study_id

    # Adjacent half-open time windows share an exact boundary on each clock.
    windows = max(math.ceil(totals[cid] / step) for cid, step in steps.items())
    first = checkpoint.next_window if checkpoint else 0
    positions = checkpoint.next_indices if checkpoint else {}
    for window in range(first, windows):
        for ch in source.channels:
            cid = ch.channel_id
            start = positions.get(str(cid), 0)
            end = min(totals[cid], math.ceil((window + 1) * steps[cid]))
            if start == end:
                continue
            if not 0 <= start < end:
                raise ValueError(f"invalid checkpoint position for channel {cid}")
            values = source.read_channel(cid, start, end)
            if values.ndim != 1 or len(values) != end - start:
                raise ValueError(f"short source read for channel {cid} at {start}")
            client.write_batch(study_id, cid, ch.data_type, start, values)
            positions[str(cid)] = end
        if checkpoint:
            # Persist one complete window. On interruption, _verify_resume
            # reconciles each channel of the next window against the server.
            checkpoint.next_window = window + 1
            checkpoint.save(checkpoint_file)
        if on_progress:
            on_progress(f"Window {window+1}/{windows}", 0.05 + 0.85 * (window+1) / windows)
    if any(positions.get(str(cid), 0) != total for cid, total in totals.items()):
        raise ValueError("incomplete channel upload")
    if identity and source_identity(source.path) != identity:
        raise ValueError("source file changed during upload")

    if source.events:
        missing = [replace(event, onset=event.onset + (origin or 0)) for event in source.events]
        if checkpoint is not None:
            existing = client.read_events(study_id)
            missing = _missing_events(missing, existing)
            if checkpoint.events_complete and missing:
                raise ValueError("acknowledged events changed since checkpoint")
        if missing:
            client.write_events(study_id, missing)
        if checkpoint is not None:
            checkpoint.events_complete = True
            checkpoint.save(checkpoint_file)
        if on_progress:
            on_progress("Events written", 0.92)

    client.flush_study(study_id)
    if on_progress:
        on_progress("Flush complete", 1.0)
    if resume:
        checkpoint_file.unlink(missing_ok=True)
    logger.info("upload completed study_id=%s", study_id)
    return study_id


def _event_key(event) -> tuple:
    return (
        event.event_id,
        event.type.strip().lower(),
        event.onset,
        event.duration,
        event.channel_id,
        event.code.strip(),
        event.description,
        event.trial_id.strip(),
        event.source.strip(),
        event.confidence,
        tuple(sorted(event.attributes.items())),
    )


def _missing_events(wanted, existing):
    remaining = Counter(_event_key(event) for event in existing)
    missing = []
    for event in wanted:
        key = _event_key(event)
        if remaining[key]:
            remaining[key] -= 1
        else:
            missing.append(event)
    return missing

def _verify_resume(client, source, checkpoint, study, totals, steps):
    """Verify the durable prefix and any channels sent in the interrupted window."""
    study_id = checkpoint.study_id
    channels = {ch["channel_id"]: ch for ch in study["channels"]}
    if set(channels) != set(totals):
        raise ValueError("target channel set changed since checkpoint")
    for ch in source.channels:
        cid = ch.channel_id
        remote = channels[cid]
        for field in ("data_type", "sample_rate", "unit", "physical_min", "physical_max",
                      "digital_min", "digital_max"):
            if remote.get(field, 0) != getattr(ch, field):
                raise ValueError(f"target channel {cid} metadata changed since checkpoint")
        acknowledged = checkpoint.next_indices.get(str(cid), 0)
        lo = min(totals[cid], math.ceil(checkpoint.next_window * steps[cid]))
        hi = min(totals[cid], math.ceil((checkpoint.next_window + 1) * steps[cid]))
        count = remote["valid_count"]
        if (acknowledged not in (lo, hi) or count not in (acknowledged, hi)
                or remote["spans"] != ([(0, count)] if count else [])):
            raise ValueError(f"target channel {cid} coverage changed since checkpoint")
        for start in range(0, count, 65536):
            end = min(start + 65536, count)
            position, values = client.read_batch(study_id, cid, ch.data_type, start, end - start)
            expected = sample_array(ch.data_type, source.read_channel(cid, start, end))
            if position != start or len(expected) != end - start or values.tobytes() != expected.tobytes():
                raise ValueError(f"target channel {cid} differs from source at block {start}")
        # The server can have committed the next window before the connection broke.
        checkpoint.next_indices[str(cid)] = count
    if client.transfer_token(study_id) != study["transfer_token"]:
        raise ValueError("target changed during resume verification")
