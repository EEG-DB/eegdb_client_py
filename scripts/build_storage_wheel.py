"""Build an embedded wheel for the current desktop target from a pinned storage checkout."""

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


def build(checkout: Path, output: Path):
    env = dict(os.environ, GOWORK="off", CGO_ENABLED="1")

    def module(name):
        location = subprocess.check_output(
            ["go", "list", "-mod=readonly", "-m", "-f", "{{.Dir}}", name],
            text=True,
            cwd=checkout,
            env=env,
        ).strip()
        if not location:
            raise RuntimeError(f"Go module not available: {name}")
        return Path(location)

    library = {
        "win32": "eegdb-storage.dll",
        "darwin": "libeegdb-storage.dylib",
        "linux": "libeegdb-storage.so",
    }[sys.platform]
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        bindings = checkout / "bindings/python"
        package = root / "eegdb_storage"
        native = package / "native"
        native.mkdir(parents=True)
        for name in ("README.md", "setup.py", "pyproject.toml"):
            shutil.copy2(bindings / name, root)
        for path in (bindings / "eegdb_storage").glob("*.py"):
            shutil.copy2(path, package)
        for name in ("LICENSE", "NOTICE", "COMMERCIAL_LICENSE.md"):
            shutil.copy2(checkout / name, root)
        subprocess.run(
            [
                "go",
                "build",
                "-mod=readonly",
                "-buildmode=c-shared",
                "-o",
                str(native / library),
                "./bindings/native",
            ],
            check=True,
            cwd=checkout,
            env=env,
        )
        if sys.platform == "darwin":
            subprocess.run(
                ["install_name_tool", "-id", "@rpath/" + library, str(native / library)], check=True
            )

        # Match the notice set distributed by the upstream storage wheel.
        codec = module("github.com/eegdb/eegdb-codec")
        edf = module("github.com/eegdb/go-edflib")
        shutil.copy2(codec / "internal/codec/format/wavpack/license.txt", root / "WAVPACK-LICENSE")
        shutil.copy2(edf / "LICENSE", root / "GO-EDFLIB-LICENSE")
        header = (edf / "edflib/edflib.h").read_bytes()
        (root / "EDFLIB-LICENSE").write_bytes(header[: header.index(b"*/") + 2] + b"\n")
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "wheel",
                "--no-index",
                "--no-build-isolation",
                "--no-deps",
                "--wheel-dir",
                str(output),
                str(root),
            ],
            check=True,
        )


if __name__ == "__main__":
    build(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
