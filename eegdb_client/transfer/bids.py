"""Organize studies by BIDS entities and export continuous EEG datasets."""

from contextlib import ExitStack
import csv
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import tempfile

import pyedflib

from ..download.writers.edf_writer import write_edf_from_study
from ..models import DT_INT24, DT_INT64
from .migrate import _coverage, recording_origin
from .selection import read_arrays


def entities(study):
    attrs = study.get("attributes") or {}
    custom = attrs.get("custom") or {}
    return dict(dataset=custom.get("bids_dataset", ""), subject=custom.get("bids_sub", ""),
                session=custom.get("bids_ses", attrs.get("session", "")),
                task=custom.get("bids_task", attrs.get("paradigm", "")),
                run=custom.get("bids_run", ""), acquisition=custom.get("bids_acq", ""))


def _prefix(row):
    for key in ("subject", "task", "session", "acquisition", "run"):
        value = row[key]
        if not value and key not in ("subject", "task"):
            continue
        if not re.fullmatch(r"[0-9]+" if key == "run" else r"[A-Za-z0-9]+", value):
            raise ValueError(f"invalid BIDS {key} label {value!r}")
    subject = f"sub-{row['subject']}"
    parts = [subject]
    if row["session"]:
        parts.append("ses-" + row["session"])
    directory = Path(*parts) / "eeg"
    parts.append("task-" + row["task"])
    if row["acquisition"]:
        parts.append("acq-" + row["acquisition"])
    if row["run"]:
        parts.append("run-" + row["run"])
    return directory / "_".join(parts)


def list_bids(client, dataset=None):
    """Include unassigned studies when no dataset filter is given."""
    items = []
    for study in client.list_studies():
        row = entities(study)
        if dataset is None or row["dataset"] == dataset:
            items.append(dict(study_id=study["study_id"], name=study.get("name", ""), **row))
    return sorted(items, key=lambda r: (r["dataset"], r["subject"], r["session"],
                                         r["task"], r["run"], r["study_id"]))


def assign_bids(client, study_id, *, dataset, subject, task, session="", acquisition="", run=""):
    """Set export entities without replacing experimental attributes."""
    if not dataset.strip():
        raise ValueError("dataset name is required")
    row = dict(dataset=dataset.strip(), subject=subject, task=task, session=session,
               acquisition=acquisition, run=run)
    prefix = _prefix(row)
    for other in list_bids(client, row["dataset"]):
        if other["study_id"] != study_id and str(_prefix(other)).casefold() == str(prefix).casefold():
            raise ValueError(f"BIDS recording already assigned to study {other['study_id']}")
    existing = client.get_study(study_id)
    attrs = dict(existing.get("attributes") or {})
    custom = dict(attrs.get("custom") or {})
    custom.update(bids_dataset=row["dataset"], bids_sub=subject, bids_task=task,
                  bids_ses=session, bids_run=run, bids_acq=acquisition)
    attrs["custom"] = custom
    client.update_study(study_id, attrs=attrs)
    if entities(client.get_study(study_id)) != row:
        raise RuntimeError("backend did not preserve BIDS entities")
    return row


def _json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + "\n",
                    encoding="utf-8")


def _tsv(path, header, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(header)
        for row in rows:
            if any(any(c in str(value) for c in "\t\r\n") for value in row):
                raise ValueError(f"invalid control character in {path.name}")
            writer.writerow(row)


def _seconds(us):
    return format(Decimal(us).scaleb(-6), "f")


def _write_events(prefix, events, origin):
    if not events:
        return
    rows = []
    for event in sorted(events, key=lambda event: event.onset):
        extra = event.to_dict()
        del extra["onset_us"], extra["duration_us"]
        duration = "n/a" if event.attributes.get("duration_unknown") else _seconds(event.duration)
        rows.append((_seconds(event.onset - origin), duration, event.code or event.type or "n/a",
                     json.dumps(extra, ensure_ascii=False, sort_keys=True, allow_nan=False)))
    _tsv(Path(str(prefix) + "_events.tsv"), ["onset", "duration", "trial_type", "eegdb_event"], rows)
    _json(Path(str(prefix) + "_events.json"), {
        "trial_type": {"Description": "Event code or type"},
        "eegdb_event": {"Description": "JSON event fields excluding onset and duration"},
    })


def _recording(client, study, prefix, task, reference, line_frequency):
    sid = study["study_id"]
    channels = study["channels"]
    coverage = _coverage(study)
    if not channels or any(coverage[c["channel_id"]] != [(0, c["valid_count"])] for c in channels):
        raise ValueError(f"{sid} needs continuous, nonempty channels from index zero")
    if any(c["data_type"] == DT_INT64 for c in channels):
        raise ValueError("INT64 channels cannot be preserved in EDF/BDF")
    kinds = [(c.get("type") or "EEG").upper() for c in channels]
    allowed = {"EEG", "EOG", "HEOG", "VEOG", "ECG", "EMG", "MISC", "REF", "RESP", "GSR",
               "PPG", "TEMP", "TRIG", "AUDIO", "EYEGAZE", "PUPIL", "SYSCLOCK"}
    kinds = ["TRIG" if kind == "STIM" else kind for kind in kinds]
    if "EEG" not in kinds or set(kinds) - allowed:
        raise ValueError(f"{sid} requires EEG channels and supported auxiliary types")
    labels = [c["label"] for c in channels]
    if (any(not v or len(v) > 16 or not v.isascii() or v != v.strip() for v in labels)
            or len(set(labels)) != len(labels)):
        raise ValueError("EDF/BDF requires unique channel names of 1–16 ASCII characters")
    fmt = "bdf" if any(ch["data_type"] == DT_INT24 for ch in channels) else "edf"
    raw = Path(str(prefix) + "_eeg." + fmt)
    raw.parent.mkdir(parents=True, exist_ok=True)
    origin = recording_origin(study)
    # Avoid embedding free-form study names or patient codes in the EDF header.
    # Events live in the TSV to avoid EDF annotation length and density limits.
    header = dict(channels=channels, data_record_dur_sec=study.get("data_record_dur_sec"))
    if origin is not None:
        header["record_start_time"] = datetime.fromtimestamp(origin / 1e6, timezone.utc)
    with tempfile.TemporaryDirectory(dir=raw.parent) as temp, ExitStack() as maps:
        arrays = read_arrays(client, sid, channels, Path(temp), maps)
        write_edf_from_study(str(raw), header, arrays, [], file_type=fmt)
    with pyedflib.EdfReader(str(raw)) as reader:
        if reader.getSignalLabels() != labels:
            raise ValueError("channel labels changed during export")
        channel_rows = [(label, kinds[i], reader.getPhysicalDimension(i) or "n/a",
                         reader.getSampleFrequency(i)) for i, label in enumerate(labels)]
        duration = reader.getFileDuration()
    _tsv(Path(str(prefix) + "_channels.tsv"),
         ["name", "type", "units", "sampling_frequency"], channel_rows)
    custom = (study.get("attributes") or {}).get("custom") or {}
    _json(Path(str(prefix) + "_eeg.json"), dict(
        TaskName=task, EEGReference=reference or custom.get("bids_reference") or "n/a",
        SamplingFrequency=channel_rows[kinds.index("EEG")][3],
        PowerLineFrequency=line_frequency or "n/a", SoftwareFilters="n/a", RecordingType="continuous",
        RecordingDuration=duration, EEGChannelCount=kinds.count("EEG"),
    ))
    _write_events(prefix, client.read_events(sid), origin or 0)


def export_bids(client, study_ids, directory, *, name, reference="", line_frequency=None,
                on_progress=None):
    """Publish a new EEG-only BIDS dataset after every recording passes validation."""
    if not name.strip() or line_frequency not in (None, 50, 60):
        raise ValueError("specify a dataset name and optional 50 or 60 Hz line frequency")
    root = Path(directory).expanduser()
    if root.exists():
        raise FileExistsError("choose a new output directory for the dataset")
    plans, paths, subjects = [], set(), set()
    for sid in study_ids:
        study = client.get_study_for_download(sid)
        row = entities(study)
        prefix = _prefix(row)
        if str(prefix).casefold() in paths:
            raise ValueError(f"BIDS path collision for {sid}: {prefix}")
        paths.add(str(prefix).casefold())
        subjects.add(row["subject"])
        plans.append((study, row, prefix))
    if not plans:
        raise ValueError("select at least one recording")
    if len({bool(row["session"]) for _, row, _ in plans}) != 1:
        raise ValueError("use session entities consistently across the dataset")
    if len({s.casefold() for s in subjects}) != len(subjects):
        raise ValueError("subject labels must not differ only by case")

    root.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root.parent, prefix=".eegdb-bids-") as temp:
        staged = Path(temp) / "dataset"
        staged.mkdir()
        _json(staged / "dataset_description.json", dict(Name=name.strip(), BIDSVersion="1.9.0",
                                                       DatasetType="raw"))
        _tsv(staged / "participants.tsv", ["participant_id"],
             [("sub-" + subject,) for subject in sorted(subjects)])
        for i, (study, row, prefix) in enumerate(plans, 1):
            _recording(client, study, staged / prefix, row["task"], reference, line_frequency)
            if on_progress:
                on_progress(f"Exported {prefix.name}", i / len(plans))
        for study, _, _ in plans:
            if client.transfer_token(study["study_id"]) != study["transfer_token"]:
                raise RuntimeError("study changed during BIDS export")
        staged.rename(root)
    return str(root)
