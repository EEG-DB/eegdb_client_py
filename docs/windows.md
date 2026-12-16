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
