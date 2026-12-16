"""Versioned annotations for one study, using an authenticated EEGDBQueryClient."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .query_client import EEGDBQueryClient


def _segment(value: str) -> str:
    if not value.strip() or value in {".", ".."}:
        raise ValueError("a valid ID is required")
    return quote(value, safe="")


class Annotations:
    """Drafts belong to the signed-in account. Publishing fixes an exact revision."""

    def __init__(self, client: EEGDBQueryClient, study_id: str):
        self.client = client
        self.study = f"/api/v1/studies/{_segment(study_id)}"
        self.sets = self.study + "/annotation-sets"

    def create(self, name, labels):
        """Create revision 1. Label times are relative to recording start, in µs."""
        return self.client._request("POST", self.sets, body={"name": name, "labels": list(labels)})

    def history(self, set_id=None):
        """List visible revision metadata, optionally limited to one set."""
        return self.client._request("GET", self.sets, params={"set_id": set_id})["versions"]

    def get(self, set_id, revision=None):
        """Omit revision to retrieve the latest visible snapshot."""
        return self.client._request(
            "GET", f"{self.sets}/{_segment(set_id)}", params={"revision": revision}
        )

    def revise(self, set_id, base_revision, labels):
        """Save a complete snapshot. A stale base returns HTTP 409."""
        return self.client._request(
            "POST",
            f"{self.sets}/{_segment(set_id)}/revisions",
            body={"base_revision": base_revision, "labels": list(labels)},
        )

    def publish(self, set_id, revision):
        return self.client._request(
            "POST", f"{self.sets}/{_segment(set_id)}/publish", body={"revision": revision}
        )
