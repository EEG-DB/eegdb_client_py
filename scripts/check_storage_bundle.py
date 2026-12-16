"""Verify the standalone desktop package without launching a GUI on the CI runner."""

import os
import sys
import tempfile
from pathlib import Path

from PyInstaller.archive.readers import pkg_archive_contents

from eegdb_storage import Storage


def check(dist: Path):
    if sys.platform == "darwin":
        root = dist / "EEGDBClient.app/Contents"
        executable = root / "MacOS/EEGDBClient"
        resources = root / "Resources"
        native = root / "Frameworks"
    else:
        root = dist / "EEGDBClient"
        executable = root / ("EEGDBClient.exe" if sys.platform == "win32" else "EEGDBClient")
        resources = native = root / "_internal"

    if "eegdb_storage" not in pkg_archive_contents(str(executable)):
        raise RuntimeError("Desktop archive lacks Python storage bindings")
    for name in (
        "LICENSE",
        "NOTICE",
        "COMMERCIAL_LICENSE.md",
        "EDFLIB-LICENSE",
        "GO-EDFLIB-LICENSE",
        "WAVPACK-LICENSE",
    ):
        path = resources / "THIRD_PARTY_LICENSES/eegdb-storage" / name
        if not path.is_file() or not path.stat().st_size:
            raise FileNotFoundError(path)

    # Exercise the exact copy shipped by PyInstaller, including signature or
    # library path changes applied to the binary during collection.
    filename = {
        "win32": "eegdb-storage.dll",
        "darwin": "libeegdb-storage.dylib",
        "linux": "libeegdb-storage.so",
    }[sys.platform]
    library = native / "eegdb_storage/native" / filename
    if not library.is_file():
        raise FileNotFoundError(library)
    os.environ.pop("EEGDB_STORAGE_LIB", None)
    with tempfile.TemporaryDirectory() as db:
        with Storage(db, library_path=library) as store:
            store.create_study(
                {
                    "study_id": "bundle",
                    "name": "Smoke test",
                    "channels": [
                        {"label": "Cz", "channel_id": 0, "sample_rate": 256, "data_type": 1}
                    ],
                }
            )
            store.write_int16("bundle", 0, 0, [1, -2, 3])
            store.flush("bundle")
        with Storage(db, library_path=library) as store:
            if (
                store.read_int16("bundle", 0, 0, 3) != [1, -2, 3]
                or not store.check_integrity()["ok"]
            ):
                raise RuntimeError("Bundled storage smoke test failed")


if __name__ == "__main__":
    check(Path(sys.argv[1] if len(sys.argv) > 1 else "dist").resolve())
