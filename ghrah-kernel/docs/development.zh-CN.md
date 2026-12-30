# Kernel 与 SDK 的独立交付

从同一份协议样本分别构建 Python 和 Node 工程。两端可以独立验收。一起交付时，测试还会让安装后的 Node Caller 连接运行中的 Python Kernel，在同一命名空间打开根路径并调用 `inspect`，核对两端读取的结果。

## 准备输入

在 Linux x86_64 上使用 CPython 3.15.2、uv、mei、MXC 1.3.0 的 `lxc-exec`、Bubblewrap、Node 26 和 pnpm 12。把 `python3.15`、`mei` 和 `lxc-exec` 加入 PATH。离线缓存需要覆盖 Python 工程的 `uv-build-constraints.txt` 和 `tools/test-linux-x86_64.txt`、Node 的 `pnpm-lock.yaml` 和 TypeScript 5.9.3。首次准备时可在临时环境用 uv 安装两份依赖清单，在独立 Node 工程用 pnpm 安装冻结依赖并在临时消费工程安装 TypeScript。

下列命令在源码仓根目录运行。正式交付用干净的 Git 检出。对未提交的变更试构建时，用 `--development` 标记开发快照。

```sh
mkdir -p dist
uv run --no-project --offline --python 3.15.2 python -I -B \
  ghrah-kernel/tests/_kernel_vectors.py --export dist/kernel-vectors-v1.json
uv run --no-project --offline --python 3.15.2 python -I -B \
  contracts/kernel/deliver.py --vectors dist/kernel-vectors-v1.json \
  --python ghrah-kernel --node ghrah-kernel-node --out dist/kernel-sdk
```

使用新输出路径，已有文件不会被覆盖。可单独传 `--python` 或 `--node`，路径可以指向分别检出的独立工程。这样只验收指定的一端。交付目录包含所选工程的制品、向量包和 `receipt.json`。用回执中的 SHA-256 核对收到的文件。Python 还提供 mei 的 `build.json` 和由 `component.toml` 导出的 `names.toml`。Linux 系统包将该定义安装到 `services/names.toml`。

## 协议样本与兼容范围

向量包是一个 UTF-8 JSON 文件。`schema` 表示归档格式，`version` 表示整套样本版本，`profile` 标识线协议。每个文件保留逻辑名、原始文本与 SHA-256。v1 共 8 个文件、88 个命名帧，包含共享映射与 RPC 的正常、错误和未协商判例。两端按逻辑名排序后，对每行「名称、一个空格、文件摘要、LF」拼接的字节计算总摘要。变更样本须复核兼容性并发布新版本。

交付方从 `contracts/kernel/vectors-v1.json` 指定的原件导出。源码测试默认查找该清单。独立测试将环境变量 `GHRAH_KERNEL_VECTORS` 指向交付文件的绝对路径。显式文件缺失或不兼容时立即失败。运行 `uv run --no-sync pytest contracts/kernel/test_vectors.py` 可对两端同时验证错误版本、重名、缺件、内容损坏和混用样本。

| 能力 | Python Kernel 与 SDK 0.1.0a0 | Node SDK 0.1.0-alpha.0 |
| --- | --- | --- |
| mechanism-e1 帧与普通内联 RPC | 编解码、真实调用 | 编解码、Caller 调用，Provider 端口测试 |
| shared_mapping v1 | Linux、macOS 和 Windows 的受管进程协商共享映射 | 校验帧与契约，未启用共享映射传输 |
| rpc_payload v1 | 按句柄和动作预算分别切换请求与结果 | 校验引用，拒绝未协商的请求和结果 |
| 类型 | wheel 保留 Python 源码内类型标注 | ESM 根入口随 tgz 提供 TypeScript 声明 |

以上联合验收覆盖 Linux x86_64 上的 Python 实现。其他内核后端和原生平台需要独立验收。Node 包通过本地 tgz 安装，保留私有包设置。

## 受管 Python 进程的共享映射

[Python 宿主补充契约](../../contracts/kernel/shared-mapping/v1/python-hosts.json)列出三个本地后端。跨语言 v1 向量仍使用原 Linux 样本，帧字段和版本保持兼容。Rust 宿主和 Node SDK 的支持范围不变。

内核使用 `GHRAH_SHARED_MAPPING=1` 开启正式协议。调用端须同时声明 `accept_shared_mapping=True` 和所需的 `rpc_payload_directions`，提供端通过 `rpc_payload_actions` 按动作声明方向。核对握手中的后端、接纳代和打开句柄回执中的 `mapped_directions`。编码后恰好放得下的正文仍内联，超过两跳预算中较小的一个才使用映射。未协商的方向保留原帧上限。提交回执丢失时只能查询原调用。

- Linux 继续原地封印 memfd。macOS 通过私有 Unix 套接字核对用户、进程和令牌，交付已经删除路径的文件描述符。Windows 通过命名管道核对目标进程后复制受限 Section 句柄。
- macOS 和 Windows 将有效前缀复制到独立只读快照，冻结结束后重新核对授权。复制期间会同时占用暂存和快照空间。SDK 在视图存活期间持有文件描述符或 Section 句柄。自行释放锁或绕开 SDK 单独保留原生视图超出租约证明范围。
- 单独设置 `GHRAH_WINDOWS_MAPPING=1` 保留 Windows 旧窗口。正式协议启用时，只有显式设置 `GHRAH_SHARED_MAPPING_LEGACY=1` 才同时接纳旧端。macOS 和 Windows 只向受管端开放窗口。

在各原生平台执行下列测试。Linux 另测非阻塞端点，Windows 使用原生命名管道与受管子进程。跨平台模拟只覆盖可复用的逻辑。

```sh
uv run --all-packages --locked pytest -q -W error ghrah-kernel/tests/test_mapping_backends.py ghrah-kernel/tests/integration/test_rpc_payload_process.py ghrah-kernel/tests/test_windows_mapping.py
```

## 相关文档

- [Kernel 简介](../README.zh-CN.md)

## Linux 原生内核进程对照

在本仓根目录运行。按 [管理器输入锁](../../contracts/kernel/parity/v1/manager.lock.json) 取得独立管理器的 Linux 修订 14 wheel 和同一提交的 `tests/fixture_manifest.py`，把两个文件直接放入 `$MANAGER_INPUTS`。执行前后均核对摘要，管理器仅供测试进程装配启动输入。

接收方从独立受信批次取得回执摘要。程序和原始回执可以来自同一归档，禁止从待验归档自行推导受信值。程序文件名为 `ghrah-kernel-rs`，须保留回执指定的执行权限。每次指定不存在的输出目录。

```sh
uv run --all-packages --locked python -B ghrah-kernel/tests/kernel_parity.py \
  --manager-inputs "$MANAGER_INPUTS" \
  --rust-binary "$BATCH/ghrah-kernel-rs" --rust-receipt "$BATCH/receipt.json" \
  --rust-receipt-sha256 "$RECEIPT_SHA256" --out "$OUT"
```

程序不依赖 Cargo 或原生源码。退出码 0 表示通过，1 表示仍有差异，2 表示输入、基线或执行无效。检查 `inputs.json`、`summary.json` 和两端独立的 `*-observations.json`。外部候选只用于测试，不参与安装和生产引导。
