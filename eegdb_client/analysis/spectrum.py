"""Welch spectra and time-frequency power on the common channel coverage."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

import numpy as np
import pandas as pd

from .selection import Selection

BANDS = {"delta": (0.5, 4), "theta": (4, 8), "alpha": (8, 13), "beta": (13, 30), "gamma": (30, 45)}


@dataclass
class Spectrum:
    """Power density has shape (channels, windows, bins) in channel units²/Hz."""

    channel_ids: list[int]
    names: list[str]
    units: list[str]
    sample_rate: float
    window_samples: int
    hop_samples: int
    starts: np.ndarray
    frequencies: np.ndarray
    density: np.ndarray
    rejected_windows: int

    @property
    def psd(self):
        return self.density.mean(axis=1)

    @property
    def times(self):
        """Seconds from recording start, aligned to each window midpoint."""
        return (self.starts + self.window_samples / 2) / self.sample_rate

    def band_power(self, bands=None):
        """Sum whole DFT bins in [lo, hi). Relative power uses the full PSD."""
        bands = BANDS if bands is None else bands
        df = self.sample_rate / self.window_samples
        power = self.psd * df
        total = power.sum(axis=1)
        rows = []
        for label, (lo, hi) in bands.items():
            if not 0 <= lo < hi:
                raise ValueError("Invalid frequency band")
            bins = (self.frequencies >= lo) & (self.frequencies < hi)
            if not bins.any() or hi > self.sample_rate / 2:
                continue
            values = power[:, bins].sum(axis=1)
            for i, ch in enumerate(self.channel_ids):
                rows.append(
                    dict(
                        channel_id=ch,
                        channel=self.names[i],
                        band=label,
                        low_hz=lo,
                        high_hz=hi,
                        power=values[i],
                        unit=f"{self.units[i]}²",
                        relative=values[i] / total[i] if total[i] else np.nan,
                    )
                )
        return pd.DataFrame(rows)

    def to_pandas(self):
        """Return one row per channel and frequency bin."""
        return pd.concat(
            [
                pd.DataFrame(
                    dict(
                        channel_id=ch,
                        channel=self.names[i],
                        frequency_hz=self.frequencies,
                        density=values,
                        unit=f"{self.units[i]}²/Hz",
                    )
                )
                for i, (ch, values) in enumerate(zip(self.channel_ids, self.psd))
            ],
            ignore_index=True,
        )


def analyze_spectrum(
    query,
    study_id: str,
    channels: Iterable[int] | None = None,
    *,
    start: int = 0,
    end: int | None = None,
    window_sec: float = 2.0,
    overlap: float = 0.5,
    references: Iterable[int] = (),
) -> Spectrum:
    """Average one-sided periodic Hann periodograms after per-window demeaning.

    Windows restart after any gap, and nonfinite frames are excluded jointly.
    For very long recordings select an explicit interval to bound memory.
    """
    selected = Selection.resolve(query, study_id, channels, start, end)
    if not np.isfinite(window_sec) or window_sec <= 0 or not 0 <= overlap < 1:
        raise ValueError("Choose a positive window and overlap in [0, 1)")
    size = int(np.floor(window_sec * selected.rate + 0.5))
    if size < 3 or size > selected.end - selected.start:
        raise ValueError("The selected interval must fit one window of at least three samples")
    hop = max(1, int(np.floor(size * (1 - overlap) + 0.5)))
    taper = np.hanning(size + 1)[:-1]
    norm = selected.rate * np.dot(taper, taper)
    powers, starts = [], []
    rejected = 0
    for run in selected.runs(query, study_id, references):
        for i in range(0, run.data.shape[1] - size + 1, hop):
            frame = run.data[:, i : i + size]
            if not np.isfinite(frame).all():
                rejected += 1
                continue
            fft = np.fft.rfft((frame - frame.mean(axis=1, keepdims=True)) * taper, axis=1)
            density = np.abs(fft) ** 2 / norm
            density[:, 1 : None if size % 2 else -1] *= 2
            powers.append(density)
            starts.append(run.start_index + i)
            units = run.units
    if not powers:
        raise ValueError("No complete finite windows on common channel coverage")
    return Spectrum(
        selected.ids,
        selected.names,
        units,
        selected.rate,
        size,
        hop,
        np.asarray(starts),
        np.fft.rfftfreq(size, 1 / selected.rate),
        np.stack(powers, axis=1),
        rejected,
    )
