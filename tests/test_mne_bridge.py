import numpy as np
import pytest
import mne

from eegdb_client.analysis.mne_bridge import save_fif, to_mne_epochs, to_mne_evoked, to_mne_raw
from eegdb_client.analysis.workbench import analyze_epochs


class Query:
    def get_study(self, study_id):
        return dict(
            record_start_unix_us=1700000000000000,
            end_index=1000,
            channels=[dict(channel_id=0, label="Cz", type="EEG", sample_rate=1000, unit="µV")],
        )

    def query_channels(self, *args, idx_start, idx_end, **kwargs):
        return {
            "channels": [
                dict(channel_id=0, unit="µV", samples=np.arange(idx_start, idx_end).tolist())
            ]
        }

    def query_quality(self, *args, **kwargs):
        return {
            "annotations": [
                dict(channel_id=0, type="blink", severity="bad", start_index=90, end_index=150)
            ]
        }

    def query_events(self, study_id):
        return {
            "events": [
                dict(type="stimulus", onset_us=1700000000000000 + t, code="A")
                for t in (200000, 500000)
            ]
        }


@pytest.mark.parametrize("montage", ["standard_1020", "colin27_1020"])
def test_raw_preserves_crop_time_quality_and_scale(tmp_path, montage):
    raw = to_mne_raw(Query(), "s", start=100, end=400, montage=montage)
    assert raw.first_samp == 100 and raw.n_times == 300
    assert raw.get_montage() is not None
    np.testing.assert_allclose(raw.get_data()[0, :2], [0.0001, 0.000101])
    assert list(raw.annotations.description) == ["BAD_blink", "A"]
    assert raw.annotations.ch_names[0] == ("Cz",)
    np.testing.assert_allclose(raw.annotations.duration, [0.05, 0])
    events, _ = mne.events_from_annotations(raw, verbose=False)
    assert events[0, 0] == 200
    target = tmp_path / "s-raw.fif"
    save_fif(raw, target)
    with mne.io.read_raw_fif(target, verbose=False) as restored:
        np.testing.assert_allclose(restored.get_data(), raw.get_data())
        assert restored.first_samp == 100


def test_epochs_and_evoked_roundtrip(tmp_path):
    result = analyze_epochs(Query(), "s", pre_ms=2, post_ms=5)
    ep = to_mne_epochs(result)
    np.testing.assert_equal(ep.events[:, 0], [200, 500])
    assert ep.ch_names == ["Cz"]
    assert ep.metadata.event_code.tolist() == ["A", "A"]
    evoked = to_mne_evoked(result, "A")
    assert evoked.nave == 2 and evoked.comment == "A"
    np.testing.assert_allclose(ep.average().data, evoked.data)
    np.testing.assert_allclose(evoked.data[0, 2], 350e-6)
    save_fif(ep, tmp_path / "s-epo.fif")
    save_fif(evoked, tmp_path / "s-ave.fif")
    assert len(mne.read_epochs(tmp_path / "s-epo.fif", verbose=False)) == 2
    assert mne.read_evokeds(tmp_path / "s-ave.fif", verbose=False)[0].nave == 2


def test_raw_rejects_missing_samples():
    class Partial(Query):
        def query_channels(self, *args, **kwargs):
            return {
                "channels": [
                    dict(
                        channel_id=0, unit="µV", spans=[{"start": 1, "end": 3}], samples=[2.0, 3.0]
                    )
                ]
            }

    with pytest.raises(ValueError, match="contiguous"):
        to_mne_raw(Partial(), "s")
