# eegdb_client_py

The current architecture keeps Storage as the complete local repository. Server connections add account and permission enforcement. Studio uploads manage `importing`, `ready` and `failed` states, and Storage freezes only ready Studies. The legacy Python upload pipeline does not manage these lifecycle transitions. Annotation revisions are tied to a signal revision. Blind review tasks and published consensus are available through the research API.
面向 [EEGDB](https://github.com/eegdb/eeg-db) 的 Python 命令行、桌面和 Notebook 客户端。支持 EEG 与 MEG（FIF）数据，上传 EDF/BDF/FIF/Curry/BrainVision/EEGLAB/XDF，下载 EDF/BDF/FIF/NPZ，以及查询事件、Epoch 和质量信息。

Python CLI, desktop GUI, and notebook client for [EEGDB](https://github.com/eegdb/eeg-db). Supports EEG and MEG (FIF) data. Upload EDF/BDF/FIF/Curry/BrainVision/EEGLAB/XDF, download EDF/BDF/FIF/NPZ, and query events, epochs, and quality.

## 选择连接方式 / Choose a backend

| 模式 / Mode | CLI | 桌面端 / Desktop | Python SDK |
| --- | --- | --- | --- |
| TCP（默认 / default） | `--backend tcp --host localhost --port 8081` | Remote server | `EEGDBTCPClient` |
| [本地嵌入式存储 / Embedded storage](#embedded-local-storage) | `--backend local --storage-path ./recording-db` | Local folder / Single local database | `EEGDBStorageClient` |

两种模式都由客户端解析 EDF/BDF，分批写入样本和事件。TCP 模式连接运行中的服务端。本地模式需要安装 `eegdb-storage`，可离线使用，数据库目录由当前进程独占。默认上传检查点按文件和目标分别保存。

Both backends use the same file reader and batch upload pipeline. TCP connects to a running server. Embedded mode uses the optional `eegdb-storage` package and opens a local directory exclusively, without a server. Upload checkpoints are scoped to the file and destination.

```python
from eegdb_client import EEGDBStorageClient, EEGDBTCPClient
from eegdb_client.readers import load_source_file
from eegdb_client.upload import upload_source_file

client = EEGDBStorageClient("./recording-db")
# Alternatively, connect with an existing session token
# client = EEGDBTCPClient("localhost", 8081, database="default", access_token=token)
with client:
    study_id = upload_source_file(client, load_source_file("recording.edf"))
    print(client.get_study(study_id)["name"])
```

## 科研数据接口 / Research data APIs

以下接口可使用远程数据库的 `EEGDBQueryClient` 或 `EEGDBTCPClient`，按当前账号的权限访问。科研标注也可保存在本地 Storage。

| Python 接口 | 功能 |
| --- | --- |
| [PersonRegistry、Datasets](docs/datasets.md) | 登记和复核人员身份，按人划分数据集，冻结波形和标签，检查划分交叉 |
| [Annotations](docs/ANNOTATIONS.md) | 私有标注草稿、版本发布、独立盲标、复核及共识发布 |
| [check_duplicates](docs/duplicates.md) | 分批比较源文件与完整信号的摘要 |
| [read_windows、WindowDataset](docs/windows.md) | 从当前库或冻结版本读取窗口、有效样本掩码和标签 |
| [TorchWindowDataset、collate_windows](docs/windows.md#可选-pytorch-接口) | 按需生成 PyTorch DataLoader 批次，安装 `.[torch]` 启用 |

Research APIs support authenticated TCP and HTTPS. Local Storage supports annotation sets and revisions. NumPy access works without PyTorch. The optional adapter supplies data to your own training code.

<a id="install-from-source"></a>

## 从源码安装 / Install from source

需要 Python 3.10 或更新版本。远程命令连接已运行的 [EEGDB 服务端](https://github.com/eegdb/eeg-db)。服务端首次启动自动生成证书。管理员账户和合成 EDF 文件的准备步骤见服务端快速开始。

Use Python 3.10 or newer. Remote commands connect to a running [EEGDB server](https://github.com/eegdb/eeg-db). See its quickstart for a local TLS certificate, administrator account, and synthetic EDF file.

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install .             # CLI and notebook helpers
# For the desktop interface:
python -m pip install '.[gui]'
# For contributors running the GUI tests:
python -m pip install -e '.[gui,dev]'
```

在 Windows PowerShell 中，使用 `.venv\Scripts\Activate.ps1` 激活环境。需要 Arrow IPC 支持时安装 `arrow` 可选依赖。嵌入式存储需要安装下文所述的兼容平台 wheel。

On Windows PowerShell, activate the environment with `.venv\Scripts\Activate.ps1`. Add the `arrow` extra for Arrow IPC support. For embedded storage, install a compatible platform wheel as described below.

<a id="license"></a>

## 许可证 / License

本项目采用 [PolyForm Noncommercial 1.0.0](LICENSE) 或[商业授权](COMMERCIAL_LICENSE.md)。

EEGDB 商业授权不包含 [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) 和 [PyQt6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) 的授权。分发桌面程序前，请确认已取得与分发方式相容的第三方授权，并按适用条款提供许可声明和对应源码。包含单独安装的 codec 时，应附带 [WavPack 许可声明](THIRD_PARTY_LICENSES/WAVPACK-LICENSE)。

This project is available under [PolyForm Noncommercial 1.0.0](LICENSE) or a separate [Commercial License](COMMERCIAL_LICENSE.md).

The EEGDB commercial license does not cover [PyQt6](https://www.riverbankcomputing.com/software/pyqt/) or [PyQt6-Fluent-Widgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets). Before distributing the desktop application, obtain compatible licenses for both dependencies and provide notices and corresponding source as required by their terms. For a bundle that includes a separately installed codec, include the [WavPack notice](THIRD_PARTY_LICENSES/WAVPACK-LICENSE).

<a id="desktop-gui"></a>

## 桌面图形界面 / Desktop GUI

安装 `gui` 可选依赖后运行以下命令。操作步骤、文件格式和限制见[桌面端使用指南](docs/desktop-workflows.md)。

After installing the `gui` extra, start the desktop client with this command.

```bash
eegdb-client-gui
```

在 **EEGDB Studio** 点 **Local folder** 选择一个根目录，或点 **Connect server** 登录，留空 **Database** 以列出可读数据库。双击左侧数据库进入 **Studies**，双击记录打开波形。多个数据库和 Study 可以同时打开。通过 **Annotations** 编辑科研标注，**Analysis** 分析选区，**Quality** 评定质量。导入、导出和批量质控位于数据库页。

In **EEGDB Studio**, select a **Local folder** or **Connect server**. Leave **Database** blank to discover readable databases on a server supporting the catalog handshake. Double-click a database in Explorer, then a study in **Studies**. Each study has its own waveform, annotation, analysis and quality views. Saved profiles omit passwords. Remote quality tools require HTTPS.

<a id="cli"></a>

## 命令行 / CLI

本机客户端与服务端在同一系统账户下运行时，通过 `localhost`、`127.0.0.1` 或 `::1` 连接会自动加载对应端口的公开 CA。远程连接使用系统信任的证书，或从管理员处安全取得 `ca.crt`。通过 CLI 的 `--ca-file`、桌面连接页的 **CA file**、Python 构造参数 `ca_file` 或环境变量 `EEGDB_CA_FILE` 指定 PEM 文件。HTTPS 和 TCP 都会验证主机名。迁移目标可单独设置 `--target-ca-file`。

For local clients running under the server's OS account, the client discovers the public CA by port for `localhost`, `127.0.0.1` and `::1`. Remote clients can use system trust or an administrator-provided PEM file via `--ca-file`, **CA file** in the desktop app, the Python `ca_file` keyword, or `EEGDB_CA_FILE`. Both HTTPS and TCP verify hostnames. Use `--target-ca-file` for a separate migration destination.

```bash
read -rsp 'EEGDB password: ' EEGDB_PASSWORD; printf '\n'
eegdb() {
  eegdb-client --host localhost --http-url https://localhost:8080 \
    --database default --username admin --password "$EEGDB_PASSWORD" "$@"
}

eegdb health
eegdb upload /path/to/eegdb/testdata/sample.edf --lab demo
eegdb list
read -rp "Study ID from upload: " STUDY_ID
eegdb download "$STUDY_ID" -o out.edf
unset EEGDB_PASSWORD
```

运行 `eegdb-client --help` 以获取目录, BIDS, LSL 和多研究导出命令 。

Run `eegdb-client --help` for directory, BIDS, LSL, and multi-study export commands.

两种模式默认支持断点续传。每个时间窗口上传完毕后，客户端一次保存所有通道的下一索引。恢复时逐块核对已写入的样本，包括上次未完成窗口内各通道的实际写入进度。目标已被改写时停止上传。对相同文件和目标重试时，会继续使用目标库中尚未完成的 Study。使用 `--no-resume` 从头上传，或使用 `--checkpoint PATH` 指定单文件检查点位置。`import-dir` 在个别文件失败后会继续处理其他文件，重新运行相同命令可续传未完成的文件。

Uploads are resumable by default. The client saves all channel positions once per completed time window. On retry, it verifies the stored prefix of each channel against the source, including any writes in the interrupted window, before continuing the same Study. Use `--no-resume` to start without recovery, or `--checkpoint PATH` to choose the single-file upload checkpoint location. `import-dir` continues after individual failures; rerunning the same command resumes incomplete files.

### 下载完整性与时间轴

配套的 TCP 服务端或嵌入式存储库必须支持通道区间和传输版本。下载按通道读取有效区间，读取过程中若发生样本、事件或元数据写入，客户端会中止并保留原目标文件。请等写入停止后重试。可安装 `eegdb-client[fast]` 启用原生 CRC32C。

- NPZ 中的 `ch_7` 是通道 7 的紧凑样本数组。`spans_7` 的每行是一个左闭右开区间 `[start, end)`，按顺序从数组取出 `end - start` 个值。真实的零值会保留。单位和量程按 `channel_ids` 排列。事件字段按 `event_onset` 对齐，`event_attributes_json` 每项是一个 JSON 对象。
- FIF 要求同采样率、同长度且无缺口。电压通道经过标定并转换为伏，触发码保持原值。EDF/BDF 要求所有通道可以用完整记录精确表示，缺口或时长不同的记录请用 NPZ。
- 文件中的事件相对首个样本，以微秒计。记录起点已知时，上传会加上起点，下载会减去起点。无时区的 EDF 日期按 UTC 解释。NPZ 的 `record_start_unix_us` 仅在已知时出现。
- HTTP 的 `read_channels_by_index` 只返回连续数组。稀疏查询使用 `query_channels` 获取原索引。Epoch 数据必须提供有效的 `sample_rate`，`pre_samples` 是事件对齐位置。

### 下载解码

压缩下载要求解码库和服务端的载荷版本均为 1，旧库需要重新构建。下载默认使用服务端解码。桌面发布包内置解码库。源码运行时可在 codec 仓库执行 `make codec-shared`，将 `EEGDB_CODEC_LIB` 设为生成的动态库绝对路径，再使用 `--local-decode`。本地解码模式下，`--codec` 可选择 `lz4`、`zstd`、`flac`、`wavpack`、`fast`、`balanced` 或 `smallest`，用于设置服务端批次编码。

Compressed downloads require payload version 1 on both ends. Rebuild older decoders. Downloads use server-side decoding by default. Desktop releases bundle the decoder. For source installs, run `make codec-shared` in the codec repository and set `EEGDB_CODEC_LIB` to the absolute shared library path for `--local-decode`. In local-decode mode, `--codec` sets the server batch encoding to one of `lz4`, `zstd`, `flac`, `wavpack`, `fast`, `balanced`, or `smallest`.

支持的上传格式 : `.edf` ,  `.bdf` ,  `.fif` 大脑视觉( `.vhdr` ),EEGLAB(英语: `.set` ),XDF (英语: `.xdf` )和咖喱(Curry) `.cdt` ,  `.ceo` ,  `.dap` ,  `.rs3` ,  `.rs4` ).  `import-bids` 发现 BIDS EEG 录音, 将文件名实体映射为研究属性, 并导入匹配 `events.tsv` 说明。 `upload-lsl` 按名称或类型解析 LSL 流,抓取有界限的片段,并上传为研究.

Supported upload formats: `.edf`, `.bdf`, `.fif`, BrainVision (`.vhdr`), EEGLAB (`.set`), XDF (`.xdf`), and Curry (`.cdt`, `.ceo`, `.dap`, `.rs3`, `.rs4`). `import-bids` discovers BIDS EEG recordings, maps filename entities to Study attributes, and imports the matching `events.tsv` annotations. `upload-lsl` resolves an LSL stream by name or type, captures a bounded segment, and uploads it as a Study.

需要时上传读取信号窗口。 在写入所选格式之前, 在临时磁盘备份的阵列中下载舞台批次, 因此传输内存使用不会随着全记录大小的增长而增长。 因此, 下载需要与未压缩信号数据大致相等的临时磁盘空间 。

Uploads read signal windows on demand. Downloads stage batches in temporary disk-backed arrays before writing the selected format, so transfer memory usage does not grow with the full recording size. Downloads therefore need temporary disk space roughly equal to the uncompressed signal data.

客户端通过 TCP 原样上传浮点样本。服务端统一在 Flush 时执行无损压缩。

The client uploads floating-point samples as-is over TCP. The server applies lossless compression at flush time.

远程私有 CA 示例 / Remote server with a private CA

```bash
eegdb-client --host db.example.org --http-url https://db.example.org:8080 \
  --ca-file /path/to/ca.crt --username admin --password "$EEGDB_PASSWORD" health
```

<a id="embedded-local-storage"></a>

### 嵌入式本地存储 / Embedded local storage

使用 [storage Python instructions](https://github.com/eegdb/eegdb-storage/tree/main/bindings/python) 构建平台 wheel并安装到客户端环境中,以使用本地数据库目录 :

Build a platform wheel using the [storage Python instructions](https://github.com/eegdb/eegdb-storage/tree/main/bindings/python) and install it into the client environment to use a local database directory:

```bash
python -m pip install /path/to/eegdb-storage/dist/python/eegdb_storage-*.whl
eegdb-client --backend local --storage-path ./recording-db list
eegdb-client --backend local --storage-path ./recording-db upload recording.fif
read -rp "Study ID from upload: " STUDY_ID
eegdb-client --backend local --storage-path ./recording-db download "$STUDY_ID" -o out.npz -f npz
```

本地数据库目录应由单个进程独占使用。打开前确认 EEGDB 服务端或其他客户端进程已关闭该目录。嵌入式模式直接访问本地存储。`--local-decode` 适用于 TCP 下载，本地读取已由存储库完成解码。

A local storage directory is process-exclusive. Do not open a directory that is currently in use by an EEGDB server or another client process. Embedded mode does not use server authentication. `--local-decode` is TCP-only because local reads are already decoded by the storage library.

<a id="logs"></a>

## 日志 / Logs

GUI 和 CLI 都将旋转日志写入平台用户日志目录。在 Linux 上,默认通常是:

Both the GUI and CLI write rotating logs to the platform user log directory. On Linux the default is typically:

```text
~/.local/state/EEGDBClient/log/eegdb-client.log
```

使用 `-v` 来调试级别 CLI 和文件日志, 或者 `--log-file PATH` 来选择不同的 CLI 日志文件。 日志在 5 MiB 旋转并保留三个备份。 账户密码和访问令牌从未被登录 。

Use `-v` for debug-level CLI and file logs, or `--log-file PATH` to select a different CLI log file. Logs rotate at 5 MiB and retain three backups. Account passwords and access tokens are never logged.

<a id="epoch-analysis-helper"></a>

## Epoch 分析辅助接口 / Epoch analysis helper

`EEGDBEpochs`将服务器的epoc API响应包成一个NumPy lamor形状的`(epochs, channels, samples)`,提供平均值,并可以转换为`mne.EpochsArray`.

`EEGDBEpochs` wraps the server epoch API response as a NumPy tensor shaped `(epochs, channels, samples)`, provides averaging, and can convert to `mne.EpochsArray`.

```python
from eegdb_client import EEGDBEpochs

epochs = EEGDBEpochs.from_http(
    "https://localhost:8080",
    "STUDY_ID",
    database="default",
    username="reader",
    password="ACCOUNT_PASSWORD",
    channels=[0, 1],
    event_type="stimulus",
    code="target",
    pre_ms=200,
    post_ms=800,
    reject_artifact=True,
)

average = epochs.average()
mne_epochs = epochs.to_mne()
```

您也可以使用 `EEGDBEpochs.from_server(client, ...)` 与任何执行 `query_epochs(...)` 的客户对象.

You can also use `EEGDBEpochs.from_server(client, ...)` with any client object that implements `query_epochs(...)`.

对于长音录音,斜体对齐多通道块并仅将当前块转换为熊猫或箭头:

For long recordings, iterate aligned multi-channel chunks and convert only the current chunk to Pandas or Arrow:

```python
from eegdb_client.analysis import EEGDBTrials

for chunk in client.iter_signal_chunks(
    "STUDY_ID", [0, 1], start=0, end=100_000, chunk_samples=4096
):
    frame = chunk.to_pandas()

trials = EEGDBTrials.from_server(client, "STUDY_ID", condition="target")
trial_frame = trials.to_pandas()
```

`eegdb_client.analysis.read_arrow_table(...)`在安装可选的`pyarrow`软件包时会读取服务器的Arrow IPC通道导出.

`eegdb_client.analysis.read_arrow_table(...)` reads the server's Arrow IPC channel export when the optional `pyarrow` package is installed.

<a id="http-query-helper"></a>

## HTTP 查询辅助接口 / HTTP query helper

网络上传和下载使用 TCP. 使用 `EEGDBQueryClient` 进行 HTTP 查询。 以下示例需要读取数据库的访问权限 。 使用 CLI 快速启动中的信任设置 。

Network uploads and downloads use TCP. Use `EEGDBQueryClient` for HTTP queries. The following example requires read access to the database. Use the trust settings from the CLI quickstart.

```python
from eegdb_client import EEGDBQueryClient

client = EEGDBQueryClient(
    "https://localhost:8080",
    database="default",
    username="reader",
    password="ACCOUNT_PASSWORD",
)

studies = client.list_studies()
study = client.get_study("STUDY_ID")
events = client.query_events("STUDY_ID", event_type="stimulus", code="target")
quality = client.quality_scores("STUDY_ID", channels=[0, 1], range_samples=1024)
psd = client.query_psd("STUDY_ID", channels=[0, 1], idx_start=0, idx_end=4096)

```

### 批量读取 / Batch reads

`read_channels_by_index` 通过一次 HTTP 请求读取多个通道，返回按请求顺序排列的字典。每个通道保留自己的数组长度，INT24 用 NumPy 的 `int32` 表示。需要单位、样本数或参考信息时使用 `query_channels`。索引区间左闭右开，采样率不同时相同索引不代表相同时间。

`read_channels_by_index` uses one HTTP request and returns a dictionary in request order. Arrays keep their individual lengths. NumPy represents INT24 samples as `int32`. Use `query_channels` for units, counts and reference metadata. The half-open sample range can represent different times at different sample rates.

```python
arrays = client.read_channels_by_index("STUDY_ID", [1, 0, 2], idx_start=0, idx_end=4096)
for channel_id, samples in arrays.items():
    print(channel_id, samples.dtype, samples.shape)
```

`replace_events(study_id, events)` 需要写权限，会替换整个事件表，空列表会清空全部事件。编辑时先不带过滤条件读取完整事件表，再提交修改后的完整列表。尝试替换功能时使用测试 Study。`submit_job` 和 `get_job` 需要全局管理员账户。

`replace_events(study_id, events)` requires write access and replaces the entire event table. An empty list clears it. To edit events, fetch the full event table without filters, apply the changes, and submit the complete list. Use a test Study when trying a replacement. `submit_job` and `get_job` require a global administrator account.

<a id="authentication"></a>

## 身份认证 / Authentication

服务端默认仅开启 TLS TCP 8081。客户端使用 Protobuf 提交用户名和密码，后续连接可复用令牌。会话默认不因空闲过期。`EEGDBQueryClient` 仍需要在服务端开启 `server.http_enabled`。

TLS TCP on port 8081 is the default. The client sends credentials using Protobuf and can reuse the returned token. Idle expiry is disabled by default. The separate `EEGDBQueryClient` requires `server.http_enabled: true`.

### 科研数据 / Research data

`PersonRegistry`、`Annotations`、`Datasets`、`check_duplicates` 和 `read_windows` 均可使用已连接的 `EEGDBTCPClient`。直接调用下列方法可取得 Protobuf 响应。以下示例中的 `study_id` 和 `other_id` 表示两条记录。人员登记、合并、解绑和历史操作要求管理员权限，`LOOKUP` 可供读写用户读取匿名化归属。

A connected `EEGDBTCPClient` returns typed Protobuf responses. The example uses two existing studies. Lookup is available to read and write accounts as a database-scoped pseudonym. Identity mutations and history require an administrator.

```python
person = client.person("LOOKUP", study_id=study_id)
versions = client.annotation("HISTORY", study_id=study_id).versions
duplicates = client.duplicates([study_id, other_id], mode="both")
datasets = client.dataset("LIST").datasets
windows = client.windows([
    dict(study_id=s, channels=[0], idx_start=0, idx_end=256)
    for s in (study_id, other_id)
]).windows
```

[操作与权限 / Operations and permissions](https://github.com/EEG-DB/eeg-db/blob/main/docs/TCP_PROTOBUF_V1.md#research)

<a id="build-standalone-app"></a>

## 构建独立桌面程序 / Build standalone app

Linux:

```bash
chmod +x scripts/build_linux.sh
./scripts/build_linux.sh
# Output: dist/EEGDBClient/
# To build inside a virtual environment:
PYTHON_BIN=.venv/bin/python ./scripts/build_linux.sh
```

macOS:

```bash
chmod +x scripts/build_macos.sh
./scripts/build_macos.sh
# Output: dist/EEGDBClient.app and dist/EEGDBClient-macos-<arch>.zip
```

macOS脚本默认情况下应用了临时的hoc签名. Set `MACOS_SIGN_IDENTITY`为开发者ID应用程序身份进行发布签名;苹果公证仍需要免费公开下载.

The macOS script applies an ad-hoc signature by default. Set `MACOS_SIGN_IDENTITY` to a Developer ID Application identity for release signing; Apple notarization is still required for a warning-free public download.

Windows:

```powershell
scripts/build_windows.ps1
```

Windows安装器脚本为`scripts/eegdb_client.iss`. 构建独立应用时，可通过 `EEGDB_CODEC_LIB` 指定要打包的本地解码库。

The Windows installer script is `scripts/eegdb_client.iss`. Set `EEGDB_CODEC_LIB` at build time to bundle the local decoder.

<a id="related"></a>

## 相关项目 / Related

- [EEGDB server](https://github.com/eegdb/eeg-db)
- [eegdb-codec](https://github.com/eegdb/eegdb-codec)
- [eegdb-storage](https://github.com/eegdb/eegdb-storage)
- [go-edflib](https://github.com/eegdb/go-edflib)


## 脑磁 FIF / MEG FIF

远程 TCP 和本地存储都支持含磁强计、梯度计和同步 EEG 或触发通道的 FIF。MEG 录音按 MNE 读出的物理值保存为 FLOAT64，磁强计和梯度计分别使用 T 和 T/m。用 `upload` 导入，以 `download STUDY_ID -f fif -o recording_meg.fif` 导出。NPZ 也会保存通道类型、单位和采集元数据。

Both remote TCP and embedded storage accept FIF recordings containing magnetometers, gradiometers, and synchronized EEG or trigger channels. MEG recordings preserve MNE's physical values as FLOAT64, using T for magnetometers and T/m for gradiometers. Import with `upload` and export with `download STUDY_ID -f fif -o recording_meg.fif`. NPZ exports also include channel types, units, and acquisition metadata.

导出的 FIF 保留采样、注释、线圈类型、传感器位置和方向、坏道、头部数字化点及设备到头坐标变换。原始厂商文件、SSP 投影和补偿矩阵需要独立归档。

The exported FIF preserves samples, annotations, coil types, sensor positions and orientations, bad channels, digitization points, and the device-to-head transform. Archive the original files separately when vendor fields, SSP projectors, or compensation matrices are required.
