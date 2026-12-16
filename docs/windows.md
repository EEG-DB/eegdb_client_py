# 跨记录批量窗口

使用已连接数据库的 `EEGDBQueryClient`，将多个 Study 的窗口放入同一次 HTTP 请求。

```python
from eegdb_client.windows import read_windows

windows = read_windows(client, [
    dict(study_id="A", channels=[0, 1], idx_start=256, idx_end=512, physical=True),
    dict(study_id="B", channels=[4], start_us=0, end_us=1_000_000, references=[5]),
], snapshot_id=snapshot_id)

for window in windows:
    data, valid = window.as_arrays(gaps="mask")
    print(window.study_id, window.idx_start, window.idx_end, window.sample_rate, valid.mean())
```

每批 1–256 个窗口，同一批使用同一个冻结快照。省略 `snapshot_id` 时读取当前库，数据可能随写入改变。起止边界均为左闭右开，时间以录音起点为零。单窗内通道必须同频，不同窗口可以不同频。整批受服务端 `query.max_samples` 和 `query.max_read_samples` 限制，超限时减小批次或窗口长度。

按请求顺序读取 `window.channels`。每个通道的 `samples` 保留采样值的数据类型，INT24 用 int32 表示。按 `spans` 中的原始索引区间依次切分数组。默认返回原始数字值，`physical=True` 对 INT16 和 INT24 应用标定。指定 `references` 时返回 INT16 通道按物理量重参考的结果。单位见 `unit`，类型见 `data_type`。

`as_arrays()` 返回形状为 (通道, 样本) 的 float32 数组和同形状的布尔有效掩码。默认遇到缺口报错。设置 `gaps="mask"` 后只在缺失位置补零并将掩码置为 False，真实的零仍为 True。保留大整数触发码时直接使用 `channel.samples` 或指定合适的 `dtype`，避免浮点转换损失精度。

## 从冻结快照按需读取固定长度的样本

```python
from eegdb_client.windows import WindowDataset

dataset = WindowDataset.from_snapshot(
    client, snapshot_id, split="train", channels=["C3", "C4"],
    window_samples=1024, stride_samples=512, gaps="mask", request_size=16,
)
sample = dataset[0]
print(sample["metadata"], sample["labels"], sample["data"].shape)
for batch in dataset.iter_batches(16):
    print([item["valid"].mean() for item in batch])
```

初始化只读取清单并建立每条记录的索引。也可将已取得的清单传入 `WindowDataset(client, manifest, ...)`。必须选择 `train`、`validation` 或 `test` 之一。同一受试者分属多个集合时拒绝加载。建议按通道名选择，客户端会在每条记录中解析对应的通道 ID。各条记录的选中通道名称、顺序、单位和采样率必须一致。客户端不重采样，不改变参考方式。

按原始样本索引从零开始切窗。默认步长为窗长，末尾不足整窗的样本不参与。以最短选中通道的结束位置为上限，内部缺口遵循 `gaps` 选项。`get_batch([2, 0, 2])` 按给定顺序读取，可重复采样。`request_size` 控制每次 HTTP 调用最多包含的窗口数，默认 32。

每个样本含 `data`（float32 物理量）、`valid`（布尔掩码）、`labels` 和 `metadata`。标签包含与窗口时间重叠的全局标注和选中通道的标注。点标注在窗口起点计入、终点不计入。标签仍使用原始录音时间，未裁剪。元数据保留快照版本、划分、受试者代号、记录 ID、索引边界、通道和单位。INT64 触发码请使用 `read_windows` 原样读取。

## 可选 PyTorch 接口

在客户端源码目录执行 `python -m pip install ".[torch]"`。直接使用已有的 PyTorch 环境时无需重复安装。NumPy 窗口读取可独立使用。

```python
from torch.utils.data import DataLoader
from eegdb_client.torch import TorchWindowDataset, collate_windows

loader = DataLoader(
    TorchWindowDataset(dataset), batch_size=16, shuffle=False,
    collate_fn=collate_windows, num_workers=0,
)
for batch in loader:
    print(batch["data"].shape, batch["valid"].shape)
    print(batch["metadata"][0], batch["labels"][0])
```

`data` 和 `valid` 为形状 (批次, 通道, 样本) 的 CPU 张量。前者是 float32，后者是布尔类型。`collate_windows` 按原顺序保留每个窗口的标签列表和元数据，允许各窗口的标签数不同。DataLoader 可通过 `__getitems__` 批量读取打乱或重复的索引，底层仍遵守 `request_size`。窗口含缺口时，下游处理应使用 `valid` 排除补零位置。
