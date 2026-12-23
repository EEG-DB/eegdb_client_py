# 受试者登记和数据集发布

使用已连接的 `EEGDBQueryClient`。人员登记、合并、解绑和历史管理需要已登录的全局管理员。只读归属查询可供数据库读写用户使用，返回数据库范围匿名 ID。身份关联使用来源系统已核验的稳定编号。

```python
from eegdb_client.people import PersonRegistry

people = PersonRegistry(admin_client)
a = people.link("s1", issuer="lab-a/mpi", identifier="p001")
b = people.link("s2", issuer="lab-a/mpi", identifier="p001")
assert a["person_id"] == b["person_id"]
print(people.studies(a["person_id"]))
```

可选的 match_hint 仅用于提出候选。若 lookup 返回 needs_review，请在来源系统核对，随后调用 `people.review(person_id, other_id, same_person=True, reason="source verified")` 合并，或指定 False 排除匹配。可以用 `people.history(person_id)` 检查历史，用 `people.undo_merge(merge_id)` 撤销误合并。不要在审核理由中填写身份明文。

## 从记录选择到训练窗口

```python
from eegdb_client.datasets import Datasets
from eegdb_client.windows import WindowDataset

datasets = Datasets(client)
manifest = datasets.freeze(
    "sleep", "v1",
    members=[{"study_id": "s1", "set_id": published["set_id"],
              "revision": published["revision"]}, "s2"],
    weights=(80, 10, 10), seed=42,
)
snapshot_id = manifest["snapshot_id"]
if not datasets.check(snapshot_id)["clear"]:
    raise ValueError("请先复核人员关系")
windows = WindowDataset.from_snapshot(
    client, snapshot_id, split="train", channels=["C3"],
    window_samples=256, gaps="mask",
)
batch = windows.get_batch([0])
```

`published` 是[已发布标注集](ANNOTATIONS.md)。无标注时直接传 Study ID 列表或 Cohort 查询结果即可。与桌面端只保存 ID 的队列不同，发布会保留所选波形和标签。使用 `datasets.list()` 查找版本，`datasets.get(snapshot_id)` 读取已发布清单。身份变更不会改写旧版本，下次使用前再次检查。详见[窗口读取和 PyTorch 适配](windows.md)。
