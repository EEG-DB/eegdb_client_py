# EEGDB 桌面端使用指南

从源码运行时，在项目根目录激活 Python 3.10+ 环境，执行 `python -m pip install ".[gui]"`，再运行 `eegdb-client-gui`。这会安装桌面组件、绘图和分析依赖。直接打开本地库还需[安装对应平台的存储 wheel](../README.md#embedded-local-storage)。远程下载默认由服务端解码，勾选 **Local decode** 时才需要兼容的 codec 动态库。

初次复核一条录音，可按 **Connect → Browse → Waveforms → Quality → Analysis** 操作。界面中的 Study 指一条研究记录。所有样本区间都包含起点、不包含终点，例如 `[0, 256)` 共 256 点。

## 1. 连接本地目录或远程数据库

在 **Connect** 选择 **Local directory**，指定已有 EEGDB 目录或新空目录。先停止使用该目录的服务端或其他进程。选择 **Remote server** 时，填写主机、TCP 端口、数据库名和登录信息。查询和登录还需要 HTTPS 地址，默认是 `https://主机:8080`，与 TCP 连接指向同一部署。

给 **Profile** 起名后连接，可复用路径或连接配置。密码不保存。切换数据库前先断开连接。连接后在 **Browse → List all** 查看记录。

## 2. 浏览多通道波形

在 **Browse** 选中一条记录，点 **Waveforms**。用 **Channels** 选通道，按上下箭头翻页。**Start** 和 **Width** 以秒计，修改后点 **Go**。滚轮缩放，拖动选区后点 **Fit selection** 放大，右键清除。

- 带通、50/60 Hz 陷波、增益和重参考仅改变显示。平均参考只使用当前可见通道，需要至少两个同采样率、同单位的通道。
- 缺口处断线显示。单次可见窗口合计最多 200 万点，超限时缩短时间或减少每页通道数。

## 3. 在本地与服务器之间复制记录

在 **Browse** 单选源记录，进入 **Transfer → Copy study**，核对 Study ID。选择目标目录或 TLS 服务器，指定本地 JSON 清单路径，点 **Copy and verify**。完成后核对新 Study ID 和提示信息，源记录保留。

重试时用相同的源、目标和清单。程序会回读已有片段并核对覆盖范围、样本、事件和质量标注。源内容变化或目标冲突会中止复制。自动检测标注和对应事件会作为导入数据保存。

## 4. 用质量热力图定位和批量复核

在 **Quality** 输入 Study ID 或使用 **Browse** 中单选的记录，设置每格秒数和页码，点 **Load map**。每页 40 个时间窗。绿色表示评分 ≥90，黄色表示 60 至不足 90，红色表示低于 60。空白表示没有样本，星号表示窗口内有缺口。双击评分跳到对应波形。

在 **Browse** 多选后，点 **Quality → Report selected studies** 按现有标注生成报告。**Scan INT16 + report** 经确认后会替换 INT16 通道的自动检测结果，保留手工标注。双击报告行可查看热力图，点 **Save CSV** 导出。没有标注时，高分本身无法证明录音质量。

## 5. 管理上传和下载任务

提交前可在 **Tasks** 设置 **Parallel transfers** 和每个新任务的限速（MiB/s，0 表示不限速）。远程最多同时运行 4 个任务，本地串行执行。从 **Upload** 选择文件并填写属性，或在 **Browse** 多选记录、指定格式后提交下载。请预留缓存空间，下载目标文件应当不存在。

- 点 **Pause** 后，任务在传输批次之间暂停。重启后重新连接同一数据源，选中暂停或失败的任务，点 **Resume / Retry**。保留源文件和检查点。
- **Cancel** 后不能直接恢复该任务，部分上传的记录会保留。**Remove history…** 删除所选已停止任务的历史和本地检查点，保留数据库记录和已导出的文件。

## 6. 筛选记录并保存研究队列

在 **Cohorts** 组合条件后点 **Search**。例如属性填写 `lab=NY; custom.group=A`，采样率填 `256`，最短共同时间填 `60`。采样率匹配任一通道。共同时间按所有通道实际有数据的区间求交，排除缺口。事件码精确匹配，质量分取自已有标注。大库可先用名称、属性和通道数缩小范围，时间、事件和质量条件需要逐条读取。

- **Save filters** 保存条件，之后 **Load** 会重查。**Freeze checked** 只固定勾选的 ID，记录内容以后仍会变化，重新载入时会报告缺失 ID。
- **Open checked in Browse** 将勾选结果送回浏览页并选中，便于批量下载或质控。队列按数据来源隔离。

## 7. 比较多通道频谱和时频变化

进入 **Analysis → Spectrum**，输入逗号分隔的通道 ID 和样本范围，设置窗长、重叠率与显示频率上限，点 **Analyze**。上图比较同单位通道的 Welch 功率谱，下图可切换通道查看时频图。**PSD CSV** 导出功率谱，**Band power CSV** 导出频带功率和相对功率。

选择同采样率通道。分析只使用各通道共同覆盖的完整窗口，遇到缺口重新分窗。非有限值所在的窗口会跳过。显示频率上限不改变 CSV 的频率范围。

## 8. 复核试次、Epoch 和 ERP

在 **Analysis → Epochs, trials & ERP** 选择触发类型和事件码，设置事件前后毫秒数。基线可留空或填 `-200,0`，表示取触发前 200 ms。点 **Find epochs**，切换通道和试次，或选择 **Conditions · mean ± SEM** 比较条件。用 **Trial CSV** 查看反应时间及剔除原因，**ERP CSV** 导出均值、标准差和标准误。

事件按最近采样点对齐，窗口必须完整落在所选区间内。**Reject artifacts** 按重叠的 artifact 事件剔除试次。相同 trial ID 使用首个刺激和首个响应计算反应时间，条件优先取刺激属性 `condition`、`trial_type`，再用刺激码。单个试次无法估算标准误。

## 9. 标注事件和伪迹

在 **Waveforms** 单击某通道标记一个点，或拖动选择区间。点 **+ Event** 填事件码和类型，伪迹事件选 `artifact` 并使用多点区间。点 **+ Quality** 记录质量问题和严重程度。选择已有标注后可用 **Edit** 或 **Delete**，点 **Refresh** 重读。

本地事件只支持追加。远程编辑、删除事件会替换完整事件表，避免与他人同时编辑。检测器生成的镜像事件需从对应质量标注修改。

## 10. 按通道、时间或事件导出选区

- 在 **Waveforms** 直接拖选，或从标注列表选事件后点 **Select window…**。全局事件可指定一个可见通道。点事件默认取前 200 ms、后 800 ms。核对样本边界后点 **Export selection**。
- 在 **Transfer → Export range** 可修改通道列表，留空取全部。使用样本索引或相对录音起点的微秒数，混合采样率必须使用微秒。选好输出文件后点 **Export raw signals**。
- NPZ 保留缺口、原始索引、录音相对事件时间和重叠质量标注。EDF、BDF、FIF 要求区间连续、边界对齐，事件按选区裁剪并重设时间起点。FIF 还要求同采样率。

## 11. 在 MNE-Python 中继续分析

**Analysis → MNE · FIF** 可直接将连续同频选区存为 Raw。勾选质量标注后，bad 和 unusable 标注会带 `BAD_` 前缀。先运行 **Find epochs** 后可保存 Epochs 或指定条件的 Evoked。选填与通道名称匹配的 MNE 电极布局，点 **Save FIF…**。电压通道转换为伏，单位必须可识别。

在 Notebook 中，`client` 是已连接的 TCP 或本地客户端，`study_id` 是目标记录 ID。以下示例假设通道 0、1 同频且前 4096 个样本连续，并有 stimulus 事件。MNE 的 Epochs 要求触发点各不相同，若重合可按事件码筛选。

```python
from eegdb_client.backends import query_for
from eegdb_client.analysis.workbench import analyze_epochs
from eegdb_client.analysis.mne_bridge import to_mne_raw, to_mne_epochs, to_mne_evoked

query = query_for(client)
raw = to_mne_raw(query, study_id, [0, 1], start=0, end=4096)
result = analyze_epochs(query, study_id, [0, 1], start=0, end=4096)
if result.averages:
    epochs = to_mne_epochs(result)
    evoked = to_mne_evoked(result, next(iter(result.averages)))
```

## 12. 检查数据库完整性

在 **Maintenance** 查看 **Statistics**。**Quick check** 核对元数据和文件引用，**Full check** 还会读取本地数据块并验证校验和。检查本身不会修复或删除文件。用 **Save JSON…** 保存结果。

远程完整性检查和任务管理需要管理员权限。用 **Refresh list** 和 **Details** 查看后台任务。**Resume import** 用于本地挂起的 EDF/BDF 导入。**取消本地导入任务会删除未完成的记录，也可能删除该任务托管的源文件**，请先核对任务和 Study ID。

## 13. 整理和导出 BIDS EEG 数据集

在 **Transfer → BIDS EEG → List studies** 中单选记录，填写 Dataset、Subject 和 Task，按需填写 Session、Acquisition、Run，点 **Save entities for one study**。标签用字母和数字，Run 只填数字。多选待导出记录，填写数据集名称、参考方式和工频，指定尚不存在的输出目录，点 **Export selected recordings**。

导出生成 EDF 或 BDF、通道表、事件表、参与者表和 JSON 元数据。通道应从样本 0 连续记录，名称唯一且为 1–16 个 ASCII 字符。仅支持包含 EEG 的录音和受支持的辅助通道，不能保留 INT64。整个数据集需统一使用或省略 Session。已有 BIDS EEG 目录可用命令行导入。运行 `eegdb-client import-bids --help` 查看参数。
