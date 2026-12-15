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
