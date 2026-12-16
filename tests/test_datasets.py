from unittest.mock import Mock

import pytest

from eegdb_client.datasets import Datasets


def test_freeze_projects_ids_only_and_preserves_label_revision():
    client = Mock()
    registry = Datasets(client)
    registry.freeze("test", "v2", [
        "a", {"study_id": "b", "patient_id": "private", "set_id": "marks", "revision": 3}
    ], weights=(2, 0, 1))
    client._request.assert_called_once_with("POST", "/api/v1/datasets", body={
        "name": "test", "version": "v2", "seed": 42, "weights": [2, 0, 1],
        "members": [{"study_id": "a"}, {"study_id": "b", "set_id": "marks", "revision": 3}],
    })
    registry.check("xyz")
    client._request.assert_called_with("GET", "/api/v1/datasets/xyz/check")
    with pytest.raises(ValueError):
        registry.freeze("test", "v3", [{"study_id": "a", "set_id": "marks"}])
    with pytest.raises(TypeError):
        registry.freeze("test", "v3", "single")
    with pytest.raises(ValueError):
        registry.get("..")
