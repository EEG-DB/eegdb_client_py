"""Shared physical-sample reads for the local and remote analysis tools."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Iterator

import numpy as np

from .data import SignalChunk, iter_signal_chunks


@dataclass
class Selection:
    study: dict[str, Any]
    channels: list[dict[str, Any]]
    start: int
    end: int
    rate: float

    @property
    def ids(self) -> list[int]:
        return [ch["channel_id"] for ch in self.channels]

    @property
    def names(self) -> list[str]:
        names = [str(ch.get("label") or f"CH{ch['channel_id']}") for ch in self.channels]
        if len(set(names)) != len(names):
            return [f"{name} [{ch}]" for ch, name in zip(self.ids, names)]
        return names

    @classmethod
    def resolve(cls, query, study_id, channels, start, end):
        study = query.get_study(study_id)
        available = {int(ch["channel_id"]): ch for ch in study.get("channels", [])}
        ids = list(available if channels is None else channels)
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("Choose one or more distinct channels")
        if missing := set(ids) - available.keys():
            raise ValueError(f"Unknown channel IDs: {sorted(missing)}")
        selected = [available[i] for i in ids]
        rates = {float(ch["sample_rate"]) for ch in selected}
        rate = float(selected[0]["sample_rate"])
        if not np.isfinite(rate) or rate <= 0 or len(rates) != 1:
            raise ValueError("Select channels with a common positive sample rate")
        if end is None:
            end = int(study.get("end_index") or study.get("num_samples") or 0)
        if not 0 <= start < end:
            raise ValueError("Choose a nonempty sample range with 0 ≤ start < end")
        return cls(study, selected, start, end, rate)

    def runs(self, query, study_id: str, references: Iterable[int] = ()) -> Iterator[SignalChunk]:
        """Join adjacent network chunks but never bridge gaps in any selected channel."""
        parts = []
        units = None
        first = last = self.start
        ids = self.ids
        for chunk in iter_signal_chunks(
            query,
            study_id,
            ids,
            start=self.start,
            end=self.end,
            physical=True,
            references=references,
            chunk_samples=max(1, min(16384, 65536 // len(ids))),
        ):
            current = [unit or ch.get("unit", "") for unit, ch in zip(chunk.units, self.channels)]
            if units is None:
                units = current
            if current != units:
                raise ValueError("Signal units changed during the read")
            if parts and chunk.start_index != last:
                yield SignalChunk(study_id, first, last, ids, np.concatenate(parts, axis=1), units)
                parts = []
            if not parts:
                first = chunk.start_index
            parts.append(chunk.data)
            last = chunk.end_index
        if parts:
            yield SignalChunk(study_id, first, last, ids, np.concatenate(parts, axis=1), units)
