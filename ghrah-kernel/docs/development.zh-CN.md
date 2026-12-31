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

## 分形只读契约的独立验收

[分形样本 v1](../../contracts/kernel/fractal/v1.json)与原有的 88 帧向量分别锁定。A 组覆盖旧引用和 SDK 调用，B 组约束单跳，C 组约束连续派生、独立撤回和原号查证。三个读取器校验相同原文的 SHA-256。更新样本须另立版本并同步复核预期。独立 Node 测试由交付脚本复制测试输入，运行包不带样本。Rust 测试另需显式提供原文路径 `GHRAH_FRACTAL_VECTORS`。

在本仓根目录准备测试环境，指定受信 Rust 候选目录、从独立来源锁定的回执摘要和一份尚不存在的输出文件。

```sh
uv run --offline --no-sync python -B -m pytest -q contracts/kernel/fractal
node --test ghrah-kernel-node/test/fractal.test.mjs
uv run --offline --no-sync python -B ghrah-kernel/tests/fractal_baseline.py \
  --vectors contracts/kernel/fractal/v1.json --candidate "$CANDIDATE" \
  --receipt-sha256 "$RECEIPT_SHA256" --out "$RESULT"
```

进程对照用 Python SDK 分别连接两种内核。它核验普通引用的两次独立拒绝、每次只发一个 open、两路独立根授权的撤回和进程清理。尚未执行的场景列在 `untested`。即使样本读取和基线都通过，`fractal_read` 仍为 `not_verified`。启用关系派生须另验真实接纳、调用和撤回。

## 启用受限的局部读取

默认关闭。受信宿主启动配置中的 `fractal_read_v1` 为至多 64 条选择，按来源服务、方案和单段键去重。下面的试验仅授权一次继续解析和一次读取。动作名须由装配方依据目标服务契约审核，内核匹配确切动作，无法推断业务副作用。

```json
{
  "fractal_read_v1": [
    {"source":"root","scheme":"tree","key":"next","target":"module","target_scheme":"tree","contract":"tree/v1","actions":[],"derive":true},
    {"source":"module","scheme":"tree","key":"child","target":"leaf","target_scheme":"tree","contract":"tree/v1","actions":["read"],"derive":false}
  ]
}
```

Python 调用端的 `hello` 和各提供端的 `Provider` 显式传 `accept_fractal=True`，Node 对应 `acceptFractal: true`。普通打开根对象时提供端还须返回 `derive: true`。调用端用 `await client.openat(base, "next", generation=1, contract="tree/v1", actions=[], derive=True)` 获取中间回执。再以其 `handle_id` 为父引用，选择 `child`、当前接纳代和 `actions=["read"]`，省略 `derive`。每次仅发送一个 `open`，最多两跳。逐个关闭取得的引用，任何失败均不可回退到命名根重试。

来源的打开处理器在 `context.fractal.mode` 为 `resolve` 时用原对象、主体、键、契约与接纳代复核本地关系。返回 `admitted` 及确切的 `scheme_id`、`domain_id`、`generation`、`grant_id` 和最多 512 字节的非敏感 `path`。目标处理器在 `target` 模式下复核来路，再直接签发对象。不同授权分支须使用独立且稳定的许可标识，重新接纳递增代次。已安装的子引用可以在关闭父引用后继续使用。引导方按来源方案、许可标识和代次撤权会阻断相关子引用及副本，目标自身的许可也独立生效。

[受控服务](../tests/_mechanism/fractal_service.py)和[进程用例](../tests/test_fractal_live.py)展示发放、派生和清理。使用带此能力的 Linux 候选在仓库根执行下列命令。输出文件须为新路径，回执摘要使用构建方已核准的值。

```sh
uv run --offline --no-sync python -B ghrah-kernel/tests/fractal_live.py \
  --candidate "$CANDIDATE" --receipt-sha256 "$RECEIPT_SHA256" --out "$NEW_RESULT"
```

该命令另验 Python 与 Node 作为调用端和末端提供者的组合。管理与发现验证见下节，发行选择仍由发行仓负责。

[动态进程用例](../tests/test_fractal_dynamic.py)与上述命令一同执行。保留同一个引导会话和调用会话，延迟登记末端服务，并分别在两条来路接纳。占满 16 个调用名额后撤回排队的第 17 笔，核对未派发。另在目标签发后尚未安装、读取已经派发时撤权，检查迟到回收与交付状态。中间服务在业务进行中退出并确认回收后，旧选择和副本失效。同名新服务须重新接纳，旧实例的迟到撤回不能影响新实例。结果中的 `dynamic.withdrawals` 分开记录宿主确认、内核确认与末端余额核实的单调时钟读数。它们仅供同一次运行内排序。

## 受管接纳与发现

一个直接宿主管理自己的局部关系。引导方持有登记回执并负责撤权。受限管理者可以接纳明确授权的根位置。使用者只能沿原父引用逐跳打开。管理者和使用者都不能把正文里的句柄号、主体或任意撤权选择器交给宿主代办。

### 配置与接入

在上面的启动选择中为需要预留的每个键显式增加 `grants`。例如将第一条改为下列记录。

```json
{"source":"root","scheme":"tree","key":"next","target":"module","target_scheme":"tree","contract":"tree/v1","actions":[],"derive":true,"grants":["A-next","B-next"]}
```

每条选择允许 1 至 64 个许可号，同来源服务与方案内不能重复，禁止使用 `root` 或与对象许可共用。省略字段保留原读取行为，不能在该键通过新管理接口接纳。旧内核不识别有此字段的配置。沿用 14 个 ABI 入口。启动选择、提供者和双方会话都要启用局部派生。直接宿主自己的 `connect_worker` 也要传 `accept_fractal=True`。

1. 直接宿主在绑定后为实际方案和作用域创建一个[接纳表](../src/ghrah_kernel/integration/admission.py)。受信 `Candidate` 明确来源、键、关系许可、目标契约与局部路径。来源标识 `branch` 应包含稳定的公开对象身份和对象代。独立来路使用独立的标识和许可。为下层位置指定 `nested=True`。每表最多 256 个位置。
2. 每次签发父对象时用 `Origin.from_open(branch, ctx)` 记录内核交付的来路，按真实 `provider_object_id` 保存到关闭为止。收到 `resolve` 时以该来源调用 `table.resolve(ctx, origin, key)`。管理和发现动作分别交给 `await table.manage(ctx, data)` 和 `table.discover(ctx, origin)`。完整装配见[进程样本](../tests/_mechanism/vector_service.py)。表在同一签发实例内跨越零句柄时段，重启后须按新实例重建。
3. 默认只有配置的引导主体在方案根上管理。额外的 `managers` 按真实主体、管理对象编号限定可接纳的根来源，须由提供者独立授权并保持管理对象身份稳定。下层接纳由引导方提供上游接纳回执，解析和发现都要匹配实际签发者、许可和代次。列举资格 `viewers` 和读取资格 `readers` 独立。发现只返回管理契约、快照修订和可见键的接纳代，不能用来指定目标。调用端仍需通过 `openat` 复核当前选择。

[Python 调用端](../src/ghrah_kernel/admission.py)使用明确的登记回执。下例中 `source`、`target` 是引导会话取得的两个注册结果，`parent` 是读取方已打开的父引用。

```python
from ghrah_kernel.admission import AdmissionManager, discover

manager = AdmissionManager(
    control,
    source["scheme_handles"]["tree"],
    source["scheme_refs"]["tree"]["scheme_id"],
    "A",
    "next",
    "A-next",
)
receipt = await manager.admit("attach-1", target["scheme_refs"]["tree"], 1)
assert await manager.lookup("attach-1") == receipt
view = await discover(reader, parent)
assert view["keys"]["next"] == 1
report = await manager.withdraw("detach-1", 1)
```

[Node SDK](../../ghrah-kernel-node/src/admission.mjs)导出 `AdmissionManager` 和 `discover`。用 `new AdmissionManager(caller, handle, {issuer, branch, key, grant_id})` 绑定位置，对受限对象调用 `admit`、`lookup`。从提供者回调发起同步请求须传 `{context}`。见[实际调用](../../ghrah-kernel-node/tools/fractal-worker.mjs)。许可撤权只由 Python 引导会话执行。

### 提交与失败处理

- 接纳用受限 `invoke → wait → close`。同一受信管理身份在本表内按操作号查证。同号同参返回原回执，同号异参拒绝。已撤回的历史成功不能恢复绑定。表内最多保留 1,024 份操作回执，接纳前同时为撤回和确认留位。达到上限拒绝新接纳，不淘汰历史。操作号最多 128 字节，撤回最多 120 字节，`/confirm` 为确认保留后缀。
- 宿主发布前通过自身的受管连接提交 `revoke` 的 `reserve_basis` 选择器。两种内核在同一提交点核对来源实例、键、许可、精确目标域与方案、契约和代次。首次为 1，只允许撤回后递增一代。持有预留本身不授予读取权。实际打开再次匹配预留，未预留的提供端即使回答 `admitted` 也不能绕过。失败在占位前返回。若预留回执不明，位置保持未发布，须按原号同参核对，不得换号抢占。未写入失效代的占位随签发方案最终回收释放。
- 引导方按原接纳代停止发现和解析，核对宿主回执后按预先绑定的依据撤权，再确认结束。若中途失联，不能宣告旧引用已失效，按同一撤回号、同一代恢复。重试返回本次内核回执。迟到的旧代撤权不能清除新代预留。
- 许可与域合计 256 个位置。诊断项 `revocation_slots` 是实际占用，`revocation_reservations` 是有效预留数，`revocation_tombstones` 是已有失效记录数。换代可同时拥有旧代墓碑和新代预留，两项不能直接相加。预留本身不推进 `revocation_revision`。
- 上节的 `fractal_live.py` 另跑[并发管理用例](../tests/test_fractal_admission.py)。两个主体先竞争同一位置，再让两个独立宿主在屏障后争用 2、1、0 个剩余位置。逐端核对同号重试、拒绝后不可解析、满额普通撤权被拒、已接纳关系撤回与换代。比较获准总数和最终占用，竞争胜者不要求相同。另由 Node 管理对象完成接纳、查证和读取。

## 分形向量逐例签收

Linux 上运行[逐例对照](../tests/fractal_parity.py)。使用与上节相同的受信候选和独立取得的回执摘要，输出目录必须尚不存在。常规 pytest 回归自动运行 Python 侧的 26 例。双端签收须执行下列命令。

```sh
uv run --offline --no-sync python -B ghrah-kernel/tests/fractal_parity.py \
  --candidate "$CANDIDATE" --receipt-sha256 "$RECEIPT_SHA256" --out "$MATRIX_OUT"
```

每例独立启动 Python、Rust 各一个内核进程，核对实际进程映像。场景执行器只读取输入与关系，结束后才对照 [v1 原文](../../contracts/kernel/fractal/v1.json)的九个预期字段。两端都通过且撤权回执一致时才签收。查看 `summary.json` 和按样本编号保存的记录。进程异常、跳过、缺项或差异均不能通过。旧行为脚本仍只跑两例，跨语言及动态重启另由 `fractal_live.py` 覆盖。

- `trace` 记录本次 SDK 操作发出的 ABI 请求。并发关闭父引用的调用单列在 `facts.concurrent`。提供者日志 `events` 中 `window` 标出的左闭右开区间用于统计本次业务派发。旁支读取和回收另行复核。
- `resolved` 要求目标实际收到带来路的打开请求。`installed` 表示至少一跳已成功安装。第二跳失败时保留第一跳回执。迟到回收按暂停签发的对象编号和实际关闭记录核对。
- 命名挂载使用命名服务的 `replace_bindings`。接纳、发现、原号查证和撤回使用生产接纳表。容量用例先预留旁支，再写入 255 条独立墓碑并核对内核计数。新申请失败后仍能撤回旁支。多管理者争用另见上节。

### 撤权确认和对象归还

`cleanup_pending` 只表示本次撤权是否使至少一个外部提供者的非根对象失去最后一个活句柄。已派发或排队调用仍在借用时也返回 `true`。只撤去副本且仍有有效引用、没有活句柄、重复撤回或只涉及内置对象时均返回 `false`。其他异步维护任务不影响该值。撤权的生效点、提供端收到关闭请求和最终归还是独立事实，清理完成仍须核对签发与归还记录。
