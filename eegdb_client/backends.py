"""Shared study, signal, event and quality queries for the desktop and SDK."""
from __future__ import annotations

import hashlib
import json
import os
from math import ceil

import numpy as np

from .query_client import EEGDBQueryClient
from .transport.storage_client import EEGDBStorageClient


def source_key(client) -> str:
    """Scope saved client state to one data source without persisting credentials."""
    if isinstance(client, EEGDBStorageClient):
        source = ["local", os.path.normcase(str(client.path))]
    else:
        source = ["tcp", client.host.lower(), client.port, client.database, client.username,
                  client.http_url.rstrip("/")]
    return hashlib.sha256(json.dumps(source).encode()).hexdigest()


def query_for(client):
    """Use the logged-in TCP session's HTTPS credentials, or the open local handle."""
    if isinstance(client, EEGDBStorageClient):
        return LocalQueries(client)
    return EEGDBQueryClient(
        client.http_url or f"https://{client.host}:8080",
        database=client.database, username=client.username, password=client.password,
        access_token=client.access_token, tls_verify=client.tls_verify, ca_file=client.ca_file,
    )


def _physical(ch, values):
    limit = 1 << (23 if ch["data_type"] == 2 else 15)
    lo, hi = ch.get("digital_min", 0), ch.get("digital_max", 0)
    if lo == hi == 0:
        lo, hi = -limit, limit - 1
    a, b = ch.get("physical_min", 0), ch.get("physical_max", 0)
    if hi <= lo or b <= a or not np.isfinite([a, b]).all():
        raise ValueError(f"invalid ADC calibration for {ch['channel_id']}")
    return a + (values.astype(np.float64) - lo) * ((b - a) / (hi - lo))


class SignalQueries:
    """Read only requested spans and reject results crossing a logical write."""

    def __init__(self, client):
        self.client = client

    def get_study(self, study_id):
        return self.client.get_study(study_id)

    def query_channels(self, study_id, channel_ids, *, idx_start=None, idx_end=None,
                       physical=False, references=()):
        ids, refs = list(channel_ids), list(references)
        if not ids or len(set(ids)) != len(ids) or len(set(refs)) != len(refs):
            raise ValueError("select distinct channels and distinct references")
        study = self.client.get_study_for_download(study_id)
        channels = {ch["channel_id"]: ch for ch in study["channels"]}
        required = list(dict.fromkeys(ids + refs))
        if set(required) - channels.keys():
            raise ValueError("unknown channel or reference")
        start = 0 if idx_start is None else idx_start
        end = max(channels[i]["end_index_exclusive"] for i in ids) if idx_end is None else idx_end
        if start < 0 or end < start:
            raise ValueError("invalid sample interval")
        arrays, ranges, kinds = {}, {}, {}
        for cid in required:
            ch = channels[cid]
            kind = ch["data_type"]
            spans, parts = [], []
            for left, right in ch["spans"]:
                lo, hi = max(left, start), min(right, end)
                if lo >= hi:
                    continue
                spans.append({"start": lo, "end": hi})
                for offset in range(lo, hi, 65536):
                    n = min(65536, hi - offset)
                    pos, values = self.client.read_batch(study_id, cid, kind, offset, n)
                    if pos != offset or len(values) != n:
                        raise RuntimeError("incomplete sample read")
                    parts.append(values)
            data = np.concatenate(parts) if parts else np.empty(0)
            label = {1: "int16", 2: "int24", 3: "float32", 4: "float64", 5: "int64"}[kind]
            if (physical or refs) and kind in (1, 2):
                data, label = _physical(ch, data), "physical"
            arrays[cid], ranges[cid], kinds[cid] = data, spans, label
        if self.client.transfer_token(study_id) != study["transfer_token"]:
            raise RuntimeError("study changed during read")
        out = []
        for cid in ids:
            ch, data = channels[cid], arrays[cid]
            if refs:
                for ref in refs:
                    other = channels[ref]
                    if (ranges[cid] != ranges[ref] or ch["sample_rate"] != other["sample_rate"]
                            or ch.get("unit") != other.get("unit")
                            or ch["data_type"] != 1 or other["data_type"] != 1):
                        raise ValueError("references require aligned INT16 channels with matching units")
                data = data - np.mean([arrays[r] for r in refs], axis=0)
                kinds[cid] = "rereferenced"
            out.append(dict(channel_id=cid, samples=data.tolist(), sample_count=len(data),
                            data_type=kinds[cid], unit=ch.get("unit", ""), spans=ranges[cid]))
        return dict(study_id=study_id, channels=out, idx_start=start, idx_end=end,
                    sample_count=sum(ch["sample_count"] for ch in out))

    def query_channel(self, study_id, channel_id, **kwargs):
        return self.query_channels(study_id, [channel_id], **kwargs)["channels"][0]



class TCPQueries(SignalQueries):
    """Read signals and acquisition events over the selected TCP session."""

    def __init__(self, client):
        super().__init__(client)
        self.http = query_for(client)

    def __getattr__(self, name):
        # Quality and maintenance still use the optional HTTPS service.
        return getattr(self.http, name)

    def query_events(self, study_id, *, event_type="", code="", trial_id="", source="",
                     start=None, end=None, channel=None):
        params = dict(type=event_type, code_prefix=code, trial_id=trial_id, source=source,
                      start_us=start, end_us=end, channel_id=channel)
        rows = self.client.read_events(study_id, {k: v for k, v in params.items()
                                                 if v not in ("", None)})
        return {"study_id": study_id, "count": len(rows), "events": [row.to_dict() for row in rows]}


class LocalQueries(SignalQueries):
    @property
    def storage(self):
        return self.client._store()

    def query_events(self, study_id, *, event_type="", code="", trial_id="", source="",
                     start=None, end=None, channel=None):
        params = dict(type=event_type, code_prefix=code, trial_id=trial_id, source=source,
                      start_us=start, end_us=end, channel_id=channel)
        events = self.storage.query_events(study_id, {k: v for k, v in params.items()
                                                   if v not in ("", None)}) or []
        return dict(study_id=study_id, count=len(events), events=events)

    def _quality_filter(self, study_id, *, channel=None, idx_start=None, idx_end=None,
                        start=None, end=None, issue_type="", severity="", source=""):
        if start is not None or end is not None:
            if idx_start is not None or idx_end is not None:
                raise ValueError("use time or index bounds")
            rates = {c["sample_rate"] for c in self.get_study(study_id)["channels"]
                     if channel is None or c["channel_id"] == channel}
            if len(rates) != 1:
                raise ValueError("specify a channel to resolve the sample clock")
            rate = rates.pop()
            idx_start = None if start is None else ceil(start * rate / 1e6)
            idx_end = None if end is None else ceil(end * rate / 1e6)
        args = dict(study_id=study_id, channel_id=channel, start_index=idx_start,
                    end_index=idx_end, type=issue_type, severity=severity, source=source)
        return {k: v for k, v in args.items() if v not in ("", None)}

    def query_quality(self, study_id, **filters):
        data = self.storage.query_quality_overview(self._quality_filter(study_id, **filters))
        return dict(study_id=study_id, annotations=data.get("annotations") or [],
                    summaries=data.get("summaries") or [])

    def quality_score(self, study_id, **filters):
        return self.storage.quality_score(self._quality_filter(study_id, **filters))

    def scan_quality(self, study_id, *, detector_options=None, cancel_event=None):
        return self.storage.scan_quality(study_id, detector_options, cancel_event=cancel_event)

    def add_quality_annotation(self, study_id, annotation):
        return self.storage.add_quality_annotation(dict(annotation, study_id=study_id))

    def update_quality_annotation(self, study_id, annotation_id, annotation):
        return self.storage.update_quality_annotation(dict(annotation, id=annotation_id, study_id=study_id))

    def delete_quality_annotation(self, study_id, annotation_id):
        return self.storage.delete_quality_annotation(study_id, annotation_id)
