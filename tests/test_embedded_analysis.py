"""Integration across storage, epoch timing, MNE, and cohort selection."""

import os

import numpy as np
import pytest

from eegdb_client.analysis.mne_bridge import to_mne_epochs, to_mne_evoked, to_mne_raw
from eegdb_client.analysis.spectrum import analyze_spectrum
from eegdb_client.analysis.workbench import analyze_epochs
from eegdb_client.backends import query_for
from eegdb_client.cohort import CohortFilter, find_studies
from eegdb_client.models import ChannelDef, Event, DT_INT16
from eegdb_client.transport.storage_client import EEGDBStorageClient


def test_embedded_analysis(tmp_path):
    lib = os.getenv("EEGDB_MEG_TEST_STORAGE_LIB")
    if not lib:
        pytest.skip("requires native storage")
    with EEGDBStorageClient(tmp_path, library_path=lib) as client:
        origin = 1700000000000000
        sid = client.create_study(
            "trial",
            [ChannelDef("Cz", 0, 128).to_dict(), ChannelDef("Fz", 1, 128).to_dict()],
            record_start_unix_us=origin,
        )
        for i in range(2):
            samples = np.round(20 * np.sin(2 * np.pi * 10 * np.arange(1024) / 128)).astype("int16")
            client.write_batch(sid, i, DT_INT16, 0, samples)
        client.write_events(
            sid, [Event(onset=origin + t, code="A", type="stimulus") for t in (2000000, 4000000)]
        )
        client.flush_study(sid)
        query = query_for(client)
        freq = analyze_spectrum(query, sid)
        assert freq.psd.shape == (2, 129)
        np.testing.assert_equal(freq.frequencies[freq.psd.argmax(axis=1)], [10, 10])
        result = analyze_epochs(query, sid)
        assert result.epochs.shape == (2, 2, 128)
        assert to_mne_raw(query, sid).n_times == 1024
        np.testing.assert_equal(to_mne_epochs(result).events[:, 0], [256, 512])
        assert to_mne_evoked(result, "A").nave == 2
        studies = find_studies(client, CohortFilter(min_seconds=7, event_code="A", min_score=90))
        assert [s["study_id"] for s in studies] == [sid]
