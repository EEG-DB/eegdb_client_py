"""Integrity checks, disk accounting and job controls for an open data source."""

from __future__ import annotations

import os
import stat
from collections import Counter
from pathlib import Path


def directory_usage(root: Path) -> dict:
    """Count regular files by component without following links or junctions."""
    dirs = [(root, "other")]
    counts = Counter()
    sizes = Counter()
    skipped = 0
    while dirs:
        current, component = dirs.pop()
        with os.scandir(current) as entries:
            for item in entries:
                if item.name == ".eegdb-client.lock":
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except FileNotFoundError:
                    # WAL segments or SQLite temporary files can disappear while counting.
                    skipped += 1
                    continue
                if (
                    stat.S_ISLNK(info.st_mode)
                    or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                ):
                    skipped += 1
                elif stat.S_ISDIR(info.st_mode):
                    category = item.name if current == root else component
                    dirs.append((Path(item.path), category))
                elif stat.S_ISREG(info.st_mode):
                    counts[component] += 1
                    sizes[component] += info.st_size
    return dict(
        files=sum(counts.values()),
        bytes=sum(sizes.values()),
        skipped=skipped,
        components={key: dict(bytes=sizes[key], files=counts[key]) for key in sorted(counts)},
    )


class Maintenance:
    """Wrap either LocalQueries or EEGDBQueryClient. This object owns no connections."""

    def __init__(self, query):
        self.query = query
        self.local = hasattr(query, "storage")

    def stats(self):
        if not self.local:
            return self.query.stats()
        usage = directory_usage(self.query.client.path)
        usage["studies"] = len(self.query.storage.list_studies() or [])
        return usage

    def check(self, quick=False, cancel_event=None):
        """Return the native report locally or a pollable remote job descriptor."""
        if self.local:
            return self.query.storage.check_integrity(quick=quick, cancel_event=cancel_event)
        return self.query.admin_check(quick=quick, async_job=True)

    def jobs(self):
        if self.local:
            return []
        return self.query.list_jobs().get("jobs") or []

    def job(self, job_id):
        if self.local:
            raise ValueError("Job management requires a server connection.")
        return self.query.get_job(job_id)

    def _current(self, row):
        current = self.job(row["job_id"])
        if any(
            current.get(key) != row.get(key)
            for key in ("job_id", "created_at", "study_id", "type")
        ):
            raise ValueError("Job changed. Refresh the list before continuing.")
        if current.get("status") not in {"pending", "running"}:
            raise ValueError("Job is already finished. Refresh the list.")

    def cancel(self, row):
        self._current(row)
        return self.query.cancel_job(row["job_id"])


def summary(data):
    check = (data.get("result") or {}).get("check")
    if check is None and "ok" in data:
        check = data
    if check is not None:
        label = "Passed" if check["ok"] else "Integrity errors"
        return (
            f"{label}  ·  {check.get('studies', 0)} studies  ·  "
            f"{check.get('verified_checksum_blocks', 0)} checksums verified  ·  "
            f"{check.get('missing_sstables', 0)} missing  ·  {check.get('corrupt_sstables', 0)} corrupt  ·  "
            f"{len(check.get('issues') or [])} issues"
        )
    if "job_id" in data:
        return f"{data['type']}   ·   {data['job_id']}   ·   {data['status']}   {data.get('error', '')}"
    if "bytes" in data:
        return (
            f"{data['studies']} {'study' if data['studies'] == 1 else 'studies'}   ·   "
            f"{data['files']} {'file' if data['files'] == 1 else 'files'}   ·   "
            f"{data['bytes'] / 1024**2:.2f} MiB"
        )
    return "Database statistics"
