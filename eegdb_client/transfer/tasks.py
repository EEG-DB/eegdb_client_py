"""Source-scoped transfer history, resumable jobs and per-job flow control."""

from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Event

from platformdirs import user_state_path

from ..backends import source_key
from ..download.fetcher import download_study
from ..models import StudyAttrs
from ..readers import load_source_file
from ..transport.tcp_client import EEGDBTCPClient
from ..upload.pipeline import upload_source_file


@dataclass
class Task:
    operation: str
    path: str
    study_id: str = ""
    attrs: dict = field(default_factory=dict)
    fmt: str = "edf"
    local_decode: bool = False
    block_codec: str = "balanced"
    uid: str = field(default_factory=lambda: uuid.uuid4().hex)
    created: int = field(default_factory=time.time_ns)
    state: str = "Queued"
    result: str = ""

    def __post_init__(self):
        if uuid.UUID(self.uid).hex != self.uid:
            raise ValueError("invalid task identifier")
        if self.operation not in ("Upload", "Download") or not Path(self.path).is_absolute():
            raise ValueError("expected a transfer with an absolute file path")
        if self.operation == "Download" and not self.study_id:
            raise ValueError("download requires a study")
        if self.state not in ("Queued", "Running", "Paused", "Cancelled", "Failed", "Done"):
            raise ValueError("unknown task state")
        if not isinstance(self.created, int):
            raise ValueError("invalid task timestamp")
        StudyAttrs(**self.attrs)


class TaskStore:
    """Only persist transfer options, never connection profiles or exception text."""

    def __init__(self, client, root=None):
        base = Path(root) if root else user_state_path("eegdb-client", appauthor=False) / "tasks"
        self.key = source_key(client)
        self.root = base / self.key
        self.errors = []

    def save(self, task):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = self.root / (task.uid + ".json")
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(asdict(task), allow_nan=False), encoding="utf8")
        os.replace(temp, path)

    def load(self):
        tasks = []
        self.errors.clear()
        for path in self.root.glob("*.json"):
            try:
                task = Task(**json.loads(path.read_text(encoding="utf8")))
                if path.stem != task.uid:
                    raise ValueError("task file mismatch")
                if task.state in {"Running", "Queued"}:
                    task.state = "Paused"
                tasks.append(task)
            except (ValueError, TypeError, OSError, AttributeError) as exc:
                self.errors.append(f"{path.name}: {exc}")
        return sorted(tasks, key=lambda t: t.created)

    def forget(self, task):
        if task.state in ("Running", "Queued"):
            raise ValueError("stop the task first")
        # Remove only the client's own checkpoints. Never touch a study or export.
        cache = self.root / task.uid
        if cache.is_dir() and not cache.is_symlink():
            for path in cache.iterdir():
                if path.name in {"upload.json", "upload.json.tmp"} or (
                    path.stem.isdecimal() and path.suffix in {".samples", ".json", ".tmp"}
                ):
                    path.unlink(missing_ok=True)
            cache.rmdir()
        (self.root / (task.uid + ".json")).unlink(missing_ok=True)


class Interrupted(Exception):
    """Cooperative stop at a resumable boundary."""


class ControlledClient:
    def __init__(self, client, stop, mib_per_second):
        self.client = client
        self.stop = stop
        self.rate = mib_per_second * 1024 * 1024
        self.started = time.monotonic()
        self.transferred = 0

    def __getattr__(self, name):
        return getattr(self.client, name)

    def check(self, size=0):
        self.transferred += size
        delay = self.transferred / self.rate - (time.monotonic() - self.started) if self.rate else 0
        if self.stop.is_set() or (delay > 0 and self.stop.wait(delay)):
            raise Interrupted()

    def create_study(self, *args, **kwargs):
        self.check()
        return self.client.create_study(*args, **kwargs)

    def write_batch(self, study, channel, dtype, start, data):
        self.check(data.nbytes)
        self.client.write_batch(study, channel, dtype, start, data)

    def read_batch(self, *args):
        self.check()
        start, values = self.client.read_batch(*args)
        self.check(values.nbytes)
        return start, values

    def read_compressed_batch(self, *args):
        self.check()
        batch = self.client.read_compressed_batch(*args)
        self.check(len(batch[-1]))
        return batch


def _session(client):
    if not isinstance(client, EEGDBTCPClient):
        return nullcontext(client)
    # A separate socket per worker keeps request/reply pairs on the same session.
    return EEGDBTCPClient(
        client.host, client.port, database=client.database, username=client.username,
        password=client.password, access_token=client.access_token,
        http_url=client.http_url, tls_verify=client.tls_verify, ca_file=client.ca_file,
    )


def run_task(client, store, task, stop: Event, rate, on_progress):
    if source_key(client) != store.key:
        raise ValueError("reconnect to the original data source")
    cache = store.root / task.uid
    if stop.is_set():
        raise Interrupted()
    with _session(client) as session:
        proxy = ControlledClient(session, stop, rate)

        def report(message, fraction):
            on_progress(message, fraction)
            if fraction < 1:
                proxy.check()

        if task.operation == "Upload":
            return upload_source_file(
                proxy, load_source_file(task.path), StudyAttrs(**task.attrs),
                on_progress=report, checkpoint_path=cache / "upload.json",
            )
        return download_study(
            proxy, task.study_id, task.path, task.fmt, on_progress=report,
            local_decode=task.local_decode, block_codec=task.block_codec, resume_dir=cache,
            overwrite=False,
        )
