"""Local decode helpers for eegdb-codec (current pkg/wire + C ABI).

TCP ReadCompressedBatch returns (algo, compressed_payload). Decoding uses the
read-only C ABI exported by libeegdbcodec.

BlockCodec IDs on the wire match Go internal/codec/block.BlockCodec:
  0=lz4, 1=zstd, 2=flac, 3=wavpack, 4=fast, 5=balanced, 6=smallest
"""

from __future__ import annotations

import ctypes
import os
from pathlib import Path
import sys
from typing import Optional

import numpy as np

# Compressed representation shared by the native decoder and TCP server.
PAYLOAD_VERSION = 1

# Wire BlockCodec enum (must stay in sync with eegdb-codec / EEGDB TCP).
BLOCK_CODEC_LZ4 = 0
BLOCK_CODEC_ZSTD = 1
BLOCK_CODEC_FLAC = 2
BLOCK_CODEC_WAVPACK = 3
BLOCK_CODEC_FAST = 4
BLOCK_CODEC_BALANCED = 5
BLOCK_CODEC_SMALLEST = 6

_BLOCK_CODEC_BY_NAME = {
    "lz4": BLOCK_CODEC_LZ4,
    "zstd": BLOCK_CODEC_ZSTD,
    "flac": BLOCK_CODEC_FLAC,
    "wavpack": BLOCK_CODEC_WAVPACK,
    "fast": BLOCK_CODEC_FAST,
    "balanced": BLOCK_CODEC_BALANCED,
    "smallest": BLOCK_CODEC_SMALLEST,
    "": BLOCK_CODEC_BALANCED,
}


def parse_block_codec(name: str) -> int:
    key = (name or "balanced").strip().lower()
    if key not in _BLOCK_CODEC_BY_NAME:
        raise ValueError(f"unknown block codec {name!r} (want lz4|zstd|flac|wavpack|fast|balanced|smallest)")
    return _BLOCK_CODEC_BY_NAME[key]


def block_codec_name(codec_id: int) -> str:
    for name, cid in _BLOCK_CODEC_BY_NAME.items():
        if name and cid == codec_id:
            return name
    return f"unknown({codec_id})"


def _decoder_path() -> Path:
    if configured := os.environ.get("EEGDB_CODEC_LIB"):
        return Path(configured)
    name = {"win32": "eegdbcodec.dll", "darwin": "libeegdbcodec.dylib"}.get(
        sys.platform, "libeegdbcodec.so"
    )
    bundled = Path(__file__).parent / "native" / name
    if bundled.is_file():
        return bundled
    # Source installs may also supply the shared library in a codec wheel.
    from importlib.util import find_spec

    package = find_spec("eegdb_codec")
    if package and package.origin:
        candidate = Path(package.origin).parent / name
        if candidate.is_file():
            return candidate
    raise ImportError("local decoding requires the native library, set EEGDB_CODEC_LIB")


class LocalCodec:
    """Decode directly into an owned NumPy array via the read-only C ABI."""

    def __init__(self, library_path: Optional[str] = None):
        path = Path(library_path) if library_path else _decoder_path()
        self._lib = ctypes.CDLL(str(path.resolve(strict=True)))
        self._lib.EEGDBCodecVersion.argtypes = []
        self._lib.EEGDBCodecVersion.restype = ctypes.c_uint32
        if self.version != 2:
            raise RuntimeError(f"unsupported codec ABI version {self.version}")
        try:
            payload_version = self._lib.EEGDBCodecPayloadVersion
        except AttributeError as exc:
            raise RuntimeError("native decoder lacks a codec payload version, rebuild eegdb-codec") from exc
        payload_version.argtypes = []
        payload_version.restype = ctypes.c_uint32
        self.payload_version = payload_version()
        if self.payload_version != PAYLOAD_VERSION:
            raise RuntimeError(
                f"unsupported codec payload version {self.payload_version}, expected {PAYLOAD_VERSION}"
            )
        self._lib.EEGDBCodecAlgoSupported.argtypes = [ctypes.c_uint8, ctypes.c_uint8]
        self._lib.EEGDBCodecAlgoSupported.restype = ctypes.c_int
        self._lib.EEGDBCodecDecode.argtypes = [
            ctypes.c_uint8, ctypes.c_uint8, ctypes.c_int,
            ctypes.c_char_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
        ]
        self._lib.EEGDBCodecDecode.restype = ctypes.c_int

    @property
    def version(self) -> int:
        return self._lib.EEGDBCodecVersion()

    def supports(self, data_type: int, algo: int) -> bool:
        return (0 <= data_type <= 255 and 0 <= algo <= 255
                and bool(self._lib.EEGDBCodecAlgoSupported(data_type, algo)))

    def decode(self, data_type: int, algo: int, sample_count: int, payload: bytes) -> np.ndarray:
        from .transport.base import numpy_dtype

        if not self.supports(data_type, algo):
            raise ValueError(f"unsupported codec type {data_type} or algorithm {algo}")
        dtype = numpy_dtype(data_type).newbyteorder("<")
        if not 0 <= sample_count * dtype.itemsize < 2**31 or len(payload) >= 2**31:
            raise ValueError("invalid native decode size")
        out = np.empty(sample_count, dtype=dtype)
        written = ctypes.c_int()
        code = self._lib.EEGDBCodecDecode(
            data_type, algo, sample_count, payload, len(payload),
            out.ctypes.data, out.nbytes, ctypes.byref(written),
        )
        if code or written.value != out.nbytes:
            raise RuntimeError(f"codec decode failed (code {code}, {written.value}/{out.nbytes} bytes)")
        return out
