from datetime import datetime, timezone

import numpy as np
import pyedflib

from eegdb_client.readers.edf_reader import read_edf
from eegdb_client.upload.pipeline import upload_source_file


def test_edf_annotation_origin_and_digital_samples(tmp_path):
    path = str(tmp_path / "test.edf")
    start = datetime(2025, 1, 2, 3, 4, 5)
    with pyedflib.EdfWriter(path, 1, file_type=pyedflib.FILETYPE_EDFPLUS) as writer:
        writer.setStartdatetime(start)
        writer.setSamplefrequency(0, 10)
        writer.writeSamples([np.arange(10, dtype=np.int32)], digital=True)
        writer.writeAnnotation(0.2, 0.1, "S1")

    class Recorder:
        def create_study(self, *args, **options):
            self.origin = options["record_start_unix_us"]
            return "s"

        def write_batch(self, study, channel, kind, index, samples):
            np.testing.assert_array_equal(samples, np.arange(index, index + len(samples)))

        def write_events(self, study, events):
            self.events = events

        def flush_study(self, study):
            pass

    source = read_edf(path)
    assert source.events[0].onset == 200000
    recorder = Recorder()
    upload_source_file(recorder, source, resume=False, batch_seconds=0.2)
    assert recorder.origin == int(start.replace(tzinfo=timezone.utc).timestamp() * 1e6)
    event, = recorder.events
    assert (event.code, event.onset, event.duration) == ("S1", recorder.origin + 200000, 100000)
    with pyedflib.EdfReader(path) as reader:
        assert reader.signals_in_file == 1


def test_fif_calibrates_adc_and_preserves_stimulus(tmp_path):
    import mne
    import pytest
    from eegdb_client.download.writers.fif_writer import write_fif_from_study
    from eegdb_client.models import ChannelDef

    ch = ChannelDef("C", 0, 10, unit="µV", digital_min=-2048, digital_max=2047,
                    physical_min=-100, physical_max=100).to_dict()
    stim = dict(ch, channel_id=1, label="S", type="stim")
    path = str(tmp_path / "test_eeg.fif")
    data = {0: np.array([-2048, 2047]), 1: np.array([0, 7])}
    write_fif_from_study(path, {"channels": [ch, stim]}, data, [])
    with mne.io.read_raw_fif(path, verbose=False) as raw:
        np.testing.assert_allclose(raw.get_data(), [[-1e-4, 1e-4], [0, 7]], rtol=1e-6)
    stim["sample_rate"] = 20
    with pytest.raises(ValueError, match="aligned"):
        write_fif_from_study(path, {"channels": [ch, stim]}, data, [])


def test_fractional_edf_clock_roundtrip(tmp_path):
    from eegdb_client.download.writers.edf_writer import write_edf_from_study
    from eegdb_client.models import ChannelDef, Event

    path = str(tmp_path / "fractional.edf")
    channel = ChannelDef("C", 0, 12.25, physical_min=-100, physical_max=100)
    samples = np.arange(490, dtype=np.int16)
    write_edf_from_study(path, {"channels": [channel.to_dict()]}, {0: samples},
                         [Event(onset=200000, duration=100000, code="S1")])
    with pyedflib.EdfReader(path) as reader:
        assert reader.getSampleFrequency(0) == 12.25
        assert reader.getFileDuration() == 40
        np.testing.assert_array_equal(reader.readSignal(0, digital=True), samples)
        assert reader.readAnnotations()[0].tolist() == [0.2]


def test_exact_record_clocks_and_dense_annotations(tmp_path):
    from eegdb_client.download.writers.edf_writer import write_edf_from_study
    from eegdb_client.models import ChannelDef, Event

    for ext in ("edf", "bdf"):
        for duration, count in [(0.29, 29), (1.001, 1001), (3, 100)]:
            path = str(tmp_path / f"exact.{ext}")
            channel = ChannelDef("C", 0, count / duration, samples_per_record=count)
            start = datetime(2024, 1, 1, 8, 0, 0, 123456)
            study = dict(channels=[channel.to_dict()], record_start_time=start,
                         data_record_dur_sec=duration)
            samples = np.arange(count * 3, dtype=np.int16)
            events = [Event(onset=12345 + i * 10000, duration=23456, code="A" * 90)
                      for i in range(8)]
            write_edf_from_study(path, study, {0: samples}, events, ext)
            source = read_edf(path)
            try:
                assert source.start_time == start
                assert source.data_record_dur_sec == duration
                assert [(e.onset, e.duration, e.code) for e in source.events] == [
                    (e.onset, e.duration, e.code) for e in events]
                np.testing.assert_array_equal(source.read_channel(0, 0, len(samples)), samples)
            finally:
                source.close()


def test_oversized_annotation_rejected(tmp_path):
    import pytest
    from eegdb_client.download.writers.edf_writer import write_edf_from_study
    from eegdb_client.models import ChannelDef, Event

    with pytest.raises(ValueError, match="capacity"):
        write_edf_from_study(str(tmp_path / "a.edf"), {"channels": [ChannelDef("C", 0, 10).to_dict()]},
                             {0: np.arange(10)}, [Event(onset=0, description="长" * 80)])


def test_npz_event_metadata_without_pickle(tmp_path):
    import json
    from eegdb_client.download.writers.npz_writer import write_npz_from_study
    from eegdb_client.models import ChannelDef, Event

    path = tmp_path / "events.npz"
    events = [Event(onset=7, event_id="x", type="marker", source="edf+", trial_id="S1",
                    confidence=0.75, attributes={"标签": "刺激", "duration_unknown": "true"}),
              Event(onset=7, event_id="y")]
    write_npz_from_study(path, {"channels": [ChannelDef("C", 0, 10).to_dict()]},
                         {0: np.arange(10)}, events)
    with np.load(path, allow_pickle=False) as data:
        assert data["event_id"].tolist() == ["x", "y"]
        assert data["event_type"].tolist() == ["marker", ""]
        assert data["event_source"].tolist() == ["edf+", ""]
        assert data["event_trial_id"].tolist() == ["S1", ""]
        assert data["event_confidence"].tolist() == [0.75, 0]
        assert [json.loads(a) for a in data["event_attributes_json"]] == [e.attributes for e in events]


def test_float_voltage_calibration_roundtrip(tmp_path):
    from eegdb_client.download.writers.edf_writer import write_edf_from_study
    from eegdb_client.models import ChannelDef, DT_FLOAT32

    expected_uv = np.array([-6.78, 0, 5.32])
    volts = (expected_uv * 1e-6).astype(np.float32)
    channel = ChannelDef("Cz", 0, 3, data_type=DT_FLOAT32, unit="V",
                         physical_min=float(volts.min()), physical_max=float(volts.max()))
    for ext in ("edf", "bdf"):
        filename = str(tmp_path / f"float.{ext}")
        write_edf_from_study(filename, {"channels": [channel.to_dict()]}, {0: volts}, [], ext)
        with pyedflib.EdfReader(filename) as reader:
            assert reader.getPhysicalDimension(0) == "uV"
            np.testing.assert_allclose(reader.readSignal(0), expected_uv, atol=0.0001)


def test_unrepresentable_float_range_rejected(tmp_path):
    import pytest
    from eegdb_client.download.writers.edf_writer import write_edf_from_study
    from eegdb_client.models import ChannelDef, DT_FLOAT64

    channel = ChannelDef("Cz", 0, 3, data_type=DT_FLOAT64, unit="V",
                         physical_min=-1e10, physical_max=1e10)
    with pytest.raises(ValueError, match="header width"):
        write_edf_from_study(str(tmp_path / "large.edf"), {"channels": [channel.to_dict()]},
                             {0: np.zeros(3)}, [])


def test_download_does_not_publish_bad_edf_readback(tmp_path, monkeypatch):
    import pytest
    from eegdb_client.download.fetcher import download_study
    from eegdb_client.models import ChannelDef, DT_FLOAT32

    channel = ChannelDef("Cz", 0, 3, data_type=DT_FLOAT32, unit="V",
                         physical_min=-1e-5, physical_max=1e-5)
    samples = np.array([-1e-5, 0, 1e-5], dtype=np.float32)

    class Client:
        def get_study(self, study_id):
            return {"channels": [dict(channel.to_dict(), spans=[(0, 3)], valid_count=3)]}

        def read_batch(self, study_id, channel_id, data_type, start, count):
            return start, samples[start:start + count]

        def read_events(self, study_id):
            return []

    monkeypatch.setattr(pyedflib.EdfReader, "readSignal", lambda *args, **kwargs: np.zeros(3))
    target = tmp_path / "export.edf"
    target.write_bytes(b"previous")
    with pytest.raises(OSError, match="quantization"):
        download_study(Client(), "s", str(target))
    assert target.read_bytes() == b"previous"
