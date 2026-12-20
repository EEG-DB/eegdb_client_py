<a id="eegdb-python-客户端代码调用链"></a>

# EEGDB Python 客户端代码调用链 / EEGDB Python client code call chain

本文说明 Python 客户端的上传、下载、网络调用和 GUI 线程流程。安装与使用见 [项目 README](../README.md)。

This document describes how the Python client uploads, downloads, web calls and GUI threading processes. See [项目 README](../README.md) for installation and use.

<a id="1-入口"></a>

## 1. 入口 / 1. Entry points

- GUI：`app.py` → `eegdb_client.ui.main_window.run_app`
- 模块入口：`python -m eegdb_client` → `eegdb_client/__main__.py`<br>Module portal: `python -m eegdb_client` <unk> `eegdb_client/__main__.py`
- CLI：`eegdb_client/cli.py` 分派 health、upload、list、download<br>CLI: `eegdb_client/cli.py` Assignments health,upload, list, download
- 库调用：直接使用 `EEGDBTCPClient`、`EEGDBQueryClient` 或 `EEGDBEpochs`<br>Library Call: Directly using `EEGDBTCPClient`, `EEGDBQueryClient` or `EEGDBEpochs`

<a id="2-文件上传"></a>

## 2. 文件上传 / 2. Uploading documents

```text
CLI/GUI 选择文件
  → readers.edf_reader / fif_reader / cdt_reader
  → models.SourceFile
      ├── ChannelDef 列表
      ├── 按窗口读取各通道数据
      └── Event 列表
  → upload.pipeline.upload_source_file
  → TCP create_study
  → TCP write_batch（按时间窗、逐通道）
  → TCP write_events
  → TCP flush_study
```

上传按时间窗交错通道，而不是先传完整通道 0 再传通道 1。这样服务端 MemTable flush 得到的块形状与多通道时间查询一致。混合采样率文件会按通道采样率换算窗口。

Uploads are staggered by a time window instead of sending complete channels 0 and pass channel 1. This way the service receives a block shape that corresponds to multi-channel time queries. Mixed sample rate files convert windows using route sampling rates.

<a id="3-tcp-请求"></a>

## 3. TCP 请求 / 3. TCP request

```text
业务方法构造 Envelope oneof body
  → _exchange
  → _request 填 protocol_version/request_id/database_id
  → _write_envelope 序列化并添加 EDB 帧头、长度和 CRC32C
  → socket
  → _read_envelope 校验长度、CRC、协议版本
  → _exchange 校验 request_id/database_id 和 error_response
```

连接前先通过全局 HTTPS 登录接口提交账户密码，取得会话 token。TCP 使用 TLS；发送 handshake 后若服务端要求认证，客户端在 `AuthRequest.access_token` 中提交该 token。

The client obtains a session token through HTTPS login before connecting. TCP uses TLS; sends handshake and if the service requires authentication, the client submits this token in `AuthRequest.access_token`.

<a id="4-下载"></a>

## 4. 下载 / 4. Downloads

```text
download.fetcher
  → get_study 获取通道和总范围
  → 分批 read_batch
  → 可选 read_compressed_batch + codec_local
  → writers.edf_writer / fif_writer / npz_writer
```

下载默认由服务端解码。可选本地解码需要单独提供兼容的 `eegdb_codec` Python 包。

Downloads are decoded by the service. Optional local decoding requires a single compatible `eegdb_codec` Python package.

<a id="5-http-分析查询"></a>

## 5. HTTP 分析查询 / 5. HTTP Analytical Query

```text
EEGDBQueryClient
  → 业务方法生成 /api/v1/... 相对路径
  → _request 插入 /databases/{database} 作用域
  → urllib.request
  → JSON 响应
```

Epoch 还可通过 `EEGDBEpochs.from_http` 或 `from_server` 获取，结果组织为 `(epochs, channels, samples)` NumPy 数组，并可转换成 MNE `EpochsArray`。

Epoch can also be accessed by `EEGDBEpochs.from_http` or `from_server`, with the result being `(epochs, channels, samples)` NumPy array, which can be converted to MNE `EpochsArray`.

<a id="6-gui-线程关系"></a>

## 6. GUI 线程关系 / 6. GUI Thread Relationship

`ui/pages/` 只管理界面状态和用户输入，耗时的连接、上传、查询和下载交给 `ui/workers.py` 中的后台 worker，完成后通过 Qt signal 更新页面，避免阻塞 UI 事件循环。

`ui/pages/` only manages interface status and user input. Time-consuming connections, uploads, queries and downloads are sent to the back of `ui/workers.py` for workker, which updates the page through Qt signal to avoid blocking the UI event cycle.

<a id="7-生成文件"></a>

## 7. 生成文件 / 7. Generating files

`eegdb_client/protocol/v1/protocol_pb2.py` 来自服务端 Protobuf schema，不应手工编辑。协议升级时必须同步服务端 schema、Go/Python 生成物和帧兼容性测试。

`eegdb_client/protocol/v1/protocol_pb2.py` is from a service provider Protobuf Schema, and should not be edited manually. The protocol upgrade must synchronize the service's schema, Go/Python generator and frame compatibility tests.
