# 用 Python 保存独立的脑电标注

使用已登录的 `EEGDBQueryClient`，下例的 `client` 和 `study_id` 分别是该客户端和已存在的记录 ID。标注的时间单位为相对录制起点的微秒，采用左闭右开区间，起止相同表示点。省略 `channel_id` 表示整条记录。

```python
from eegdb_client.annotations import Annotations

a = Annotations(client, study_id)
draft = a.create("睡眠分期", [{"label": "N2", "start_us": 0, "end_us": 30_000_000}])
set_id = draft["set_id"]
draft["labels"][0]["confidence"] = 0.9
updated = a.revise(set_id, draft["revision"], draft["labels"])
published = a.publish(set_id, updated["revision"])
same_version = a.get(set_id, published["revision"])
history = a.history(set_id)
```

`revise` 接收全量标注列表。保留服务端生成的 `label_id` 能追踪同一标注的变化。并发编辑时，基于过期版本保存会抛出 HTTP 409，请重新读取、比较和合并。已发布版本固定，后续新草稿仅本人可见。`get(set_id)` 默认读取最新可见版本。复现实验应显式记录 `set_id` 和已发布的 `revision`。此功能使用 HTTP 服务和账户权限。
