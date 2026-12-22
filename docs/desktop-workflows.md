# EEGDB 桌面端使用指南

从源码运行时，在项目根目录激活 Python 3.10+ 环境，执行 `python -m pip install ".[gui]"`，再运行 `eegdb-client-gui`。这会安装桌面组件、绘图和分析依赖。直接打开本地库还需[安装对应平台的存储 wheel](../README.md#embedded-local-storage)。远程下载默认由服务端解码，勾选 **Local decode** 时才需要兼容的 codec 动态库。

常用路径为 **数据源 → 数据库 → Studies → Waveforms**。Study 指一条研究记录。样本区间包含起点、不包含终点，例如 `[0, 256)` 共 256 点。

## 1. 添加数据源与打开数据库

- **Local folder** 选择根目录。Explorer 列出直属子目录中具有 `meta/meta.db` 的数据库。扫描不会打开库或初始化空目录。选中根目录后点 **New local database** 可新建库。已有单库目录也可直接选择。打开前先停止占用该库的其他进程。
- **Connect server** 填写主机、TCP 端口、用户名和密码，按需指定 **CA file**。**Database** 留空时，通过 TLS TCP 列出当前账号有权读取的库，无需持有 `default` 权限。服务端需要支持 `catalog_only` 握手。填写库名可直接打开该库。**Profile** 保存连接配置，密码不落盘。
- 远程波形、读取采集事件和科研标注可使用 TCP。远程质量评定、编辑已有采集事件和部分维护操作还需要同一部署的 HTTPS 服务，默认地址为 `https://主机:8080`。质控服务不可用时，波形页会提示质量信息读取失败。
- 在左侧 **Explorer** 双击库名打开 **Studies**，按名称或 ID 过滤，也可按实验室和范式搜索。双击一条记录打开独立标签。可以同时打开多个库和多条记录。将鼠标悬停在标签上可查看完整来源。
- 左上角菜单切换 Explorer，**F11** 进入专注模式，**Esc** 退出。关闭数据库标签会连同其 Study 一起关闭。先暂停该库的传输任务，或等待操作结束。从 Explorer 移除来源只移除入口，已打开的库仍可使用。

## 2. 浏览多通道波形

在 **Waveforms** 用 **Channels** 选通道，按上下箭头翻页。**Start** 和 **Width** 以秒计，修改后点 **Go**。滚轮缩放，拖动选区后点 **Fit selection** 放大，右键清除。

- 带通、50/60 Hz 陷波、增益和重参考仅改变显示。平均参考只使用当前可见通道，需要至少两个同采样率、同单位的通道。
- 缺口处断线显示。单次可见窗口合计最多 200 万点，超限时缩短时间或减少每页通道数。

## 3. 科研标注和版本

在 Study 右上角点 **Annotations**，选择标注集或用 **New set** 新建。单击波形创建点选区，拖动创建区间。输入标签，按回车或点 **Label selection**。默认只标记所选通道，勾选 **All channels** 可标记整条记录。双击标注可定位到波形。紫色科研标注、采集事件和质量问题分别保存。

- 本地修改立即写入 Storage 的工作集。点 **Save revision** 保存版本快照。重新打开标注集可继续编辑上次的工作集。
- 服务端修改在 **Save revision** 后才写入数据库。关闭有未保存修改的标签时会提示。**Publish revision** 使该版本对库内其他读者可见。多人协作和账号权限由服务端负责。
- 选择 **View v…** 可只读预览历史版本。**Restore as new revision** 会替换当前内容并保存新版本，原有历史仍保留。切换回 **Current** 结束预览。

## 4. 用质量热力图定位和批量复核

在 Study 的 **Quality** 页面查看当前记录，设置每格秒数和页码，点 **Load map**。每页 40 个时间窗。绿色表示评分 ≥90，黄色表示 60 至不足 90，红色表示低于 60。空白表示没有样本，星号表示窗口内有缺口。双击评分跳到对应波形。

在数据库的 **Studies** 多选后，点 **Batch quality → Report selected studies** 按现有标注生成报告。**Scan INT16 + report** 经确认后会替换 INT16 通道的自动检测结果，保留手工标注。双击报告行可查看热力图，点 **Save CSV** 导出。没有标注时，高分本身无法证明录音质量。

## 5. 管理上传和下载任务

提交前可在 **Tasks** 设置 **Parallel transfers** 和每个新任务的限速（MiB/s，0 表示不限速）。远程最多同时运行 4 个任务，本地串行执行。从 **Import** 选择文件并填写属性，或在 **Studies** 多选记录、指定格式后提交下载。请预留缓存空间，下载目标文件应当不存在。

- 点 **Pause** 后，任务在传输批次之间暂停。重启后重新连接同一数据源，选中暂停或失败的任务，点 **Resume / Retry**。保留源文件和检查点。
- **Cancel** 后不能直接恢复该任务，部分上传的记录会保留。**Remove history…** 删除所选已停止任务的历史和本地检查点，保留数据库记录和已导出的文件。

## 6. 筛选记录并保存研究队列

在 **Cohorts** 组合条件后点 **Search**。例如属性填写 `lab=NY; custom.group=A`，采样率填 `256`，最短共同时间填 `60`。采样率匹配任一通道。共同时间按所有通道实际有数据的区间求交，排除缺口。事件码精确匹配，质量分取自已有标注。大库可先用名称、属性和通道数缩小范围，时间、事件和质量条件需要逐条读取。

- **Save filters** 保存条件，之后 **Load** 会重查。**Freeze checked** 只固定勾选的 ID，记录内容以后仍会变化，重新载入时会报告缺失 ID。
- **Open checked in Studies** 将勾选结果送回浏览页并选中，便于批量下载或质控。队列按数据来源隔离。

## 7. 比较多通道频谱和时频变化

从波形切换至 **Analysis** 时，通道和样本范围取自当前选区，未选择时取首个可见通道的显示范围。进入 **Analysis → Spectrum**，输入逗号分隔的通道 ID 和样本范围，设置窗长、重叠率与显示频率上限，点 **Analyze**。上图比较同单位通道的 Welch 功率谱，下图可切换通道查看时频图。**PSD CSV** 导出功率谱，**Band power CSV** 导出频带功率和相对功率。

选择同采样率通道。分析只使用各通道共同覆盖的完整窗口，遇到缺口重新分窗。非有限值所在的窗口会跳过。显示频率上限不改变 CSV 的频率范围。

## 8. 复核试次、Epoch 和 ERP

在 **Analysis → Epochs, trials & ERP** 选择触发类型和事件码，设置事件前后毫秒数。基线可留空或填 `-200,0`，表示取触发前 200 ms。点 **Find epochs**，切换通道和试次，或选择 **Conditions · mean ± SEM** 比较条件。用 **Trial CSV** 查看反应时间及剔除原因，**ERP CSV** 导出均值、标准差和标准误。

事件按最近采样点对齐，窗口必须完整落在所选区间内。**Reject artifacts** 按重叠的 artifact 事件剔除试次。相同 trial ID 使用首个刺激和首个响应计算反应时间，条件优先取刺激属性 `condition`、`trial_type`，再用刺激码。单个试次无法估算标准误。

## 9. 标注事件和伪迹

在 **Waveforms** 单击某通道标记一个点，或拖动选择区间。点 **+ Event** 填事件码和类型，伪迹事件选 `artifact` 并使用多点区间。点 **+ Quality** 记录质量问题和严重程度。选择已有标注后可用 **Edit** 或 **Delete**，点 **Refresh** 重读。

本地事件只支持追加。远程编辑、删除事件会替换完整事件表，避免与他人同时编辑。检测器生成的镜像事件需从对应质量标注修改。

## 10. 按通道、时间或事件导出选区

- 在 **Waveforms** 直接拖选，或从标注列表选事件后点 **Select window…**。全局事件可指定一个可见通道。点事件默认取前 200 ms、后 800 ms。核对样本边界后点 **Export selection**。
- 在 **Export → Export range** 可修改通道列表，留空取全部。使用样本索引或相对录音起点的微秒数，混合采样率必须使用微秒。选好输出文件后点 **Export raw signals**。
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

远程完整性检查和任务管理需要管理员权限。用 **Refresh list** 和 **Details** 查看后台任务。本地文件上传中断后，可在上传页重新选择相同文件和目标以续传。

## 13. 整理和导出 BIDS EEG 数据集

在 **Export → BIDS EEG → List studies** 中单选记录，填写 Dataset、Subject 和 Task，按需填写 Session、Acquisition、Run，点 **Save entities for one study**。标签用字母和数字，Run 只填数字。多选待导出记录，填写数据集名称、参考方式和工频，指定尚不存在的输出目录，点 **Export selected recordings**。

导出生成 EDF 或 BDF、通道表、事件表、参与者表和 JSON 元数据。通道应从样本 0 连续记录，名称唯一且为 1–16 个 ASCII 字符。仅支持包含 EEG 的录音和受支持的辅助通道，不能保留 INT64。整个数据集需统一使用或省略 Session。已有 BIDS EEG 目录可用命令行导入。运行 `eegdb-client import-bids --help` 查看参数。
