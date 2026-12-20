"""Versioned annotations for one study, using authenticated TCP or HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .query_client import EEGDBQueryClient

from .transport.research import EEGDBTCPClient, metadata


def _segment(value: str) -> str:
    if not value.strip() or value in {".", ".."}:
        raise ValueError("a valid ID is required")
    return quote(value, safe="")


class Annotations:
    """Drafts belong to the signed-in account. Publishing fixes an exact revision."""

    def __init__(self, client: EEGDBQueryClient | EEGDBTCPClient, study_id: str):
        self.client = client
        self.study_id = study_id
        self.study = f"/api/v1/studies/{_segment(study_id)}"
        self.sets = self.study + "/annotation-sets"
        self.tasks = self.study + "/annotation-tasks"

    def _tcp(self, operation, field, **kwargs):
        response = self.client.annotation(operation, study_id=self.study_id, **kwargs)
        return metadata(response)[field]

    def create(self, name, labels):
        """Create revision 1. Label times are relative to recording start, in µs."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("CREATE", "version", name=name, labels=list(labels))
        return self.client._request("POST", self.sets, body={"name": name, "labels": list(labels)})

    def history(self, set_id=None):
        """List visible revision metadata, optionally limited to one set."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("HISTORY", "versions", set_id=set_id)
        return self.client._request("GET", self.sets, params={"set_id": set_id})["versions"]

    def get(self, set_id, revision=None):
        """Omit revision to retrieve the latest visible snapshot."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("GET", "version", set_id=set_id, revision=revision)
        return self.client._request(
            "GET", f"{self.sets}/{_segment(set_id)}", params={"revision": revision}
        )

    def revise(self, set_id, base_revision, labels):
        """Save a complete snapshot. A stale base returns HTTP 409."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("REVISE", "version", set_id=set_id, base_revision=base_revision, labels=list(labels))
        return self.client._request(
            "POST",
            f"{self.sets}/{_segment(set_id)}/revisions",
            body={"base_revision": base_revision, "labels": list(labels)},
        )

    def publish(self, set_id, revision):
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("PUBLISH", "version", set_id=set_id, revision=revision)
        return self.client._request(
            "POST", f"{self.sets}/{_segment(set_id)}/publish", body={"revision": revision}
        )

    def create_task(self, name, annotators):
        """The signed-in reviewer assigns at least two other writers."""
        if isinstance(annotators, str):
            raise TypeError("annotators must be a collection of usernames")
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("CREATE_TASK", "task", name=name, annotators=list(annotators))
        return self.client._request(
            "POST", self.tasks, body={"name": name, "annotators": list(annotators)}
        )

    def list_tasks(self):
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("LIST_TASKS", "tasks")
        return self.client._request("GET", self.tasks)["tasks"]

    def get_task(self, task_id):
        """Includes only the submissions visible to the authenticated account."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("GET_TASK", "task", task_id=task_id)
        return self.client._request("GET", f"{self.tasks}/{_segment(task_id)}")

    def submit(self, task_id, labels):
        """Submit once as the assigned annotator. An empty list is a valid vote."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("SUBMIT", "submission", task_id=task_id, labels=list(labels))
        return self.client._request(
            "POST", f"{self.tasks}/{_segment(task_id)}/submit", body={"labels": list(labels)}
        )

    def review(self, task_id, labels, *, note: str):
        """Record the reviewer's decision after all annotators have submitted."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("REVIEW", "task", task_id=task_id, labels=list(labels), note=note)
        return self.client._request(
            "POST",
            f"{self.tasks}/{_segment(task_id)}/review",
            body={"labels": list(labels), "note": note},
        )

    def publish_consensus(self, task_id):
        """Publish only the adjudicated labels, returning the frozen set and revision."""
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("PUBLISH_CONSENSUS", "version", task_id=task_id)
        return self.client._request("POST", f"{self.tasks}/{_segment(task_id)}/publish")
