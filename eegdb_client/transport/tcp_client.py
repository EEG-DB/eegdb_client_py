"""EEGDB Protobuf v1 TCP client using the recoverable EDB frame."""

from __future__ import annotations

import logging
import socket
import struct
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np

from ..codec_local import PAYLOAD_VERSION
from ..tls import tls_context
from ..models import DT_INT16, Event
from ..protocol.v1 import protocol_pb2 as protocol
from .base import numpy_dtype, sample_array

logger = logging.getLogger(__package__)

PROTOCOL_VERSION = 1
FRAME_MAGIC = b"EDB"
MAX_FRAME_SIZE = 64 << 20
MAX_READ_BATCH = 65536
EVENT_PAGE_SIZE = 1024
EVENT_PAGE_BYTES = 4 << 20
CONNECT_TIMEOUT = 10
IO_TIMEOUT = 600


class TCPError(RuntimeError):
    def __init__(self, code: int, message: str, retryable: bool = False):
        super().__init__(f"TCP error {code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable


class EEGDBTCPClient:
    def __init__(
        self,
        host: str,
        port: int,
        *,
        database: str = "default",
        client_name: str = "eegdb-client",
        username: str = "",
        password: str = "",
        access_token: str = "",
        http_url: str = "",
        tls_verify: bool = True,
        ca_file: str | None = None,
    ):
        self.host = host
        self.port = port
        self.database = database.strip()
        if not self.database:
            raise ValueError("database is required")
        self.client_name = client_name
        self.username = username
        self.password = password
        self.access_token = access_token
        self.http_url = http_url.rstrip("/")
        self.tls_verify = tls_verify
        self.ca_file = ca_file
        self._sock: Optional[socket.socket] = None
        self._next_request_id = 1

    @property
    def is_connected(self) -> bool:
        return self._sock is not None

    def connect(self) -> None:
        """建立 TLS TCP 会话，按需通过 Protobuf 登录或复用令牌。"""
        self._connect(catalog_only=False)

    def for_database(self, name: str) -> EEGDBTCPClient:
        """Open a separate socket with the same TLS policy and account."""
        return EEGDBTCPClient(
            self.host, self.port, database=name, client_name=self.client_name,
            username=self.username, password="" if self.access_token else self.password,
            access_token=self.access_token, http_url=self.http_url,
            tls_verify=self.tls_verify, ca_file=self.ca_file,
        )

    def list_databases(self) -> list[str]:
        """Authenticate without opening default or disturbing an existing session."""
        probe = self.for_database(self.database)
        probe.database = ""
        try:
            names = probe._connect(catalog_only=True)
            self.access_token = probe.access_token
            return names
        finally:
            if probe._sock is not None:
                probe._sock.close()
                probe._sock = None

    def _connect(self, *, catalog_only: bool) -> list[str]:
        logger.info(
            "connecting to EEGDB host=%s port=%s database=%s",
            self.host,
            self.port,
            self.database,
        )
        self.close()
        context = tls_context(self.host, self.port, self.tls_verify, self.ca_file)
        raw_sock = socket.create_connection((self.host, self.port), timeout=CONNECT_TIMEOUT)
        sock = context.wrap_socket(raw_sock, server_hostname=self.host)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(IO_TIMEOUT)
        self._sock = sock
        try:
            response = self._exchange(
                protocol.Envelope(
                    handshake_request=protocol.HandshakeRequest(client_name=self.client_name, catalog_only=catalog_only)
                )
            )
            if not response.HasField("handshake_response"):
                raise TCPError(0, f"expected handshake_response, got {response.WhichOneof('body')}")
            handshake = response.handshake_response
            names = handshake.databases
            if handshake.auth_required:
                if self.access_token:
                    credentials = protocol.AuthRequest(access_token=self.access_token)
                elif self.username and self.password:
                    credentials = protocol.AuthRequest(username=self.username, password=self.password)
                else:
                    raise TCPError(0, "server requires an access token or username and password")
                auth = self._exchange(protocol.Envelope(auth_request=credentials))
                if not auth.HasField("auth_response") or not auth.auth_response.authenticated:
                    raise TCPError(0, "authentication failed")
                names = auth.auth_response.databases
                if auth.auth_response.access_token:
                    self.access_token = auth.auth_response.access_token
            logger.info(
                "connected to EEGDB host=%s port=%s database=%s auth_required=%s",
                self.host,
                self.port,
                self.database,
                handshake.auth_required,
            )
            return list(names)
        except Exception:
            logger.exception(
                "connection failed host=%s port=%s database=%s",
                self.host,
                self.port,
                self.database,
            )
            self.close()
            raise

    def close(self) -> None:
        sock = self._sock
        if sock is None:
            return
        try:
            request = self._request(protocol.Envelope(close_request=protocol.CloseRequest()))
            self._write_envelope(request)
        except (OSError, ConnectionError, TCPError):
            pass
        try:
            sock.close()
        except OSError:
            pass
        self._sock = None
        logger.info("connection closed host=%s port=%s", self.host, self.port)

    def __enter__(self) -> "EEGDBTCPClient":
        self.connect()
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def create_study(
        self,
        name: str,
        channels: List[Dict[str, Any]],
        attrs: Optional[Dict[str, Any]] = None,
        source_file: Optional[Dict[str, Any]] = None,
        acquisition_metadata: Optional[Dict[str, Any]] = None,
        record_start_unix_us: Optional[int] = None,
        data_record_dur_sec: float = 0.0,
    ) -> str:
        response = self._exchange(
            protocol.Envelope(
                create_study_request=protocol.CreateStudyRequest(
                    name=name,
                    record_start_unix_us=record_start_unix_us, data_record_dur_sec=data_record_dur_sec,
                    channels=[self._channel_to_proto(channel) for channel in channels],
                    attributes=self._attrs_to_proto(attrs or {}),
                    source_file=self._source_to_proto(source_file) if source_file else None,
                    acquisition_metadata=_acquisition_to_proto(acquisition_metadata),
                )
            )
        )
        if not response.HasField("create_study_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        study = response.create_study_response.study
        if record_start_unix_us is not None and (
                not study.HasField("record_start_unix_us") or study.record_start_unix_us != record_start_unix_us):
            raise TCPError(0, "server did not preserve recording start")
        if acquisition_metadata is not None and not study.HasField("acquisition_metadata"):
            raise TCPError(0, f"server did not preserve acquisition metadata for Study {study.study_id}")
        return study.study_id

    def write_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        data: Union[np.ndarray, List],
    ) -> None:
        arr = sample_array(data_type, data)
        response = self._exchange(
            protocol.Envelope(
                write_batch_request=protocol.WriteBatchRequest(
                    study_id=study_id,
                    channel_id=channel_id,
                    data_type=data_type,
                    start_index=start_index,
                    sample_count=len(arr),
                    samples_le=arr.astype(arr.dtype.newbyteorder("<"), copy=False).tobytes(),
                )
            )
        )
        if not response.HasField("write_batch_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")

        if response.write_batch_response.written != len(arr):
            raise TCPError(0, f"short write for channel {channel_id} at {start_index}")

    def write_events(self, study_id: str, events: List[Event]) -> None:
        batch = []
        size = 0
        for event in events:
            item = self._event_to_proto(event)
            item_size = item.ByteSize() + 6
            if batch and (len(batch) >= EVENT_PAGE_SIZE or size + item_size > EVENT_PAGE_BYTES):
                self._write_event_page(study_id, batch)
                batch = []
                size = 0
            batch.append(item)
            size += item_size
        if batch:
            self._write_event_page(study_id, batch)

    def _write_event_page(self, study_id: str, events: List[protocol.Event]) -> None:
        response = self._exchange(protocol.Envelope(
            write_events_request=protocol.WriteEventsRequest(study_id=study_id, events=events)
        ))
        if not response.HasField("write_events_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        if response.write_events_response.written != len(events):
            raise TCPError(0, "server did not acknowledge all events")

    def flush_study(self, study_id: str) -> None:
        response = self._exchange(
            protocol.Envelope(
                flush_study_request=protocol.FlushStudyRequest(study_id=study_id)
            )
        )
        if not response.HasField("flush_study_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")

    def person(self, operation: str, **fields) -> protocol.PersonResponse:
        request = protocol.PersonRequest(operation=operation, **fields)
        response = self._exchange(protocol.Envelope(person_request=request))
        if not response.HasField("person_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.person_response

    def annotation(self, operation: str, **fields) -> protocol.AnnotationResponse:
        request = protocol.AnnotationRequest(operation=operation, **fields)
        response = self._exchange(protocol.Envelope(annotation_request=request))
        if not response.HasField("annotation_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.annotation_response

    def dataset(self, operation: str, **fields) -> protocol.DatasetResponse:
        request = protocol.DatasetRequest(operation=operation, **fields)
        response = self._exchange(protocol.Envelope(dataset_request=request))
        if not response.HasField("dataset_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.dataset_response

    def duplicates(self, study_ids: list[str], mode: str = "both") -> protocol.DuplicatesResponse:
        request = protocol.DuplicatesRequest(study_ids=study_ids, mode=mode)
        response = self._exchange(protocol.Envelope(duplicates_request=request))
        if not response.HasField("duplicates_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.duplicates_response

    def windows(self, windows: list[dict], snapshot_id: str = "") -> protocol.WindowsResponse:
        request = protocol.WindowsRequest(windows=windows, snapshot_id=snapshot_id)
        response = self._exchange(protocol.Envelope(windows_request=request))
        if not response.HasField("windows_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.windows_response

    def list_studies(self) -> List[Dict[str, Any]]:
        response = self._exchange(
            protocol.Envelope(list_studies_request=protocol.ListStudiesRequest())
        )
        if not response.HasField("list_studies_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return [self._study_to_dict(study) for study in response.list_studies_response.studies]

    def get_study_for_download(self, study_id: str) -> Dict[str, Any]:
        study = self.get_study(study_id, include_coverage=True)
        if any("spans" not in ch for ch in study["channels"]):
            raise TCPError(0, "server did not provide sample coverage")
        return study

    def transfer_token(self, study_id: str) -> str:
        return self.get_study(study_id, include_token=True)["transfer_token"]

    def get_study(self, study_id: str, *, include_coverage: bool = False,
                  include_token: bool = False) -> Dict[str, Any]:
        response = self._exchange(
            protocol.Envelope(
                get_study_request=protocol.GetStudyRequest(
                    study_id=study_id, include_coverage=include_coverage,
                    include_transfer_token=include_token,
                )
            )
        )
        if not response.HasField("get_study_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        details = response.get_study_response
        result = self._study_to_dict(details.study)
        if include_coverage or include_token:
            if not details.transfer_token:
                raise TCPError(0, "missing transfer token")
            result["transfer_token"] = details.transfer_token
        return result

    def search_studies(self, attrs: Dict[str, str]) -> List[Dict[str, Any]]:
        response = self._exchange(
            protocol.Envelope(
                search_studies_request=protocol.SearchStudiesRequest(attributes=attrs)
            )
        )
        if not response.HasField("search_studies_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return [self._study_to_dict(study) for study in response.search_studies_response.studies]

    def update_study(
        self,
        study_id: str,
        *,
        name: Optional[str] = None,
        attrs: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if name is None and attrs is None:
            raise ValueError("name or attrs is required")
        request = protocol.UpdateStudyRequest(study_id=study_id)
        if name is not None:
            request.name = name
        if attrs is not None:
            request.attributes.CopyFrom(self._attrs_to_proto(attrs))
        response = self._exchange(
            protocol.Envelope(update_study_request=request)
        )
        if not response.HasField("update_study_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return self._study_to_dict(response.update_study_response.study)

    def delete_study(self, study_id: str) -> str:
        response = self._exchange(
            protocol.Envelope(
                delete_study_request=protocol.DeleteStudyRequest(study_id=study_id)
            )
        )
        if not response.HasField("delete_study_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        return response.delete_study_response.study_id

    def read_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        sample_count: int,
    ) -> Tuple[int, np.ndarray]:
        self._validate_read_count(sample_count)
        response = self._exchange(
            protocol.Envelope(
                read_batch_request=protocol.ReadBatchRequest(
                    study_id=study_id,
                    channel_id=channel_id,
                    data_type=data_type,
                    start_index=start_index,
                    sample_count=sample_count, indexed=True, end_index_exclusive=start_index + sample_count,
                )
            )
        )
        if not response.HasField("read_batch_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        batch = response.read_batch_response
        _check_page(batch, study_id, channel_id, data_type, start_index, sample_count)
        dtype = np.dtype(numpy_dtype(batch.data_type)).newbyteorder("<")
        if len(batch.samples_le) != batch.sample_count * dtype.itemsize:
            raise TCPError(0, "invalid sample payload length")
        values = np.frombuffer(batch.samples_le, dtype=dtype, count=batch.sample_count).copy()
        return batch.start_index, values

    def read_compressed_batch(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        start_index: int,
        sample_count: int,
        block_codec: int,
    ) -> Tuple[int, int, int, bytes]:
        self._validate_read_count(sample_count)
        if not 0 <= int(block_codec) <= 6:
            raise ValueError(f"block_codec must be 0..6, got {block_codec}")
        response = self._exchange(
            protocol.Envelope(
                read_compressed_batch_request=protocol.ReadCompressedBatchRequest(
                    study_id=study_id,
                    channel_id=channel_id,
                    data_type=data_type,
                    start_index=start_index,
                    sample_count=sample_count, indexed=True, end_index_exclusive=start_index + sample_count,
                    block_codec=int(block_codec) + 1,
                    payload_version=PAYLOAD_VERSION,
                )
            )
        )
        if not response.HasField("read_compressed_batch_response"):
            raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
        batch = response.read_compressed_batch_response
        if batch.payload_version != PAYLOAD_VERSION:
            raise TCPError(0, f"unsupported codec payload version {batch.payload_version}")
        _check_page(batch, study_id, channel_id, data_type, start_index, sample_count)
        return (
            batch.start_index,
            batch.sample_count,
            batch.compression_algorithm,
            bytes(batch.compressed_data),
        )

    def read_events(
        self, study_id: str, filter_json: Optional[Dict[str, Any]] = None
    ) -> List[Event]:
        event_filter = self._event_filter_to_proto(filter_json or {})
        events = []
        token = ""
        while True:
            response = self._exchange(protocol.Envelope(
                read_events_request=protocol.ReadEventsRequest(
                    study_id=study_id, filter=event_filter, page_size=EVENT_PAGE_SIZE,
                    offset=len(events), transfer_token=token,
                )
            ))
            if not response.HasField("read_events_response"):
                raise TCPError(0, f"unexpected response {response.WhichOneof('body')}")
            page = response.read_events_response
            if token and page.transfer_token != token:
                raise TCPError(0, "study changed during event read")
            token = page.transfer_token
            events.extend(self._event_from_proto(item) for item in page.events)
            if not page.next_offset:
                return events
            if not page.events or not token or page.next_offset != len(events):
                raise TCPError(0, "invalid event continuation")

    def read_channel_all(
        self,
        study_id: str,
        channel_id: int,
        data_type: int,
        total_samples: int,
        batch_size: int = 8192,
        *,
        local_decode: bool = False,
        block_codec: int = 4,
        codec: Any = None,
    ) -> np.ndarray:
        chunks: List[np.ndarray] = []
        start = 0
        while start < total_samples:
            count = min(batch_size, total_samples - start)
            if local_decode:
                if codec is None:
                    raise ValueError("local_decode requires a LocalCodec instance")
                _, got, algorithm, compressed = self.read_compressed_batch(
                    study_id, channel_id, data_type, start, count, block_codec
                )
                if got != count:
                    raise TCPError(0, "incomplete channel read")
                chunks.append(codec.decode(data_type, algorithm, got, compressed))
                start += got
            else:
                _, values = self.read_batch(study_id, channel_id, data_type, start, count)
                if len(values) != count:
                    raise TCPError(0, "incomplete channel read")
                chunks.append(values)
                start += len(values)
        if not chunks:
            return np.array([], dtype=numpy_dtype(data_type))
        return np.concatenate(chunks)

    def _exchange(self, envelope: protocol.Envelope) -> protocol.Envelope:
        """发送一个请求并校验响应是否属于同一请求和同一数据库。"""
        request = self._request(envelope)
        logger.debug(
            "TCP request id=%s body=%s database=%s",
            request.request_id,
            request.WhichOneof("body"),
            self.database,
        )
        self._write_envelope(request)
        response = self._read_envelope()
        if response.request_id != request.request_id:
            raise TCPError(
                0,
                f"request_id mismatch: got {response.request_id}, want {request.request_id}",
            )
        if response.database_id != self.database:
            raise TCPError(
                0,
                f"database_id mismatch: got {response.database_id}, want {self.database}",
            )
        if response.HasField("error_response"):
            error = response.error_response
            logger.warning(
                "TCP error response id=%s code=%s retryable=%s message=%s",
                response.request_id,
                error.code,
                error.retryable,
                error.message,
            )
            raise TCPError(error.code, error.message, error.retryable)
        logger.debug(
            "TCP response id=%s body=%s",
            response.request_id,
            response.WhichOneof("body"),
        )
        return response

    def _request(self, envelope: protocol.Envelope) -> protocol.Envelope:
        # Envelope 的公共路由字段集中在这里填充，业务方法只构造 oneof 消息体。
        envelope.protocol_version = PROTOCOL_VERSION
        envelope.request_id = self._next_request_id
        envelope.database_id = self.database
        self._next_request_id += 1
        return envelope

    def _write_envelope(self, envelope: protocol.Envelope) -> None:
        if self._sock is None:
            raise RuntimeError("not connected")
        payload = envelope.SerializeToString(deterministic=True)
        if not payload or len(payload) > MAX_FRAME_SIZE:
            raise TCPError(0, f"invalid envelope length {len(payload)}")
        length = struct.pack("<I", len(payload))
        # CRC 覆盖 magic、长度和 protobuf，服务端可在解析消息前发现传输损坏。
        checksum_input = FRAME_MAGIC + length + payload
        self._sock.sendall(checksum_input + struct.pack("<I", _crc32c(checksum_input)))

    def _read_envelope(self) -> protocol.Envelope:
        if self._sock is None:
            raise RuntimeError("not connected")
        self._read_magic()
        encoded_length = self._recv_exact(4)
        length = struct.unpack("<I", encoded_length)[0]
        if length == 0 or length > MAX_FRAME_SIZE:
            raise TCPError(0, f"invalid envelope length {length}")
        payload = self._recv_exact(length)
        expected_crc = struct.unpack("<I", self._recv_exact(4))[0]
        actual_crc = _crc32c(FRAME_MAGIC + encoded_length + payload)
        if actual_crc != expected_crc:
            raise TCPError(0, f"crc32c mismatch: got {actual_crc:08x}, want {expected_crc:08x}")
        envelope = protocol.Envelope()
        envelope.ParseFromString(payload)
        if envelope.protocol_version != PROTOCOL_VERSION:
            raise TCPError(0, f"unsupported protocol version {envelope.protocol_version}")
        if envelope.WhichOneof("body") is None:
            raise TCPError(0, "envelope body is required")
        return envelope

    def _read_magic(self) -> None:
        # 丢帧或读到脏字节时滑动搜索 EDB magic，使后续合法帧仍有机会恢复同步。
        matched = 0
        while matched < len(FRAME_MAGIC):
            value = self._recv_exact(1)[0]
            if value == FRAME_MAGIC[matched]:
                matched += 1
            elif value == FRAME_MAGIC[0]:
                matched = 1
            else:
                matched = 0

    def _recv_exact(self, size: int) -> bytes:
        assert self._sock is not None
        data = bytearray()
        while len(data) < size:
            chunk = self._sock.recv(size - len(data))
            if not chunk:
                raise ConnectionError("connection closed")
            data.extend(chunk)
        return bytes(data)

    @staticmethod
    def _validate_read_count(sample_count: int) -> None:
        if sample_count <= 0 or sample_count > MAX_READ_BATCH:
            raise ValueError(f"sample_count must be 1..{MAX_READ_BATCH}")

    @staticmethod
    def _channel_to_proto(value: Dict[str, Any]) -> protocol.ChannelDefinition:
        return protocol.ChannelDefinition(
            channel_id=int(value.get("channel_id", 0)),
            label=str(value.get("label", "")),
            type=str(value.get("type", "")),
            unit=str(value.get("unit", "")),
            sample_rate=float(value.get("sample_rate", 0)),
            data_type=int(value.get("data_type", DT_INT16)),
            samples_per_record=int(value.get("samples_per_record", 0)),
            physical_min=float(value.get("physical_min", 0)),
            physical_max=float(value.get("physical_max", 0)),
            digital_min=int(value.get("digital_min", 0)),
            digital_max=int(value.get("digital_max", 0)),
            prefilter=str(value.get("prefilter", "")),
            transducer=str(value.get("transducer", "")),
        )

    @staticmethod
    def _attrs_to_proto(value: Dict[str, Any]) -> protocol.StudyAttributes:
        known = {
            "lab",
            "paradigm",
            "device_type",
            "population",
            "condition",
            "session",
            "pi",
            "principal_investigator",
            "device_serial",
            "sampling_rate",
            "ethics_approval",
            "custom",
        }
        custom = {str(k): str(v) for k, v in (value.get("custom") or {}).items()}
        custom.update({str(k): str(v) for k, v in value.items() if k not in known})
        return protocol.StudyAttributes(
            lab=str(value.get("lab", "")),
            paradigm=str(value.get("paradigm", "")),
            device_type=str(value.get("device_type", "")),
            population=str(value.get("population", "")),
            condition=str(value.get("condition", "")),
            session=str(value.get("session", "")),
            principal_investigator=str(
                value.get("principal_investigator", value.get("pi", ""))
            ),
            device_serial=str(value.get("device_serial", "")),
            sampling_rate=str(value.get("sampling_rate", "")),
            ethics_approval=str(value.get("ethics_approval", "")),
            custom=custom,
        )

    @staticmethod
    def _source_to_proto(value: Dict[str, Any]) -> protocol.SourceFileMetadata:
        return protocol.SourceFileMetadata(
            original_name=str(value.get("original_name", "")),
            source_uri=str(value.get("source_uri", "")),
            format=str(value.get("format", "")),
            sha256=str(value.get("sha256", "")),
            size_bytes=int(value.get("size_bytes", 0)),
            imported_by=str(value.get("imported_by", "")),
            software_version=str(value.get("software_version", "")),
            imported_at_unix_ms=int(value.get("imported_at_unix_ms", 0)),
            modified_at_unix_ms=int(value.get("modified_at_unix_ms", 0)),
        )

    @staticmethod
    def _event_to_proto(value: Event) -> protocol.Event:
        return protocol.Event(
            event_id=value.event_id,
            type=value.type,
            onset_us=value.onset,
            duration_us=value.duration,
            channel_id=value.channel_id,
            code=value.code,
            description=value.description,
            trial_id=value.trial_id,
            source=value.source,
            confidence=value.confidence,
            attributes=value.attributes,
        )

    @staticmethod
    def _event_from_proto(value: protocol.Event) -> Event:
        return Event(
            event_id=value.event_id,
            type=value.type,
            onset=value.onset_us,
            duration=value.duration_us,
            channel_id=value.channel_id,
            code=value.code,
            description=value.description,
            trial_id=value.trial_id,
            source=value.source,
            confidence=value.confidence,
            attributes=dict(value.attributes),
        )

    @staticmethod
    def _event_filter_to_proto(value: Dict[str, Any]) -> protocol.EventFilter:
        result = protocol.EventFilter(
            code_prefix=str(value.get("code_prefix", "")),
            type=str(value.get("type", "")),
            trial_id=str(value.get("trial_id", "")),
            source=str(value.get("source", "")),
        )
        if "start_us" in value:
            result.start_us = int(value["start_us"])
        if "end_us" in value:
            result.end_us = int(value["end_us"])
        if "channel_id" in value and value["channel_id"] is not None:
            result.channel_id = int(value["channel_id"])
        return result

    @classmethod
    def _study_to_dict(cls, value: protocol.Study) -> Dict[str, Any]:
        return {
            "study_id": value.study_id,
            "name": value.name,
            "attributes": {
                "lab": value.attributes.lab,
                "pi": value.attributes.principal_investigator,
                "device_type": value.attributes.device_type,
                "device_serial": value.attributes.device_serial,
                "sampling_rate": value.attributes.sampling_rate,
                "paradigm": value.attributes.paradigm,
                "population": value.attributes.population,
                "condition": value.attributes.condition,
                "session": value.attributes.session,
                "ethics_approval": value.attributes.ethics_approval,
                "custom": dict(value.attributes.custom),
            },
            **({"source_file": {
                field.name: field_value for field, field_value in value.source_file.ListFields()
            }} if value.HasField("source_file") else {}),
            "num_channels": len(value.channels),
            "channels": [
                {
                    "channel_id": channel.channel_id,
                    "label": channel.label,
                    "type": channel.type,
                    "unit": channel.unit,
                    "sample_rate": channel.sample_rate,
                    "samples_per_record": channel.samples_per_record,
                    **({
                        "start_index": channel.start_index,
                        "end_index_exclusive": channel.end_index_exclusive,
                        "valid_count": channel.valid_count,
                        "spans": [(span.start_index, span.start_index + span.sample_count) for span in channel.spans],
                    } if channel.HasField("end_index_exclusive") else {}),
                    "data_type": channel.data_type,
                    "physical_min": channel.physical_min,
                    "physical_max": channel.physical_max,
                    "digital_min": channel.digital_min,
                    "digital_max": channel.digital_max,
                    "prefilter": channel.prefilter,
                    "transducer": channel.transducer,
                }
                for channel in value.channels
            ],
            "data_record_dur_sec": value.data_record_dur_sec,
            **({"record_start_unix_us": value.record_start_unix_us} if value.HasField("record_start_unix_us") else {}),
            "start_index": value.start_index,
            "end_index": value.end_index,
            "num_samples": value.num_samples,
            "created_at_unix_ms": value.created_at_unix_ms,
            "updated_at_unix_ms": value.updated_at_unix_ms,
            **({"acquisition_metadata": _acquisition_from_proto(value.acquisition_metadata)}
               if value.HasField("acquisition_metadata") else {}),
        }


try:
    from google_crc32c import value as _native_crc32c
except ImportError:
    _native_crc32c = None


_CRC32C_TABLE: Optional[Tuple[int, ...]] = None


def _crc32c(data: bytes) -> int:
    if _native_crc32c is not None:
        return _native_crc32c(data)
    return _python_crc32c(data)


def _python_crc32c(data: bytes) -> int:
    global _CRC32C_TABLE
    if _CRC32C_TABLE is None:
        polynomial = 0x82F63B78
        table = []
        for value in range(256):
            crc = value
            for _ in range(8):
                crc = (crc >> 1) ^ polynomial if crc & 1 else crc >> 1
            table.append(crc)
        _CRC32C_TABLE = tuple(table)
    crc = 0xFFFFFFFF
    for value in data:
        crc = _CRC32C_TABLE[(crc ^ value) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _check_page(batch, study_id, channel_id, data_type, start, count):
    if (batch.study_id, batch.channel_id, batch.data_type, batch.start_index) != (
        study_id, channel_id, data_type, start
    ) or batch.next_index != start + count or not batch.done:
        raise TCPError(0, "unexpected batch identity or scan position")
    spans = [(span.start_index, span.sample_count) for span in batch.spans]
    if batch.sample_count > count or spans != ([(start, batch.sample_count)] if batch.sample_count else []):
        raise TCPError(0, "sparse or invalid batch, download indexed spans as NPZ")

def _acquisition_to_proto(metadata):
    if metadata is None:
        return None
    fields = dict(metadata)
    sensors = []
    for sensor in fields.pop("sensors", []) or []:
        locations = [protocol.Coordinate(value=v) for v in sensor.get("location") or []]
        sensors.append(protocol.AcquisitionSensor(**dict(sensor, location=locations)))
    transform = fields.pop("device_to_head", None)
    if transform is not None:
        fields["device_to_head"] = protocol.CoordinateTransform(
            from_frame=transform["from"], to_frame=transform["to"],
            matrix=[protocol.TransformRow(values=row) for row in transform["matrix"]],
        )
    return protocol.AcquisitionMetadata(sensors=sensors, **fields)


def _acquisition_from_proto(m):
    out = dict(version=m.version, first_sample=m.first_sample, modalities=list(m.modalities))
    if m.measurement_time:
        out["measurement_time"] = m.measurement_time
    if m.sensors:
        out["sensors"] = [
            dict(channel_id=s.channel_id, coil_type=s.coil_type, coordinate_frame=s.coordinate_frame,
                 location=[c.value if c.HasField("value") else None for c in s.location], bad=s.bad)
            for s in m.sensors
        ]
    if m.HasField("device_to_head"):
        t = m.device_to_head
        out["device_to_head"] = {"from": t.from_frame, "to": t.to_frame,
                                 "matrix": [list(row.values) for row in t.matrix]}
    if m.digitization:
        out["digitization"] = [dict(kind=p.kind, ident=p.ident, coordinate_frame=p.coordinate_frame,
                                    position=list(p.position)) for p in m.digitization]
    return out
