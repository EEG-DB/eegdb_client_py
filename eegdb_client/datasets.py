"""Create and audit immutable versions of person-partitioned EEG datasets."""

from __future__ import annotations

from typing import Iterable, Mapping
from urllib.parse import quote

from .query_client import EEGDBQueryClient


def _path(snapshot_id: str) -> str:
    if not snapshot_id.strip() or snapshot_id in {".", ".."}:
        raise ValueError("snapshot_id is required")
    return f"/api/v1/datasets/{quote(snapshot_id, safe='')}"


class Datasets:
    """Publish explicit Study selections or existing Cohort search results."""

    def __init__(self, client: EEGDBQueryClient):
        self.client = client

    def freeze(
        self,
        name: str,
        version: str,
        members: Iterable[str | Mapping],
        *,
        weights=(80, 10, 10),
        seed: int = 42,
    ) -> dict:
        """Select by ID or by study_id, set_id and exact published revision.

        Weights are in train, validation, test order. The server checks person
        assignments and duplicate files/signals before publishing.
        """
        if isinstance(members, (str, bytes, Mapping)):
            raise TypeError("members must be a sequence of study IDs or selections")
        selected = []
        for member in members:
            if isinstance(member, str):
                item = {"study_id": member}
            else:
                item = {k: member[k] for k in ("study_id", "set_id", "revision") if k in member}
            if not item.get("study_id") or ("set_id" in item) != ("revision" in item):
                raise ValueError("each study requires an ID and optionally set_id plus revision")
            selected.append(item)
        return self.client._request(
            "POST", "/api/v1/datasets",
            body=dict(name=name, version=version, members=selected, weights=list(weights), seed=seed),
        )

    def list(self) -> list[dict]:
        return self.client._request("GET", "/api/v1/datasets")

    def get(self, snapshot_id: str) -> dict:
        return self.client._request("GET", _path(snapshot_id))

    def check(self, snapshot_id: str) -> dict:
        """Recheck current person links against the frozen split."""
        return self.client._request("GET", _path(snapshot_id) + "/check")
