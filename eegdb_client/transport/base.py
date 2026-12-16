"""Transport-independent contracts shared by remote and embedded clients."""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, Tuple, Union

import numpy as np

from ..models import DT_FLOAT32, DT_FLOAT64, DT_INT16, DT_INT24, DT_INT64, Event


def numpy_dtype(data_type: int) -> np.dtype:
    """Return the canonical NumPy dtype for an EEGDB data type."""
    try:
        return np.dtype(
            {
                DT_INT16: np.int16,
                DT_INT24: np.int32,
                DT_FLOAT32: np.float32,
                DT_FLOAT64: np.float64,
                DT_INT64: np.int64,
            }[data_type]
        )
    except KeyError as exc:
        raise ValueError(f"unsupported EEGDB data type: {data_type}") from exc


def sample_array(data_type: int, data: Union[np.ndarray, List[Any]]) -> np.ndarray:
    """Validate sample values in their original precision before narrowing."""
    dtype = numpy_dtype(data_type)
    if dtype.kind == "i" and not isinstance(data, np.ndarray):
        # NumPy may promote a mixed list to float64 and round large int64s.
        values = np.asarray(data, dtype=object)
    else:
        values = np.asarray(data)
    if values.ndim != 1:
        raise ValueError("samples must be one-dimensional")
    if dtype.kind == "i" and values.size:
        limit = 1 << (23 if data_type == DT_INT24 else dtype.itemsize * 8 - 1)
        if values.dtype.kind == "O":
            for value in values:
                if (not isinstance(value, (int, float, np.integer, np.floating))
                        or not -limit <= value < limit or int(value) != value):
                    raise ValueError("expected integer samples within the channel range")
        else:
            if values.dtype.kind == "f":
                if not (np.isfinite(values).all() and np.equal(values, np.trunc(values)).all()):
                    raise ValueError("expected finite integer samples")
            elif values.dtype.kind not in "iu":
                raise ValueError("expected integer samples")
            if int(values.min()) < -limit or int(values.max()) >= limit:
                raise ValueError("samples outside the channel range")
    return values.astype(dtype, copy=False)


class TransferClient(Protocol):
    """Operations required by the shared upload and download pipelines."""

    @property
    def is_connected(self) -> bool: ...

    def create_study(
        self,
        name: str,
        channels: List[Dict[str, Any]],
        attrs: Optional[Dict[str, Any]] = None,
        source_file: Optional[Dict[str, Any]] = None,
        acquisition_metadata: Optional[Dict[str, Any]] = None,
        record_start_unix_us: Optional[int] = None,
        data_record_dur_sec: float = 0.0,
    ) -> str: ...

    def get_study(self, study_id: str) -> Dict[str, Any]: ...

    def get_study_for_download(self, study_id: str) -> Dict[str, Any]: ...

    def transfer_token(self, study_id: str) -> str: ...

    def write_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        data: Union[np.ndarray, List[Any]],
    ) -> None: ...

    def read_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        sample_count: int,
    ) -> Tuple[int, np.ndarray]: ...

    def read_events(
        self, study_id: str, filter_json: Optional[Dict[str, Any]] = None
    ) -> List[Event]: ...

    def write_events(self, study_id: str, events: List[Event]) -> None: ...

    def flush_study(self, study_id: str) -> None: ...

