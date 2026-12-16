"""Compute coverage-aware QC reports over one database, independent of Qt."""
from __future__ import annotations

import csv
from collections import defaultdict
from math import isfinite

from .backends import query_for


def _verify(client, study):
    if client.transfer_token(study["study_id"]) != study["transfer_token"]:
        raise RuntimeError("Study changed during quality review. Refresh and retry.")


def _unusable(spans, annotations, cid):
    # Union overlaps before intersecting recorded ranges. A gap is never bad data.
    intervals = sorted((a["start_index"], a["end_index"]) for a in annotations
                       if a.get("channel_id") in (None, cid) and a["severity"] == "unusable")
    total = pos = 0
    for start, end in spans:
        cursor = start
        while pos < len(intervals):
            lo, hi = intervals[pos]
            if lo >= end:
                break
            total += max(0, min(end, hi) - max(cursor, lo))
            cursor = max(cursor, hi)
            if hi > end:
                break
            pos += 1
    return total


def quality_report(client, study_ids, *, scan=False, on_progress=None):
    """One row per channel. Scores reflect stored annotations, not a diagnosis."""
    api = query_for(client)
    ids = list(study_ids)
    rows = []
    for i, sid in enumerate(ids):
        if on_progress:
            on_progress(sid, i / len(ids))
        scanned = api.scan_quality(sid) if scan else None
        study = client.get_study_for_download(sid)
        marks = api.query_quality(sid)["annotations"] or []
        for ch in study["channels"]:
            cid, rate = ch["channel_id"], ch["sample_rate"]
            valid = ch["valid_count"]
            bad = _unusable(ch["spans"], marks, cid)
            score = api.quality_score(sid, channel=cid, idx_start=0,
                                      idx_end=ch["end_index_exclusive"]) if valid else {}
            rows.append(dict(study_id=sid, channel_id=cid, label=ch["label"],
                             score=score.get("score"), annotations=score.get("annotation_count", 0),
                             recorded_seconds=valid / rate, unusable_seconds=bad / rate,
                             usable_seconds=(valid - bad) / rate,
                             unusable_percent=100 * bad / valid if valid else None,
                             scan=("INT16 scan" if scanned is not None and ch["data_type"] == 1
                                   else "stored marks only")))
        _verify(client, study)
    return rows


def quality_windows(client, study_id, seconds=10, page=0, columns=40):
    """One page on a common time axis. Results retain each channel's sample bounds."""
    if not (isfinite(seconds) and seconds > 0 and page >= 0 and 1 <= columns <= 100):
        raise ValueError("invalid time window")
    api = query_for(client)
    study = client.get_study_for_download(study_id)
    groups = defaultdict(list)
    for ch in study["channels"]:
        groups[ch["sample_rate"]].append(ch)
    result = []
    for rate, group in groups.items():
        # Fractional sample periods use exact rounded window boundaries rather
        # than accumulating a rounding error at every step.
        bounds = [round((page * columns + j) * seconds * rate) for j in range(columns + 1)]
        if min(b-a for a, b in zip(bounds, bounds[1:])) < 1:
            raise ValueError("increase the window length for low-rate channels")
        width = bounds[1] - bounds[0]
        uniform = all(b-a == width for a, b in zip(bounds, bounds[1:]))
        for offset in range(0, len(group), 64):
            batch = group[offset:offset+64]
            stop = min(bounds[-1], max(ch["end_index_exclusive"] for ch in batch))
            lookup = {}
            if stop > bounds[0] and uniform and hasattr(api, "quality_scores"):
                data = api.quality_scores(study_id, channels=[c["channel_id"] for c in batch],
                                          idx_start=bounds[0], idx_end=stop, range_samples=width)
                lookup = {(s["channel_id"], s.get("start_index", 0)): s
                          for s in data.get("ranges", [])}
            for ch in batch:
                cid = ch["channel_id"]
                for j, (lo, hi) in enumerate(zip(bounds, bounds[1:])):
                    end = min(hi, ch["end_index_exclusive"])
                    count = sum(max(0, min(end, b) - max(lo, a)) for a, b in ch["spans"])
                    if not count:
                        continue
                    score = lookup.get((cid, lo))
                    if not score or score["end_index"] != end:
                        score = api.quality_score(study_id, channel=cid, idx_start=lo, idx_end=end)
                    result.append(dict(column=j, channel_id=cid, start_index=lo, end_index=end,
                                       score=score["score"], recorded=count,
                                       issues=score.get("dominant_issues") or []))
    _verify(client, study)
    return study, result


def save_report(rows, path):
    if not rows:
        raise ValueError("No results to export")
    with open(path, "w", newline="", encoding="utf-8-sig") as output:
        writer = csv.DictWriter(output, list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({key: "'" + value if isinstance(value, str) and
                             value.lstrip().startswith(("=", "+", "-", "@")) else value
                             for key, value in row.items()})
