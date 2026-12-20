from __future__ import annotations

import struct
import unittest
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from eegdb_client.protocol.v1 import protocol_pb2 as protocol
from eegdb_client.transport.tcp_client import (
    FRAME_MAGIC,
    PROTOCOL_VERSION,
    EEGDBTCPClient,
    TCPError,
    _crc32c,
    _python_crc32c,
)


class RecordingSocket:
    def __init__(self, incoming: bytes = b"") -> None:
        self.incoming = bytearray(incoming)
        self.written = bytearray()

    def sendall(self, data: bytes) -> None:
        self.written.extend(data)

    def recv(self, size: int) -> bytes:
        if not self.incoming:
            return b""
        result = bytes(self.incoming[:size])
        del self.incoming[:size]
        return result


class ProtobufFrameTests(unittest.TestCase):
    def test_reject_unversioned_compressed_response(self):
        from eegdb_client.codec_local import PAYLOAD_VERSION

        client = EEGDBTCPClient("localhost", 9000)
        response = protocol.Envelope(
            read_compressed_batch_response=protocol.ReadCompressedBatchResponse()
        )
        with patch.object(client, "_exchange", return_value=response) as exchange:
            with self.assertRaisesRegex(TCPError, "payload version"):
                client.read_compressed_batch("s", 0, 1, 0, 1, 0)
            request = exchange.call_args.args[0].read_compressed_batch_request
            self.assertEqual(request.payload_version, PAYLOAD_VERSION)

    def test_study_channel_count_matches_definitions(self):
        study = protocol.Study()
        self.assertEqual(EEGDBTCPClient._study_to_dict(study)["num_channels"], 0)
        study.channels.add(channel_id=2)
        study.channels.add(channel_id=7)
        self.assertEqual(EEGDBTCPClient._study_to_dict(study)["num_channels"], 2)

    def test_update_and_delete_study_messages(self) -> None:
        client = EEGDBTCPClient("localhost", 9000)
        updated = protocol.Study(
            study_id="study-1",
            name="Updated",
            attributes=protocol.StudyAttributes(lab="lab-a"),
        )
        client._exchange = MagicMock(  # type: ignore[method-assign]
            side_effect=[
                protocol.Envelope(
                    update_study_response=protocol.UpdateStudyResponse(study=updated)
                ),
                protocol.Envelope(
                    delete_study_response=protocol.DeleteStudyResponse(study_id="study-1")
                ),
            ]
        )

        result = client.update_study(
            "study-1", name="Updated", attrs={"lab": "lab-a"}
        )
        deleted = client.delete_study("study-1")

        self.assertEqual(result["name"], "Updated")
        self.assertEqual(result["attributes"]["lab"], "lab-a")
        self.assertEqual(deleted, "study-1")
        update_envelope = client._exchange.call_args_list[0].args[0]
        self.assertTrue(update_envelope.update_study_request.HasField("name"))
        self.assertEqual(update_envelope.update_study_request.name, "Updated")
        self.assertEqual(update_envelope.update_study_request.attributes.lab, "lab-a")

    def test_source_metadata_uses_current_protocol_fields(self) -> None:
        metadata = EEGDBTCPClient._source_to_proto(
            {
                "original_name": "recording.edf",
                "source_uri": "file:///recording.edf",
                "format": "edf",
                "sha256": "abc",
                "size_bytes": 123,
                "stored_path": "/server/private/path",
            }
        )

        self.assertEqual(metadata.original_name, "recording.edf")
        self.assertEqual(metadata.format, "edf")
        self.assertEqual(metadata.size_bytes, 123)
        self.assertNotIn("stored_path", metadata.DESCRIPTOR.fields_by_name)

    def test_tls_password_login_and_token_reuse(self):
        client = EEGDBTCPClient("localhost", 8081, username="admin", password="admin-password")
        handshake = protocol.Envelope(handshake_response=protocol.HandshakeResponse(auth_required=True))
        auth = protocol.Envelope(auth_response=protocol.AuthResponse(authenticated=True, access_token="issued"))
        with patch("eegdb_client.transport.tcp_client.socket.create_connection"), patch(
            "eegdb_client.transport.tcp_client.tls_context"
        ) as tls, patch.object(client, "_exchange", side_effect=[handshake, auth, handshake, auth]) as exchange:
            client.connect()
            self.assertEqual(client.access_token, "issued")
            self.assertEqual(exchange.call_args.args[0].auth_request,
                             protocol.AuthRequest(username="admin", password="admin-password"))
            client.connect()
            self.assertEqual(exchange.call_args.args[0].auth_request, protocol.AuthRequest(access_token="issued"))
            self.assertEqual(tls.return_value.wrap_socket.call_count, 2)
            client.close()

    def test_edb_frame_round_trip(self) -> None:
        client = EEGDBTCPClient("localhost", 9000)
        request = protocol.Envelope(
            protocol_version=PROTOCOL_VERSION,
            request_id=42,
            database_id="default",
            heartbeat_request=protocol.HeartbeatRequest(),
        )
        output = RecordingSocket()
        client._sock = output  # type: ignore[assignment]
        client._write_envelope(request)

        wire = bytes(output.written)
        self.assertEqual(wire[:3], FRAME_MAGIC)
        length = struct.unpack("<I", wire[3:7])[0]
        self.assertEqual(len(wire), length + 11)
        self.assertEqual(struct.unpack("<I", wire[-4:])[0], _crc32c(wire[:-4]))

        client._sock = RecordingSocket(wire)  # type: ignore[assignment]
        decoded = client._read_envelope()
        self.assertEqual(decoded.request_id, 42)
        self.assertEqual(decoded.database_id, "default")
        self.assertTrue(decoded.HasField("heartbeat_request"))

    def test_request_adds_database_id(self) -> None:
        client = EEGDBTCPClient("localhost", 9000, database="lab")
        request = client._request(
            protocol.Envelope(heartbeat_request=protocol.HeartbeatRequest())
        )
        self.assertEqual(request.database_id, "lab")

    def test_crc32c_known_vector(self) -> None:
        self.assertEqual(_crc32c(b"123456789"), 0xE3069283)
        for data in (b"", b"123456789", bytes(range(256)) * 257):
            self.assertEqual(_crc32c(data), _python_crc32c(data))

    def test_go_golden_frames_are_byte_identical(self) -> None:
        fixture_path = (
            Path(__file__).resolve().parent
            / "fixtures"
            / "tcp_protobuf_v1_frames.json"
        )
        fixtures = json.loads(fixture_path.read_text(encoding="utf-8"))
        self.assertEqual(fixtures["protocol_version"], PROTOCOL_VERSION)
        client = EEGDBTCPClient("localhost", 9000)

        for item in fixtures["fixtures"]:
            with self.subTest(name=item["name"]):
                envelope_bytes = bytes.fromhex(item["envelope_hex"])
                envelope = protocol.Envelope.FromString(envelope_bytes)
                self.assertEqual(
                    envelope.SerializeToString(deterministic=True), envelope_bytes
                )

                output = RecordingSocket()
                client._sock = output  # type: ignore[assignment]
                client._write_envelope(envelope)
                self.assertEqual(bytes(output.written), bytes.fromhex(item["frame_hex"]))


if __name__ == "__main__":
    unittest.main()


def test_short_event_acknowledgement():
    import pytest
    from eegdb_client.models import Event

    client = EEGDBTCPClient("localhost", 9000)
    client._exchange = lambda _: protocol.Envelope(
        write_events_response=protocol.WriteEventsResponse(written=1)
    )
    with pytest.raises(TCPError, match="acknowledge"):
        client.write_events("s", [Event(1), Event(1)])
