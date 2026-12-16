from unittest.mock import Mock

import pytest

from eegdb_client.people import PersonRegistry


def test_link_and_review():
    api = Mock()
    registry = PersonRegistry(api)
    registry.link("s1", issuer="test", identifier="001")
    api._request.assert_called_with(
        "POST", "/api/v1/studies/s1/person", body={"issuer": "test", "identifier": "001"}
    )
    with pytest.raises(ValueError):
        registry.link("s1", issuer="test", identifier="001", use_patient_id=True)
    registry.review("a", "b", same_person=False, reason="different")
    api._request.assert_called_with(
        "POST", "/api/v1/persons/distinct",
        body={"person_id": "a", "other_id": "b", "reason": "different"},
    )
    registry.undo_merge("m2")
    api._request.assert_called_with("POST", "/api/v1/persons/merges/m2/undo")
    registry.unlink("s", person_id="p", reason="mistyped")
    api._request.assert_called_with(
        "POST", "/api/v1/studies/s/person/unlink", body={"person_id": "p", "reason": "mistyped"}
    )
