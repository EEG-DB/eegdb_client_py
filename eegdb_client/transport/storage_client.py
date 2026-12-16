"""Embedded EEGDB client backed by the optional eegdb-storage package."""

from __future__ import annotations

import os
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Union
from uuid import uuid4

import numpy as np

from ..models import Event
from .base import numpy_dtype, sample_array


class EEGDBStorageClient:
    """Use one local EEGDB storage directory without a server or TCP session.

    A storage directory is process-exclusive. Do not open a directory that is
    already owned by an EEGDB server or another embedded client.
    """

    def __init__(self, path: str | Path, *, library_path: str | Path | None = None):
        self.path = Path(path).expanduser().resolve()
        self.library_path = library_path
        self._storage: Any = None
        # The resolved path identifies the target for resumable uploads.
        self.host = "local"
        self.port = 0
        self.database = str(self.path)

    @property
    def is_connected(self) -> bool:
        return self._storage is not None

    def connect(self) -> None:
        if self._storage is not None:
            return
        try:
            from eegdb_storage import Storage
        except ImportError as exc:
            raise RuntimeError(
                "embedded mode requires eegdb-storage; install eegdb-client[embedded]"
            ) from exc
        # Cooperating desktop/CLI processes must never own one WAL concurrently.
        self.path.mkdir(parents=True, exist_ok=True)
        lock = (self.path / ".eegdb-client.lock").open("a+b")
        try:
            lock.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock.close()
            raise RuntimeError("database is already open or cannot be locked") from exc
        try:
            self._storage = Storage(self.path, library_path=self.library_path)
        except BaseException:
            lock.close()
            raise
        self._lock = lock

    def close(self) -> None:
        storage, self._storage = self._storage, None
        if storage is not None:
            try:
                storage.close()
            finally:
                self._lock.close()

    def __enter__(self) -> "EEGDBStorageClient":
        self.connect()
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _store(self):
        if self._storage is None:
            raise RuntimeError("embedded storage is not open")
        return self._storage

    def create_study(
        self,
        name: str,
        channels: List[Dict[str, Any]],
        attrs: Optional[Dict[str, Any]] = None,
        source_file: Optional[Dict[str, Any]] = None,
        acquisition_metadata: Optional[Dict[str, Any]] = None,
        record_start_unix_us: Optional[int] = None,
        data_record_dur_sec: float = 0.0,
    ) -> str:
        study: Dict[str, Any] = {
            "study_id": uuid4().hex,
            "name": name,
            "channels": channels,
            "attributes": attrs or {},
        }
        study["data_record_dur_sec"] = data_record_dur_sec
        if record_start_unix_us is not None:
            study["record_start_time"] = datetime.fromtimestamp(record_start_unix_us / 1e6, timezone.utc).isoformat()
        if source_file:
            study["source_file"] = source_file
        if acquisition_metadata is not None:
            study["acquisition_metadata"] = acquisition_metadata
        self._store().create_study(study)
        study_id = study["study_id"]
        if acquisition_metadata is not None and not self.get_study(study_id).get("acquisition_metadata"):
            raise RuntimeError(f"storage did not preserve acquisition metadata for Study {study_id}")
        return study_id

    def list_studies(self) -> List[Dict[str, Any]]:
        store = self._store()
        return [
            self._normalize_study(store.get_study(study_id))
            for study_id in store.list_studies()
        ]

    def transfer_token(self, study_id: str) -> str:
        return self._store().transfer_token(study_id)

    def get_study_for_download(self, study_id: str) -> Dict[str, Any]:
        token = self.transfer_token(study_id)
        study = self.get_study(study_id)
        study["transfer_token"] = token
        coverage = self._store().signal_coverage(study_id)
        for channel in study["channels"]:
            ranges = coverage.get(str(channel["channel_id"])) or []
            spans = [(r["start"], r["end"]) for r in ranges]
            channel.update(spans=spans, valid_count=sum(b - a for a, b in spans),
                           start_index=spans[0][0] if spans else 0,
                           end_index_exclusive=spans[-1][1] if spans else 0)
        return study

    def get_study(self, study_id: str) -> Dict[str, Any]:
        return self._normalize_study(self._store().get_study(study_id))

    @staticmethod
    def _normalize_study(study: Dict[str, Any]) -> Dict[str, Any]:
        """Fill presentation fields supplied directly by the TCP protocol."""
        result = dict(study)
        result.setdefault("channels", [])
        result.setdefault("num_channels", len(result["channels"]))
        return result

    def search_studies(self, attrs: Dict[str, str]) -> List[Dict[str, Any]]:
        def matches(study: Dict[str, Any]) -> bool:
            values = study.get("attributes") or {}
            modalities = (study.get("acquisition_metadata") or {}).get("modalities", [])
            return all(
                value in modalities if key == "acquisition_modality"
                else str(values.get(key, "")) == str(value)
                for key, value in attrs.items()
            )

        return [study for study in self.list_studies() if matches(study)]

    def update_study(
        self,
        study_id: str,
        *,
        name: Optional[str] = None,
        attrs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if name is None and attrs is None:
            raise ValueError("name or attrs is required")
        study = self.get_study(study_id)
        if name is not None:
            study["name"] = name
        if attrs is not None:
            study["attributes"] = attrs
        self._store().update_study(study)
        return self.get_study(study_id)

    def delete_study(self, study_id: str) -> str:
        self._store().delete_study(study_id)
        return study_id

    def write_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        data: Union[np.ndarray, List[Any]],
    ) -> None:
        method = {
            0x01: "write_int16",
            0x02: "write_int24",
            0x03: "write_float32",
            0x04: "write_float64",
            0x05: "write_int64",
        }.get(data_type)
        if method is None:
            raise ValueError(f"unsupported EEGDB data type: {data_type}")
        values = sample_array(data_type, data).tolist()
        getattr(self._store(), method)(study_id, channel_id, start_index, values)

    def read_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        sample_count: int,
    ) -> tuple[int, np.ndarray]:
        if sample_count <= 0:
            raise ValueError("sample_count must be positive")
        method = {
            0x01: "read_int16",
            0x02: "read_int24",
            0x03: "read_float32",
            0x04: "read_float64",
            0x05: "read_int64",
        }.get(data_type)
        if method is None:
            raise ValueError(f"unsupported EEGDB data type: {data_type}")
        values = getattr(self._store(), method)(
            study_id, channel_id, start_index, start_index + sample_count
        )
        return start_index, np.asarray(values, dtype=numpy_dtype(data_type))

    def read_compressed_batch(self, *_: Any, **__: Any):
        raise ValueError("compressed transfer is only available with the TCP backend")

    def write_events(self, study_id: str, events: List[Event]) -> None:
        self._store().append_events(study_id, [event.to_dict() for event in events])

    def read_events(
        self, study_id: str, filter_json: Optional[Dict[str, Any]] = None
    ) -> List[Event]:
        events = self._store().query_events(study_id, filter_json)
        return [Event.from_dict(event) for event in events]

    def flush_study(self, study_id: str) -> None:
        self._store().flush(study_id)

