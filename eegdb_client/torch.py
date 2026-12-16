"""Optional map-style PyTorch adapter for frozen EEGDB signal windows."""

from .windows import WindowDataset


def _torch():
    try:
        import torch
    except ImportError as exc:
        raise ImportError("Install eegdb-client[torch] to use TorchWindowDataset") from exc
    return torch


def _tensors(sample):
    torch = _torch()
    return {
        **sample,
        "data": torch.from_numpy(sample["data"]),
        "valid": torch.from_numpy(sample["valid"]),
    }


class TorchWindowDataset:
    """Expose a WindowDataset through the map-style DataLoader protocol.

    Each sample has CPU tensors for data and valid, plus the original list of
    labels and provenance. Pass collate_windows to DataLoader for batching.
    """

    def __init__(self, windows: WindowDataset):
        _torch()
        self.windows = windows

    def __len__(self):
        return len(self.windows)

    def __getitem__(self, index):
        return _tensors(self.windows[index])

    def __getitems__(self, indices):
        """DataLoader can request arbitrary indices together in one HTTP batch."""
        return [_tensors(sample) for sample in self.windows.get_batch(indices)]


def collate_windows(samples):
    """Stack only dense tensors. Each window may carry a different label set."""
    torch = _torch()
    return {
        "data": torch.stack([s["data"] for s in samples]),
        "valid": torch.stack([s["valid"] for s in samples]),
        "labels": [s["labels"] for s in samples],
        "metadata": [s["metadata"] for s in samples],
    }
