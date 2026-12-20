"""Read-only checks for duplicate source files and exact signal recordings."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Iterable

from .query_client import EEGDBQueryClient

from .transport.research import EEGDBTCPClient, metadata


def _groups(rows: list[dict[str, Any]], field: str) -> list[dict[str, Any]]:
    by_hash = defaultdict(list)
    for row in rows:
        digest = row.get(field)
        if digest and (field != "signal_sha256" or row["samples"] > 0):
            by_hash[digest].append(row["study_id"])
    return [
        {"sha256": digest, "study_ids": sorted(ids)}
        for digest, ids in sorted(by_hash.items())
        if len(ids) > 1
    ]


def check_duplicates(
    client: EEGDBQueryClient | EEGDBTCPClient,
    study_ids: Iterable[str] | None = None,
    *,
    mode: str = "both",
    batch_size: int = 8,
) -> dict[str, Any]:
    """Compare studies in the client's database, including across batches.

    Omit study_ids to list the current database. Use mode="file" for metadata
    only. Modes "signal" and "both" read the visible signal on the server.
    Each batch is checked for concurrent changes independently.
    """
    if mode not in ("file", "signal", "both"):
        raise ValueError("mode must be file, signal or both")
    if type(batch_size) is not int or not 1 <= batch_size <= 32:
        raise ValueError("batch_size must be an integer from 1 to 32")
    if study_ids is None:
        studies = client.list_studies()
        study_ids = [s["study_id"] for s in studies] if isinstance(client, EEGDBTCPClient) else studies["study_ids"] or []
    if isinstance(study_ids, str):
        raise ValueError("pass an iterable of study IDs, not a single string")
    ids = list(study_ids)
    if any(not isinstance(sid, str) or not sid.strip() for sid in ids) or len(set(ids)) != len(ids):
        raise ValueError("study IDs must be non-empty and distinct")

    rows = []
    version = None
    for start in range(0, len(ids), batch_size):
        batch = ids[start:start + batch_size]
        if isinstance(client, EEGDBTCPClient):
            report = metadata(client.duplicates(batch, mode))
        else:
            report = client._request(
                "POST", "/api/v1/duplicates/check", body={"study_ids": batch, "mode": mode}
            )
        if report["mode"] != mode or [fp["study_id"] for fp in report["fingerprints"]] != batch:
            raise ValueError("duplicate check response differs from the request")
        if version is not None and version != report["fingerprint_version"]:
            raise ValueError("fingerprint version changed between batches")
        version = report["fingerprint_version"]
        rows.extend(report["fingerprints"])
    return {
        "fingerprint_version": version,
        "mode": mode,
        "fingerprints": rows,
        "file_duplicates": _groups(rows, "source_sha256"),
        "signal_duplicates": _groups(rows, "signal_sha256"),
    }
