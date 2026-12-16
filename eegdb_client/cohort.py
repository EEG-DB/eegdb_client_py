"""Search EEGDB catalogs and persist source-specific criteria or fixed membership."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from pathlib import Path
from tempfile import NamedTemporaryFile

from platformdirs import user_data_path

from .backends import query_for, source_key


@dataclass
class CohortFilter:
    text: str = ""
    attributes: dict[str, str] = field(default_factory=dict)
    min_channels: int | None = None
    max_channels: int | None = None
    sample_rate: float | None = None
    min_seconds: float | None = None
    max_seconds: float | None = None
    event_type: str = ""
    event_code: str = ""
    min_score: float | None = None
    max_score: float | None = None

    def __post_init__(self):
        for key in ("channels", "seconds", "score"):
            lo, hi = getattr(self, "min_" + key), getattr(self, "max_" + key)
            for value in [lo, hi]:
                if value is None:
                    continue
                if not math.isfinite(value) or value < 0 or (key == "score" and value > 100):
                    raise ValueError(f"Invalid {key} limit")
                if key == "channels" and not isinstance(value, int):
                    raise ValueError("Channel limits must be integers")
            if lo is not None and hi is not None and lo > hi:
                raise ValueError(f"Minimum {key} exceeds maximum")
        if self.sample_rate is not None and not (
            math.isfinite(self.sample_rate) and self.sample_rate > 0
        ):
            raise ValueError("Sample rate must be positive")
        if self.event_type not in ("", "stimulus", "response", "artifact", "marker"):
            raise ValueError("Unknown event type")
        if not isinstance(self.attributes, dict) or not all(
            isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip()
            for k, v in self.attributes.items()
        ):
            raise ValueError("Attributes must be nonblank key/value pairs")

    def matches(self, study):
        text = self.text.strip().casefold()
        if text and not any(text in str(study.get(k, "")).casefold() for k in ("study_id", "name")):
            return False
        attrs = study.get("attributes") or {}
        for k, v in self.attributes.items():
            value = (
                (attrs.get("custom") or {}).get(k[7:]) if k.startswith("custom.") else attrs.get(k)
            )
            if value is None or str(value).casefold() != v.casefold():
                return False
        channels = study["channels"]
        if not _between(len(channels), self.min_channels, self.max_channels):
            return False
        return self.sample_rate is None or any(
            math.isclose(float(ch["sample_rate"]), self.sample_rate) for ch in channels
        )


def _between(value, lo, hi):
    return (lo is None or value >= lo) and (hi is None or value <= hi)


def common_seconds(channels):
    """Intersect recorded spans on exact channel clocks, without counting gaps."""
    if not channels:
        return 0.0
    spans = []
    rates = []
    for ch in channels:
        rate = Fraction(str(ch["sample_rate"]))
        if rate <= 0:
            raise ValueError("Invalid coverage sample rate")
        rates.append(rate)
        it = iter(ch["spans"])
        spans.append(it)

    # Advance all channels that end at the earliest boundary.
    def take(i):
        left, right = next(spans[i])
        return (left / rates[i], right / rates[i])

    current = []
    seconds = Fraction(0)
    try:
        for i in range(len(channels)):
            current.append(take(i))
        while True:
            start = max(x[0] for x in current)
            end = min(x[1] for x in current)
            seconds += max(0, end - start)
            for i, (_, right) in enumerate(current):
                if right == end:
                    current[i] = take(i)
    except StopIteration:
        return float(seconds)


def find_studies(client, filters: CohortFilter, *, query=None, on_progress=None):
    """Filter the catalog first. Only request coverage, events and scores when selected.

    Event codes are exact, rate matches any channel, and scores reflect stored marks.
    A read error fails the search instead of silently dropping a study.
    """
    catalog = client.list_studies()
    candidates = [s for s in catalog if filters.matches(s)]
    need_score = filters.min_score is not None or filters.max_score is not None
    need_duration = filters.min_seconds is not None or filters.max_seconds is not None
    if need_score and query is None:
        query = query_for(client)
    out = []
    for i, study in enumerate(candidates):
        sid = study["study_id"]
        if on_progress:
            on_progress(f"{i + 1}/{len(candidates)} · {sid}", i / len(candidates))
        row = dict(study)
        if need_duration:
            details = client.get_study_for_download(sid)
            seconds = common_seconds(details["channels"])
            if not _between(seconds, filters.min_seconds, filters.max_seconds):
                continue
            row["common_seconds"] = seconds
        if filters.event_type or filters.event_code:
            params = {}
            if filters.event_type:
                params["type"] = filters.event_type
            if filters.event_code:
                params["code_prefix"] = filters.event_code
            events = client.read_events(sid, params)
            count = sum(
                1
                for e in events
                if (not filters.event_code or e.code == filters.event_code)
                and (not filters.event_type or e.type == filters.event_type)
            )
            if count == 0:
                continue
            row["matching_events"] = count
        if need_score:
            score = float(query.quality_score(sid)["score"])
            if not _between(score, filters.min_score, filters.max_score):
                continue
            row["quality_score"] = score
        out.append(row)
    return out


class CohortLibrary:
    """Local JSON file per source. Frozen cohorts store IDs, never copy signal data."""

    def __init__(self, client, *, root=None):
        parent = Path(root) if root is not None else user_data_path("eegdb-client", appauthor=False)
        self.client = client
        self.path = parent / "cohorts" / (source_key(client) + ".json")

    def entries(self):
        if not self.path.exists():
            return {}
        entries = json.loads(self.path.read_text(encoding="utf-8"))
        if not isinstance(entries, dict):
            raise ValueError("Invalid cohort library")
        return entries

    def _save(self, name, value):
        name = name.strip()
        if not name:
            raise ValueError("Enter a saved search or cohort name")
        entries = self.entries()
        if value is None:
            del entries[name]
        else:
            entries[name] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile("w", dir=self.path.parent, encoding="utf-8", delete=False) as f:
            tmp = Path(f.name)
        try:
            tmp.write_text(
                json.dumps(entries, ensure_ascii=False, allow_nan=False), encoding="utf-8"
            )
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def save_search(self, name, filters: CohortFilter):
        self._save(name, dict(filters=asdict(filters)))

    def freeze(self, name, study_ids):
        ids = list(dict.fromkeys(study_ids))
        if not ids or not all(isinstance(s, str) and s for s in ids):
            raise ValueError("Select one or more study IDs")
        self._save(name, dict(ids=ids))

    def remove(self, name):
        self._save(name, None)

    def load(self, name, *, query=None, on_progress=None):
        """Return (current metadata, missing IDs) in the original membership order."""
        saved = self.entries()[name]
        if "filters" in saved:
            return find_studies(
                self.client, CohortFilter(**saved["filters"]), query=query, on_progress=on_progress
            ), []
        current = {s["study_id"]: s for s in self.client.list_studies()}
        ids = saved["ids"]
        return [current[i] for i in ids if i in current], [i for i in ids if i not in current]
