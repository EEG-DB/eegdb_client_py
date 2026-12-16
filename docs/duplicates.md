# 识别重复来源和相同信号

使用已获得目标数据库读取权限的 `EEGDBQueryClient`。服务端必须支持 `POST /api/v1/databases/{databaseID}/duplicates/check`。

```python
import os
from eegdb_client import EEGDBQueryClient
from eegdb_client.duplicates import check_duplicates

client = EEGDBQueryClient(
    os.environ["EEGDB_URL"],
    database="default",
    access_token=os.environ["EEGDB_TOKEN"],
)

# 先从全库来源元数据快速筛查，省去解码波形的开销。
files = check_duplicates(client, mode="file")
print(files["file_duplicates"])

# 对选定的 Study 同时检查文件和信号。请替换为实际 ID。
report = check_duplicates(client, ["a", "b", "c"], batch_size=2)
print(report["signal_duplicates"])
print(report["fingerprints"])
```

省略 `study_ids` 时使用当前数据库的 Study 列表。默认每批 8 条，可设为 1 到 32。客户端合并不同批次中的重复组，检查版本是否一致。每批分别检查并发变更，建议对已完成采集的记录执行全库检查。若服务端超时或返回 413，可以减小批次。单条记录仍超限时，需核对服务端超时和原始读取预算。

| 模式 | 含义 |
| --- | --- |
| `file` | 比较来源文件 SHA-256。没有有效 SHA-256 的记录无法参与此项比较。 |
| `signal` | 服务端逐点检查原始样本、索引缺口、采样率、单位、标定和通道定义。忽略 Study 名称、绝对起点和标注。 |
| `both` | 默认模式，分别返回上述两类结果。 |

报告中的每组包含 `sha256` 和 `study_ids`。空记录不会参与信号分组。重复的波形可能有不同标注，也不能据此推定是同一个人。该操作不会修改数据库。

通过 `upload_source_file` 上传本地普通文件时，客户端在创建 Study 前以 1 MiB 分块计算源文件 SHA-256，保存到 `source_file.sha256`，会增加一次顺序读取。断点续传时若目标留有原摘要，则先核对源文件。历史记录不会自动补摘要。内存数据没有对应文件时不生成摘要。多文件格式只计算传给读取器的入口文件，关联文件的差异应另用信号检查核对。

## English summary

Call `check_duplicates(client, study_ids, mode="both")` for separate file and signal groups. Omit IDs to scan the client's database. Requests are independently checked in batches of 8 by default. File matches use the declared source digest. New uploads of regular local files hash the entry file in 1 MiB chunks. For recordings with sidecars, use signal matching to check the visible samples as well. Results are read-only and do not establish person identity.
