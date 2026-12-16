"""Administrative identity linkage. Never put patient identifiers in URL parameters."""

from urllib.parse import quote


def _key(value: str) -> str:
    if not isinstance(value, str) or not value or value in (".", ".."):
        raise ValueError("expected a nonempty registry ID")
    return quote(value, safe="")


class PersonRegistry:
    """Use a database-scoped, authenticated EEGDBQueryClient."""

    def __init__(self, client):
        self.client = client

    def link(self, study_id, *, issuer, identifier=None, use_patient_id=False, match_hint=None):
        if (identifier is not None) == bool(use_patient_id):
            raise ValueError("supply either identifier or use_patient_id=True")
        body = {"issuer": issuer}
        if use_patient_id:
            body["use_patient_id"] = True
        else:
            body["identifier"] = identifier
        if match_hint is not None:
            body["match_hint"] = match_hint
        return self.client._request("POST", f"/api/v1/studies/{_key(study_id)}/person", body=body)

    def lookup(self, study_id):
        return self.client._request("GET", f"/api/v1/studies/{_key(study_id)}/person")

    def unlink(self, study_id, *, person_id: str, reason: str):
        """Correct an erroneous assignment. Re-link with a verified identifier afterwards."""
        return self.client._request(
            "POST", f"/api/v1/studies/{_key(study_id)}/person/unlink",
            body={"person_id": person_id, "reason": reason},
        )

    def studies(self, person_id):
        return self.client._request("GET", f"/api/v1/persons/{_key(person_id)}/studies")

    def review(self, person_id, other_id, *, same_person: bool, reason: str):
        if type(same_person) is not bool:
            raise ValueError("a boolean decision is required")
        action = "merge" if same_person else "distinct"
        return self.client._request(
            "POST", f"/api/v1/persons/{action}",
            body={"person_id": person_id, "other_id": other_id, "reason": reason},
        )

    def history(self, person_id):
        return self.client._request("GET", f"/api/v1/persons/{_key(person_id)}/history")

    def undo_merge(self, merge_id):
        return self.client._request("POST", f"/api/v1/persons/merges/{_key(merge_id)}/undo")
