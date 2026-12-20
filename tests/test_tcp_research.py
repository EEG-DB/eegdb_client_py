"""Run against a fresh, TCP-only EEGDB executable supplied by the test environment."""
import os
import socket
import subprocess
import time
from pathlib import Path

import pytest

from eegdb_client import EEGDBTCPClient
from eegdb_client.models import ChannelDef, DT_INT16
from eegdb_client.transport.tcp_client import TCPError


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def tcp_only(tmp_path):
    binary = os.getenv("EEGDB_TEST_BINARY")
    if not binary:
        pytest.skip("set EEGDB_TEST_BINARY to run against a temporary server")
    port, http = free_port(), free_port()
    while port == http:
        http = free_port()
    config = tmp_path / "config.yaml"
    config.write_text(f"server:\n  tcp_port: {port}\n  http_port: {http}\n  allowed_ips: [127.0.0.1]\n")
    command = [str(Path(binary).resolve()), "--config", str(config)]
    env = dict(os.environ, HOME=str(tmp_path), USERPROFILE=str(tmp_path))
    subprocess.run(command + ["user", "create", "admin", "--password-stdin"], cwd=tmp_path,
                   env=env, input=b"test-password-only\n", check=True)
    proc = subprocess.Popen(command + ["serve"], cwd=tmp_path, env=env)
    try:
        for _ in range(200):
            assert proc.poll() is None
            with socket.socket() as sock:
                if sock.connect_ex(("127.0.0.1", port)) == 0:
                    break
            time.sleep(0.05)
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", http)) != 0
        yield port, str(tmp_path / "data/tls/ca.crt")
    finally:
        proc.terminate()
        proc.wait(timeout=15)


def test_research_without_http(tcp_only):
    port, ca = tcp_only
    with EEGDBTCPClient("127.0.0.1", port, username="admin", password="test-password-only", ca_file=ca) as client:
        assert client.access_token
        metadata = dict(version=1, modalities=["eeg"], first_sample=2**54+1,
                        sensors=[dict(channel_id=0, coil_type=1, coordinate_frame=4,
                                      location=[0.0, None] * 6, bad=False)])
        studies = []
        for i in range(2):
            study = client.create_study(f"s{i}", [ChannelDef("C3", 0, 256).to_dict()], acquisition_metadata=metadata)
            assert client.get_study(study)["acquisition_metadata"] == metadata
            studies.append(study)
            client.write_batch(study, 0, DT_INT16, 0, [1, 2, 3 + i])
            client.flush_study(study)
            person = client.person("LINK", study_id=study, issuer="lab", identifier=f"p{i}")
            assert person.person_id == client.person("LOOKUP", study_id=study).person_id
        report = client.duplicates(studies)
        assert len(report.fingerprints) == 2 and not report.signal_duplicates
        labels = [dict(label="alpha", start_us=0, end_us=10, channel_id=0)]
        v = client.annotation("CREATE", study_id=study, name="example", labels=labels).version
        assert v.labels[0].HasField("channel_id")
        client.annotation("PUBLISH", study_id=study, set_id=v.set_id, revision=v.revision)
        snapshot = client.dataset("FREEZE", name="demo", version="1", seed=2**54+1,
                                  members=[dict(study_id=studies[0]), dict(study_id=study,
                                           set_id=v.set_id, revision=v.revision)]).dataset
        assert snapshot.seed == 2**54+1
        assert client.dataset("CHECK", snapshot_id=snapshot.snapshot_id).check.clear
        assert client.dataset("GET", snapshot_id=snapshot.snapshot_id).dataset == snapshot
        windows = [dict(study_id=s, channels=[0], idx_start=0, idx_end=3) for s in studies]
        live = client.windows(windows)
        assert [w.study_id for w in live.windows] == studies
        assert live.windows[1].channels[0].samples_le == b"\x01\x00\x02\x00\x04\x00"
        assert client.windows(windows, snapshot.snapshot_id).windows == live.windows
        with pytest.raises(TCPError):
            client.windows([dict(windows[0], channels=[65536])])
        from eegdb_client.annotations import Annotations
        from eegdb_client.datasets import Datasets
        from eegdb_client.duplicates import check_duplicates
        from eegdb_client.people import PersonRegistry
        from eegdb_client.windows import read_windows

        assert PersonRegistry(client).studies(person.person_id) == [study]
        assert Annotations(client, study).get(v.set_id)["labels"][0]["channel_id"] == 0
        assert Annotations(client, study).history()[0]["revision"] == 1
        assert len(check_duplicates(client)["fingerprints"]) == 2
        frozen = Datasets(client).get(snapshot.snapshot_id)
        assert frozen["members"][0]["channels"][0]["channel_id"] == 0
        assert Datasets(client).check(snapshot.snapshot_id)["clear"]
        result = read_windows(client, windows, snapshot_id=snapshot.snapshot_id)
        assert result[1].channels[0].samples.tolist() == [1, 2, 4]
        client.delete_study(study)
        with pytest.raises(TCPError):
            client.windows(windows)
        assert client.windows(windows, snapshot.snapshot_id).windows == live.windows
