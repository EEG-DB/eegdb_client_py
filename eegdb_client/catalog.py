"""Discover local databases without opening handles or initializing empty folders."""

from pathlib import Path


def database_paths(root: Path) -> list[Path]:
    root = Path(root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Select a directory")
    if (root / "meta" / "meta.db").is_file():
        return [root]
    return sorted(
        (p for p in root.iterdir() if not p.is_symlink() and (p / "meta" / "meta.db").is_file()),
        key=lambda p: p.name.casefold(),
    )


def new_database_path(root: Path, name: str) -> Path:
    root = root.resolve(strict=True)
    name = name.strip()
    if not name or name in {".", ".."} or any(c in name for c in "/\\:\x00"):
        raise ValueError("Enter a database name without path separators")
    if (root / "meta" / "meta.db").is_file():
        raise ValueError("Choose the parent directory of a database")
    target = root / name
    target.mkdir(exist_ok=False)
    return target
