"""Disk-backed download checkpoints scoped to a logical source generation."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path


class DownloadCache:
    """One private folder per queue entry. Stage final exports separately."""

    def __init__(self, directory, study):
        self.root = Path(directory)
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not study.get("transfer_token"):
            raise ValueError("download resume requires a transfer token")
        self.generation = hashlib.sha256(json.dumps(
            [study["study_id"], study["transfer_token"], study["channels"]],
            sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.files = []

    def channel(self, cid):
        if not isinstance(cid, int) or not 0 <= cid <= 65535:
            raise ValueError("invalid channel ID")
        path = self.root / f"{cid}.samples"
        self.files.extend([path, path.with_suffix(".json")])
        return path

    def finish(self):
        for path in self.files:
            path.unlink(missing_ok=True)
        try:
            self.root.rmdir()
        except OSError:
            pass


class Prefix:
    """A torn data write or a different transfer token invalidates the prefix."""

    def __init__(self, path, generation, length, dtype):
        path = Path(path)
        self.path = path.with_suffix(".json")
        self.digest = hashlib.sha256()
        self.generation = generation
        self.count = 0
        if not self.path.exists() or not path.exists() or path.stat().st_size != length * dtype.itemsize:
            return
        state = json.loads(self.path.read_text(encoding="utf8"))
        if state["generation"] != generation:
            return
        count = state["count"]
        if not 0 <= count <= length:
            raise ValueError("invalid saved download length")
        with path.open("rb") as stream:
            left = count * dtype.itemsize
            while left:
                part = stream.read(min(left, 1024 * 1024))
                if not part:
                    raise ValueError("truncated download cache")
                self.digest.update(part)
                left -= len(part)
        if self.digest.hexdigest() == state["digest"]:
            self.count = count
        else:
            self.digest = hashlib.sha256()

    def commit(self, values, count):
        if self.count == count:
            return
        values.flush()
        self.digest.update(memoryview(values[self.count:count]).cast("B"))
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(count=count, digest=self.digest.hexdigest(),
                                        generation=self.generation)), encoding="utf8")
        os.replace(temp, self.path)
        self.count = count
