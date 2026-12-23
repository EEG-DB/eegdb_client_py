# 用 Python 保存独立的脑电标注

使用已登录的 `EEGDBTCPClient` 或 `EEGDBQueryClient`，下例的 `client` 和 `study_id` 分别是该客户端和已存在的记录 ID。标注的时间单位为相对录制起点的微秒，采用左闭右开区间，起止相同表示点。省略 `channel_id` 表示整条记录。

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

`revise` 接收全量标注列表。保留服务端生成的 `label_id` 能追踪同一标注的变化。并发编辑时，基于过期版本保存会被拒绝（HTTP 409 或 TCP 错误），请重新读取、比较和合并。已发布版本固定，后续新草稿仅本人可见。`get(set_id)` 默认读取最新可见版本。复现实验应显式记录 `set_id` 和已发布的 `revision`。发布和多人协作需要服务端账户权限。

## 本地 Storage

将已打开的 `EEGDBStorageClient` 传给 `Annotations` 即可操作本地标注。工作集包括桌面端尚未保存为快照的修改。读取快照用 `get`，读取工作集用 `working`。

```python
local = Annotations(storage_client, study_id)
first = local.create("刺激", [{"label": "S1", "start_us": 0, "end_us": 0}])
key = first["set_id"]
rows = local.working(key)
rows.append({"label": "反应", "start_us": 300_000, "end_us": 450_000})
second = local.revise(key, first["revision"], rows)
restored = local.restore(key, second["revision"], first["revision"])
```

## 多人盲标

`review_client`、`first_client`、`second_client` 分别使用复核人和两位标注人的写权限账户。两位标注人的登录名分别是 `ann-one` 和 `ann-two`。下例按各自执行次序列出调用。

```python
reviewer = Annotations(review_client, study_id)
task_id = reviewer.create_task("标记眨眼", ["ann-one", "ann-two"])["task_id"]

first = Annotations(first_client, study_id)
second = Annotations(second_client, study_id)
first.submit(task_id, [{"label": "blink", "start_us": 0, "end_us": 200_000}])
second.submit(task_id, [{"label": "blink", "start_us": 0, "end_us": 180_000}])

task = reviewer.get_task(task_id)
assert task["status"] == "ready"
for submission in task["submissions"]:
    print(submission["annotator"], submission["labels"])

# 复核人检查两份标注及波形后作出决定。
reviewer.review(
    task_id,
    [{"label": "blink", "start_us": 0, "end_us": 180_000}],
    note="两人都标记了眨眼，复核后确认结束时间为 180 ms",
)
consensus = reviewer.publish_consensus(task_id)
print(consensus["set_id"], consensus["revision"])
```

使用 `list_tasks()` 找到自己参与的任务。标注人只能读取自己的提交，每人仅能提交一次。复核人在全员提交后才能查看所有标签。允许提交空数组表示没有匹配区间。复核和发布均只能执行一次。发布只公开最终共识标注，原始提交继续隔离。共识版本会出现在 Studio 的普通结果集列表中，并保留创建时的 `signal_revision`。盲标期间请勿将个人草稿另行发布。
