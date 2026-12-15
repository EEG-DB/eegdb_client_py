"""HTTP query helpers for EEGDB analysis and admin APIs."""

from __future__ import annotations

import json
import ssl
from typing import Any, Dict, Iterable, List, Mapping, Optional
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import numpy as np


class EEGDBQueryClient:
    """Small notebook-friendly HTTP client for EEGDB read/query APIs."""

    def __init__(
        self, base_url: str = "https://127.0.0.1:8080",
        *,
        database: str = "default",
        timeout: float = 120,
        username: str = "",
        password: str = "",
        access_token: str = "",
        tls_verify: bool = True,
    ):
        self.base_url = base_url.rstrip("/")
        database = database.strip()
        if not database:
            raise ValueError("database is required")
        self.database = database
        self.api_base = f"/api/v1/databases/{quote(database, safe='')}"
        self.timeout = timeout
        self.username, self.password, self.access_token, self.tls_verify = username, password, access_token, tls_verify

    def login(self) -> str:
        if not self.base_url.startswith("https://"):
            raise ValueError("HTTPS is required for account login")
        data = json.dumps({"username": self.username, "password": self.password}).encode("utf-8")
        req = Request(f"{self.base_url}/api/v1/auth/login", data=data, headers={"Content-Type": "application/json"}, method="POST")
        with self._open(req) as resp:
            self.access_token = json.loads(resp.read().decode("utf-8"))["access_token"]
        return self.access_token

    def list_studies(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/studies")

    def get_study(self, study_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}")

    def search_studies(self, attributes: Mapping[str, Any]) -> Dict[str, Any]:
        filters = {str(key): value for key, value in attributes.items() if value not in (None, "")}
        if not filters:
            raise ValueError("at least one search attribute is required")
        return self._request("GET", "/api/v1/studies/search", params=filters)

    def update_study(
        self,
        study_id: str,
        *,
        name: Optional[str] = None,
        attributes: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        if name is None and attributes is None:
            raise ValueError("name or attributes is required")
        body: Dict[str, Any] = {}
        if name is not None:
            body["name"] = name
        if attributes is not None:
            body["attributes"] = dict(attributes)
        return self._request("PATCH", f"/api/v1/studies/{study_id}", body=body)

    def delete_study(self, study_id: str) -> Dict[str, Any]:
        return self._request("DELETE", f"/api/v1/studies/{study_id}")

    def query_channel(
        self,
        study_id: str,
        channel_id: int,
        *,
        idx_start: Optional[int] = None,
        idx_end: Optional[int] = None,
        start: Optional[int] = None,
        end: Optional[int] = None,
        physical: bool = False,
        include_quality_marks: bool = False,
        quality_filter: str = "",
    ) -> Dict[str, Any]:
        params = {
            "idx_start": idx_start,
            "idx_end": idx_end,
            "start": start,
            "end": end,
            "physical": physical,
            "include_quality_marks": include_quality_marks,
            "quality_filter": quality_filter,
        }
        return self._request("GET", f"/api/v1/studies/{study_id}/channels/{channel_id}/data", params=params)

    def query_channels(
        self,
        study_id: str,
        channel_ids: Iterable[int],
        *,
        idx_start: Optional[int] = None,
        idx_end: Optional[int] = None,
        physical: bool = False,
        references: Iterable[int] = (),
    ) -> Dict[str, Any]:
        return self._request(
            "GET",
            f"/api/v1/studies/{study_id}/channels/data",
            params={
                "ids": list(channel_ids),
                "idx_start": idx_start,
                "idx_end": idx_end,
                "physical": physical,
                "reference": list(references),
            },
        )

    def read_channels_by_index(
        self,
        study_id: str,
        channel_ids: Iterable[int],
        *,
        idx_start: int = 0,
        idx_end: Optional[int] = None,
        physical: bool = False,
        references: Iterable[int] = (),
    ) -> dict[int, np.ndarray]:
        """Read a shared [idx_start, idx_end) in one HTTP request.

        Each array keeps its channel's returned length and sample type. INT24
        uses int32. A shared index span may cover different times at different
        rates. Use query_channels for units and other response metadata.
        """
        ids = list(channel_ids)
        if not ids or len(set(ids)) != len(ids):
            raise ValueError("provide at least one channel ID without duplicates")
        if idx_start < 0 or (idx_end is not None and idx_end <= idx_start):
            raise ValueError("expected 0 <= idx_start < idx_end")
        response = self.query_channels(
            study_id, ids, idx_start=idx_start, idx_end=idx_end,
            physical=physical, references=references,
        )
        channels = response["channels"]
        if not channels:
            return {}
        dtypes = {
            "int16": np.int16, "int24": np.int32, "int64": np.int64,
            "float32": np.float32, "float64": np.float64,
            "physical": np.float64, "rereferenced": np.float64,
        }
        arrays = {}
        for channel in channels:
            channel_id = int(channel["channel_id"])
            dtype = dtypes.get(channel["data_type"])
            if dtype is None or channel_id in arrays:
                raise ValueError(f"invalid batch response for channel {channel_id}")
            values = np.asarray(channel["samples"], dtype=dtype)
            if values.shape != (channel["sample_count"],):
                raise ValueError(f"unexpected sample count for channel {channel_id}")
            spans = channel.get("spans")
            if spans is not None and spans != (
                [{"start": idx_start, "end": idx_start + len(values)}] if len(values) else []
            ):
                raise ValueError("sparse or invalid channel, use query_channels to retain spans")
            arrays[channel_id] = values
        if arrays.keys() != set(ids):
            raise ValueError("response channel IDs differ from requested IDs")
        return {channel_id: arrays[channel_id] for channel_id in ids}

    def query_channel_arrow(
        self,
        study_id: str,
        channel_id: int,
        *,
        idx_start: Optional[int] = None,
        idx_end: Optional[int] = None,
    ) -> bytes:
        return self._request_bytes(
            "GET",
            f"/api/v1/studies/{study_id}/channels/{channel_id}/arrow",
            params={"idx_start": idx_start, "idx_end": idx_end},
            accept="application/vnd.apache.arrow.stream",
        )

    def iter_signal_chunks(self, study_id: str, channel_ids: Iterable[int], **kwargs: Any):
        from .analysis.data import iter_signal_chunks

        return iter_signal_chunks(self, study_id, list(channel_ids), **kwargs)

    def query_events(
        self,
        study_id: str,
        *,
        event_type: str = "",
        code: str = "",
        trial_id: str = "",
        source: str = "",
        start: Optional[int] = None,
        end: Optional[int] = None,
        channel: Optional[int] = None,
    ) -> Dict[str, Any]:
        params = {
            "type": event_type,
            "code": code,
            "trial_id": trial_id,
            "source": source,
            "start": start,
            "end": end,
            "channel": channel,
        }
        return self._request("GET", f"/api/v1/studies/{study_id}/events", params=params)

    def replace_events(
        self, study_id: str, events: Iterable[Mapping[str, Any]]
    ) -> Dict[str, Any]:
        return self._request(
            "PUT",
            f"/api/v1/studies/{study_id}/events",
            body={"events": [dict(event) for event in events]},
        )

    def query_trials(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request(
            "GET", f"/api/v1/studies/{study_id}/trials", params=filters
        )

    def query_quality(
        self,
        study_id: str,
        *,
        channel: Optional[int] = None,
        idx_start: Optional[int] = None,
        idx_end: Optional[int] = None,
        start: Optional[int] = None,
        end: Optional[int] = None,
        issue_type: str = "",
        severity: str = "",
        source: str = "",
    ) -> Dict[str, Any]:
        params = {
            "channel": channel,
            "idx_start": idx_start,
            "idx_end": idx_end,
            "start": start,
            "end": end,
            "type": issue_type,
            "severity": severity,
            "source": source,
        }
        return self._request("GET", f"/api/v1/studies/{study_id}/quality", params=params)

    def quality_score(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}/quality/score", params=filters)

    def quality_scores(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}/quality/scores", params=filters)

    def scan_quality(
        self,
        study_id: str,
        *,
        detector_options: Optional[Mapping[str, Any]] = None,
        async_job: bool = False,
    ) -> Dict[str, Any]:
        params = {"async": async_job}
        return self._request(
            "POST",
            f"/api/v1/studies/{study_id}/quality/scan",
            params=params,
            body=dict(detector_options or {}),
        )

    def add_quality_annotation(
        self, study_id: str, annotation: Mapping[str, Any]
    ) -> Dict[str, Any]:
        return self._request(
            "POST",
            f"/api/v1/studies/{study_id}/quality",
            body=annotation,
        )

    def update_quality_annotation(
        self, study_id: str, annotation_id: int, annotation: Mapping[str, Any]
    ) -> Dict[str, Any]:
        return self._request(
            "PATCH",
            f"/api/v1/studies/{study_id}/quality/{annotation_id}",
            body=annotation,
        )

    def delete_quality_annotation(self, study_id: str, annotation_id: int) -> Dict[str, Any]:
        return self._request(
            "DELETE", f"/api/v1/studies/{study_id}/quality/{annotation_id}"
        )

    def query_epochs(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}/epochs", params=filters)

    def query_erp(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}/erp", params=filters)

    def query_psd(self, study_id: str, **filters: Any) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/studies/{study_id}/psd", params=filters)

    def submit_job(self, job_type: str, **params: Any) -> Dict[str, Any]:
        body = {"type": job_type}
        body.update(params)
        return self._request("POST", "/api/v1/admin/jobs", body=body)

    def list_jobs(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/admin/jobs")

    def get_job(self, job_id: str) -> Dict[str, Any]:
        return self._request("GET", f"/api/v1/admin/jobs/{job_id}")

    def cancel_job(self, job_id: str) -> Dict[str, Any]:
        return self._request("DELETE", f"/api/v1/admin/jobs/{job_id}")

    def admin_check(self, *, quick: bool = False, async_job: bool = False) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/admin/check", params={"quick": quick, "async": async_job})

    def stats(self) -> Dict[str, Any]:
        return self._request("GET", "/api/v1/stats")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        body: Optional[Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        query = encode_params(params or {})
        if not path.startswith("/api/v1/"):
            raise ValueError(f"unexpected API path: {path}")
        # 对外方法使用与服务端文档一致的 /api/v1/... 相对路径；这里统一插入
        # /databases/{database} 作用域，避免每个 API 方法重复拼接和转义。
        url = f"{self.base_url}{self.api_base}{path.removeprefix('/api/v1')}"
        if query:
            url = f"{url}?{query}"
        data = None
        if not self.access_token and self.username and self.password: self.login()
        headers = {"Accept": "application/json"}
        if self.access_token: headers["Authorization"] = f"Bearer {self.access_token}"
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = Request(url, data=data, headers=headers, method=method)
        with self._open(req) as resp:
            payload = resp.read()
        if not payload:
            return {}
        return json.loads(payload.decode("utf-8"))

    def _request_bytes(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Mapping[str, Any]] = None,
        accept: str = "application/octet-stream",
    ) -> bytes:
        query = encode_params(params or {})
        if not path.startswith("/api/v1/"):
            raise ValueError(f"unexpected API path: {path}")
        url = f"{self.base_url}{self.api_base}{path.removeprefix('/api/v1')}"
        if query:
            url = f"{url}?{query}"
        if not self.access_token and self.username and self.password:
            self.login()
        headers = {"Accept": accept}
        if self.access_token:
            headers["Authorization"] = f"Bearer {self.access_token}"
        with self._open(Request(url, headers=headers, method=method)) as resp:
            return resp.read()

    def _ssl_context(self):
        context = ssl.create_default_context()
        if not self.tls_verify: context.check_hostname = False; context.verify_mode = ssl.CERT_NONE
        return context

    def _open(self, request: Request):
        if self.base_url.startswith("https://"):
            return urlopen(request, timeout=self.timeout, context=self._ssl_context())
        return urlopen(request, timeout=self.timeout)


def encode_params(params: Mapping[str, Any]) -> str:
    pairs: List[tuple[str, str]] = []
    for key, value in params.items():
        if value is None or value == "":
            continue
        if isinstance(value, bool):
            value = "true" if value else "false"
        elif isinstance(value, (list, tuple, set)):
            value = join_values(value)
        pairs.append((key, str(value)))
    return urlencode(pairs)


def join_values(values: Iterable[Any]) -> str:
    return ",".join(str(value) for value in values)
