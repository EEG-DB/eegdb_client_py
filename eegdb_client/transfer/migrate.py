"""Resume a study copy by reconciling verified sparse sample coverage."""

from collections import Counter
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from ..models import ChannelDef
from ..transport.base import numpy_dtype


def _json(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, ensure_ascii=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _save(path, record):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as f:
        try:
            f.write(_json(record) + "\n")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            Path(f.name).unlink(missing_ok=True)
            raise
    try:
        os.replace(f.name, path)
    finally:
        Path(f.name).unlink(missing_ok=True)


def _endpoint(client):
    return [str(client.host).lower(), int(client.port), str(client.database)]


def _time_us(stamp):
    if not stamp or str(stamp).startswith("0001-"):
        return None
    instant = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    delta = instant - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86400 + delta.seconds) * 1000000 + delta.microseconds


def recording_origin(study):
    if study.get("record_start_unix_us") is not None:
        return int(study["record_start_unix_us"])
    return _time_us(study.get("record_start_time"))


def _metadata(study, *, tcp):
    # TCP represents file times in milliseconds and uses the EDF extrema
    # instead of the optional embedded scale/offset fields.
    channels = []
    for ch in study["channels"]:
        channel = {k: ch[k] for k in ChannelDef.__dataclass_fields__ if k in ch}
        channel.setdefault("samples_per_record", 0)
        if tcp:
            channel.pop("scale_factor", None)
            channel.pop("offset", None)
        else:
            channel.setdefault("scale_factor", 0)
            channel.setdefault("offset", 0)
        channels.append(channel)
    attrs = {k: v for k, v in (study.get("attributes") or {}).items() if v}
    source = {k: v for k, v in (study.get("source_file") or {}).items() if v}
    for field in ("modified_at", "imported_at"):
        ms = source.pop(field + "_unix_ms", None)
        us = _time_us(source.pop(field, None))
        if us is None and ms:
            us = ms * 1000
        if us is not None:
            if tcp:
                source[field + "_unix_ms"] = us // 1000
            else:
                source[field] = datetime.fromtimestamp(us / 1e6, timezone.utc).isoformat()
    return dict(name=study["name"], channels=channels, attrs=attrs, source_file=source or None,
                acquisition_metadata=study.get("acquisition_metadata"),
                record_start_unix_us=recording_origin(study),
                data_record_dur_sec=study.get("data_record_dur_sec", 0))


def _coverage(study):
    coverage = {}
    for ch in study["channels"]:
        cid = ch["channel_id"]
        end = count = 0
        spans = []
        for lo, hi in ch["spans"]:
            if not end <= lo < hi:
                raise ValueError(f"invalid coverage on channel {cid}")
            if end == lo and spans:
                spans[-1] = (spans[-1][0], hi)
            else:
                spans.append((lo, hi))
            end = hi
            count += hi - lo
        if cid in coverage or count != ch["valid_count"]:
            raise ValueError(f"inconsistent coverage on channel {cid}")
        coverage[cid] = spans
    return coverage


def _ranges(wanted, present):
    """Yield source spans split into already copied and missing runs."""
    i = 0
    for lo, hi in wanted:
        while i < len(present) and present[i][0] < hi:
            a, b = present[i]
            if a < lo or b > hi:
                raise ValueError("target contains unexpected coverage")
            if lo < a:
                yield lo, a, False
            yield a, b, True
            lo = b
            i += 1
        if lo < hi:
            yield lo, hi, False
    if i != len(present):
        raise ValueError("target contains unexpected coverage")


def _samples(client, sid, channel, start, count):
    kind = channel["data_type"]
    pos, values = client.read_batch(sid, channel["channel_id"], kind, start, count)
    if pos != start or values.shape != (count,) or values.dtype != numpy_dtype(kind):
        raise ValueError(f"invalid batch for study {sid} at {start}")
    return values


def _missing(wanted, actual, key):
    seen = Counter(key(row) for row in actual)
    missing = []
    for row in wanted:
        k = key(row)
        if seen[k]:
            seen[k] -= 1
        else:
            missing.append(row)
    if any(seen.values()):
        raise ValueError("unexpected or altered events or quality annotations on target")
    return missing


def _quality(query, sid):
    result = query.query_quality(sid)
    if "annotations" not in result:
        raise ValueError("quality response does not contain annotations")
    return [{k: v for k, v in row.items() if k not in {"id", "study_id", "created_at", "updated_at"}}
            for row in result["annotations"] or []]


def _portable_quality(row, remote):
    # Only detector runs may create auto marks. Future scans should not
    # delete this imported copy. Keep the original provenance in metrics.
    row = dict(row)
    metrics = dict(row.get("metrics") or {})
    if row.get("source") == "auto":
        row["source"] = "imported"
        metrics["eegdb_original_source"] = "auto"
    if remote and not row.get("reviewed_by"):
        # HTTPS assigns its authenticated operator on insert. Distinguish
        # this audit field from a review actually performed on the source.
        metrics["eegdb_original_reviewed_by"] = ""
    if metrics:
        row["metrics"] = metrics
    return row


def _quality_key(row):
    if (row.get("metrics") or {}).get("eegdb_original_reviewed_by") == "":
        row = dict(row)
        row.pop("reviewed_by", None)
    return _json(row)


def _portable_event(event):
    if event.source != "quality_detector":
        return event
    attrs = dict(event.attributes, eegdb_original_source=event.source)
    if "quality_annotation_id" in attrs:
        attrs["original_quality_annotation_id"] = attrs.pop("quality_annotation_id")
    return replace(event, source="imported", attributes=attrs)


def _event_key(event):
    return _json(event.to_dict())


def migrate_study(source, target, study_id: str, manifest, *, on_progress=None):
    """Copy without deleting the source. Reuse the manifest to resume or reverify.

    Requires exclusive use of the target study during the copy. Neither client
    exposes an atomic cross-database commit. A failed copy remains resumable.
    """
    from ..backends import query_for

    path = Path(manifest).expanduser()
    if _endpoint(source) == _endpoint(target):
        raise ValueError("choose a different target database")
    src = source.get_study_for_download(study_id)
    coverage = _coverage(src)
    tcp = bool(target.port)
    meta = _metadata(src, tcp=tcp)
    warnings = []
    if src.get("subject_id") or src.get("patient_id"):
        raise ValueError("source contains subject or patient identifiers unsupported by the target API")
    for field in ("source_file_format", "source_format_warning"):
        if src.get(field):
            custom = dict(meta["attrs"].get("custom") or {})
            key = "eegdb_" + field
            if key in custom and custom[key] != src[field]:
                raise ValueError(f"cannot preserve conflicting {field}")
            custom[key] = src[field]
            meta["attrs"]["custom"] = custom
            warnings.append(f"Preserved {field} as a custom attribute")
    if tcp and not source.port:
        warnings.append("TCP uses channel calibration extrema and millisecond source file timestamps")
    source_query, target_query = query_for(source), query_for(target)
    marks = [_portable_quality(row, tcp) for row in _quality(source_query, study_id)]
    events = [_portable_event(event) for event in source.read_events(study_id)]
    if any("eegdb_original_source" in (r.get("metrics") or {}) for r in marks):
        warnings.append("Automatic detector annotations and mirror events copied as imported")

    if tcp and any(not r.get("reviewed_by") for r in marks):
        warnings.append("Server records the importing operator for marks with no original reviewer")
    schema = _digest([meta, coverage, sorted(map(_json, marks)), sorted(map(_event_key, events))])
    identity = dict(source=_endpoint(source), target=_endpoint(target), source_id=study_id,
                    schema_sha256=schema)
    if path.exists():
        state = json.loads(path.read_text(encoding="utf-8"))
        if any(state.get(k) != v for k, v in identity.items()):
            raise ValueError("manifest does not match source, target or study metadata")
        sid = state["target_id"]
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        if source.transfer_token(study_id) != src["transfer_token"]:
            raise ValueError("source changed during migration")
        sid = target.create_study(**meta)
        state = dict(identity, target_id=sid, status="incomplete", warnings=warnings)
        try:
            _save(path, state)
        except OSError as exc:
            raise OSError(f"could not save manifest for new target study {sid}") from exc

    dst = target.get_study_for_download(sid)
    if _metadata(dst, tcp=tcp) != meta:
        raise ValueError("target study metadata differs from source")
    present = _coverage(dst)
    total = sum(ch["valid_count"] for ch in src["channels"])
    done = 0
    # Check every existing sample before appending anything on a retry.
    missing = []
    for channel in src["channels"]:
        cid = channel["channel_id"]
        for lo, hi, copied in _ranges(coverage[cid], present[cid]):
            if not copied:
                missing.append((channel, lo, hi))
                continue
            for start in range(lo, hi, 65536):
                n = min(65536, hi - start)
                before = _samples(source, study_id, channel, start, n)
                after = _samples(target, sid, channel, start, n)
                if before.tobytes() != after.tobytes():
                    raise ValueError(f"target data differs on channel {cid} at {start}")
                done += n
    pending_marks = _missing(marks, _quality(target_query, sid), _quality_key)
    pending_events = _missing(events, target.read_events(sid), _event_key)
    if state["status"] == "verified" and (missing or pending_events or pending_marks):
        raise ValueError("verified target has changed")
    if target.transfer_token(sid) != dst["transfer_token"]:
        raise ValueError("target changed during resume checks")
    for channel, lo, hi in missing:
        for start in range(lo, hi, 65536):
            n = min(65536, hi - start)
            values = _samples(source, study_id, channel, start, n)
            target.write_batch(sid, channel["channel_id"], channel["data_type"], start, values)
            done += n
            if on_progress:
                on_progress(f"Copied {done}/{total} samples", 0.5 * done / total)
    if missing:
        target.flush_study(sid)
    for row in pending_marks:
        target_query.add_quality_annotation(sid, row)
    if pending_events:
        target.write_events(sid, pending_events)

    dst = target.get_study_for_download(sid)
    if _coverage(dst) != coverage or _metadata(dst, tcp=tcp) != meta:
        raise ValueError("target coverage or metadata changed")
    final_marks = _quality(target_query, sid)
    # The verified audit digest includes server-assigned reviewers too.
    marks_digest = _digest(sorted(map(_json, final_marks)))
    if state.get("target_quality_sha256", marks_digest) != marks_digest:
        raise ValueError("verified target quality annotations changed")
    if (_missing(marks, final_marks, _quality_key)
            or _missing(events, target.read_events(sid), _event_key)):
        raise ValueError("missing events or quality annotations on target")
    checksum = hashlib.sha256(schema.encode())
    verified = 0
    for channel in src["channels"]:
        cid = channel["channel_id"]
        for lo, hi in coverage[cid]:
            for start in range(lo, hi, 65536):
                n = min(65536, hi - start)
                expected = _samples(source, study_id, channel, start, n).tobytes()
                if _samples(target, sid, channel, start, n).tobytes() != expected:
                    raise ValueError(f"verification failed on channel {cid} at {start}")
                checksum.update(expected)
                verified += n
                if on_progress:
                    on_progress(f"Verified {verified}/{total} samples", 0.5 + 0.5 * verified / total)
    if (source.transfer_token(study_id) != src["transfer_token"]
            or target.transfer_token(sid) != dst["transfer_token"]):
        raise ValueError("study changed during migration")
    if state.get("sha256", checksum.hexdigest()) != checksum.hexdigest():
        raise ValueError("content differs from verified manifest")
    state.update(status="verified", samples=total, events=len(events), annotations=len(marks),
                 sha256=checksum.hexdigest(), target_quality_sha256=marks_digest)
    _save(path, state)
    return state
