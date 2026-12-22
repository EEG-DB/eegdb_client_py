"""Versioned annotations for one study, using local Storage, TCP or HTTP."""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from .query_client import EEGDBQueryClient

from .transport.storage_client import EEGDBStorageClient
from .transport.research import EEGDBTCPClient, metadata


def _segment(value: str) -> str:
    if not value.strip() or value in {".", ".."}:
        raise ValueError("a valid ID is required")
    return quote(value, safe="")


class Annotations:
    """Versioned local labels or account-owned drafts on an EEGDB server."""

    def __init__(self, client: EEGDBQueryClient | EEGDBTCPClient | EEGDBStorageClient, study_id: str):
        self.client = client
        self.study_id = study_id
        self.study = f"/api/v1/studies/{_segment(study_id)}"
        self.sets = self.study + "/annotation-sets"
        self.tasks = self.study + "/annotation-tasks"

    def _tcp(self, operation, field, **kwargs):
        response = self.client.annotation(operation, study_id=self.study_id, **kwargs)
        return metadata(response)[field]

    def create(self, name, labels, *, layer=None):
        """Create revision 1. Label times are relative to recording start, in µs."""
        extra = {"layer": layer} if layer is not None else {}
        if isinstance(self.client, EEGDBStorageClient):
            return self.client._store().create_annotation_set(self.study_id, name, list(labels), **extra)
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("CREATE", "version", name=name, labels=list(labels), **extra)
        if extra:
            raise ValueError("Annotation layers require Storage or TCP")
        return self.client._request("POST", self.sets, body={"name": name, "labels": list(labels)})

    def history(self, set_id=None):
        """List visible revision metadata, optionally limited to one set."""
        if isinstance(self.client, EEGDBStorageClient):
            return self.client._store().annotation_history(self.study_id, set_id or "")
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("HISTORY", "versions", set_id=set_id)
        return self.client._request("GET", self.sets, params={"set_id": set_id})["versions"]

    def get(self, set_id, revision=None):
        """Omit revision to retrieve the latest visible snapshot."""
        if isinstance(self.client, EEGDBStorageClient):
            return self.client._store().get_annotation_revision(self.study_id, set_id, revision or 0)
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("GET", "version", set_id=set_id, revision=revision)
        return self.client._request(
            "GET", f"{self.sets}/{_segment(set_id)}", params={"revision": revision}
        )

    def revise(self, set_id, base_revision, labels):
        """Save a complete snapshot. A stale base returns HTTP 409."""
        if isinstance(self.client, EEGDBStorageClient):
            return self.client._store().save_annotation_revision(self.study_id, set_id, base_revision, list(labels))
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("REVISE", "version", set_id=set_id, base_revision=base_revision, labels=list(labels))
        return self.client._request(
            "POST",
            f"{self.sets}/{_segment(set_id)}/revisions",
            body={"base_revision": base_revision, "labels": list(labels)},
        )

    def _local_store(self):
        if not isinstance(self.client, EEGDBStorageClient):
            raise ValueError("Working labels are local to Storage")
        return self.client._store()

    def working(self, set_id):
        """Read durable local edits, independent of the last explicit snapshot."""
        return self._local_store().query_annotations(self.study_id, set_id)

    def add_label(self, set_id, label):
        return self._local_store().add_annotation(self.study_id, set_id, label)

    def update_label(self, set_id, label):
        self._local_store().update_annotation(self.study_id, set_id, label)

    def delete_label(self, set_id, label_id):
        self._local_store().delete_annotation(self.study_id, set_id, label_id)

    def save_working(self, set_id, base_revision):
        return self._local_store().save_annotation_revision(self.study_id, set_id, base_revision)

    def restore(self, set_id, base_revision, revision):
        if isinstance(self.client, EEGDBStorageClient):
            return self.client._store().restore_annotation_revision(
                self.study_id, set_id, base_revision, revision)
        return self.revise(set_id, base_revision, self.get(set_id, revision)["labels"])

    def _require_platform(self):
        if isinstance(self.client, EEGDBStorageClient):
            raise ValueError("Publishing and collaborative review require a server")

    def publish(self, set_id, revision):
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("PUBLISH", "version", set_id=set_id, revision=revision)
        return self.client._request(
            "POST", f"{self.sets}/{_segment(set_id)}/publish", body={"revision": revision}
        )

    def create_task(self, name, annotators):
        """The signed-in reviewer assigns at least two other writers."""
        if isinstance(annotators, str):
            raise TypeError("annotators must be a collection of usernames")
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("CREATE_TASK", "task", name=name, annotators=list(annotators))
        return self.client._request(
            "POST", self.tasks, body={"name": name, "annotators": list(annotators)}
        )

    def list_tasks(self):
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("LIST_TASKS", "tasks")
        return self.client._request("GET", self.tasks)["tasks"]

    def get_task(self, task_id):
        """Includes only the submissions visible to the authenticated account."""
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("GET_TASK", "task", task_id=task_id)
        return self.client._request("GET", f"{self.tasks}/{_segment(task_id)}")

    def submit(self, task_id, labels):
        """Submit once as the assigned annotator. An empty list is a valid vote."""
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("SUBMIT", "submission", task_id=task_id, labels=list(labels))
        return self.client._request(
            "POST", f"{self.tasks}/{_segment(task_id)}/submit", body={"labels": list(labels)}
        )

    def review(self, task_id, labels, *, note: str):
        """Record the reviewer's decision after all annotators have submitted."""
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("REVIEW", "task", task_id=task_id, labels=list(labels), note=note)
        return self.client._request(
            "POST",
            f"{self.tasks}/{_segment(task_id)}/review",
            body={"labels": list(labels), "note": note},
        )

    def publish_consensus(self, task_id):
        """Publish only the adjudicated labels, returning the frozen set and revision."""
        self._require_platform()
        if isinstance(self.client, EEGDBTCPClient):
            return self._tcp("PUBLISH_CONSENSUS", "version", task_id=task_id)
        return self.client._request("POST", f"{self.tasks}/{_segment(task_id)}/publish")
