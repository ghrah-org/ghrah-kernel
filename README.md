# ghrah-kernel

本仓维护 [Python 微内核及 SDK](ghrah-kernel/README.zh-CN.md)、[Node SDK](ghrah-kernel-node/package.json)、[共同协议样本](contracts/kernel/vectors-v1.json)、命名服务和双内核联验。Rust 宿主由 ghrah-kernel-rs 独立构建。服务管理器负责安装代的启动输入，发行仓决定使用哪个制品。

## 本地验证

在 Linux x86_64 上使用 Python 3.15.2、uv、Node 26 和 pnpm 12。在仓库根目录运行下列命令。离线环境需先备齐两个锁文件指定的缓存。

```sh
uv sync --all-packages --locked
pnpm --dir ghrah-kernel-node install --frozen-lockfile --ignore-scripts
uv run --all-packages --locked pytest -q -W error ghrah-kernel contracts/kernel
pnpm --dir ghrah-kernel-node test
```

[独立交付与进程对照](ghrah-kernel/docs/development.zh-CN.md)介绍如何导出样本、制作 wheel、tgz 和系统包，以及如何用外部 Rust 程序运行进程测试。系统包修订 12 保持 Python 启动方式。SDK 仍沿用原版本号，交付和回放需核对回执中的摘要。

## 分形只读派生

Python 和 Node SDK 通过现有的 `open` 提供 `openat`，保留 14 个 ABI 入口。默认关闭。受信启动配置、会话、来源和目标均须明确允许。每次选择一个局部键，最多连续两跳。撤回上游许可后，相应分支和副本失效，其他独立授权仍可用。

[受管接纳与发现](ghrah-kernel/docs/development.zh-CN.md#受管接纳与发现)由直接宿主裁决。两套内核为明确指定的关系预留撤权位置。Python、Node 管理端都可用受限引用接纳和查证，许可撤权仍交给引导会话。

参见[启用示例与双内核联验](ghrah-kernel/docs/development.zh-CN.md#启用受限的局部读取)。[26 例分形样本](contracts/kernel/fractal/v1.json)单独锁定，三端读取样本与[逐例运行时签收](ghrah-kernel/docs/development.zh-CN.md#分形向量逐例签收)分别记录。

## 跨语言联验

用安装了受验 Python 内核和服务管理器 wheel 的专用解释器运行。下列输入由受信批次提供，包含 wheel 与 tgz 所在目录、安装 Node 包的独立消费工程、Go 探针、Rust 程序与回执、以及记录各项摘要的 SDK 锁。锁的受信摘要应来自交付方签名清单。

```sh
for backend in python rust; do
  for mode in threaded nonblocking; do
    "$PYTHON" -IB scripts/verify_rpc_interop.py \
      --dist "$DIST" --node "$NODE_PROJECT" --go "$GO_PROBE" \
      --candidate "$BATCH" --lock "$SDK_LOCK" --lock-sha256 "$SDK_LOCK_SHA256" \
      --backend "$backend" --mode "$mode" --out "$OUT/$backend-$mode.json"
  done
done
```

旧安装代的兼容性由代内解释器运行 `scripts/verify_kernel_consumers.py` 验证。两种测试共享 [消费者样本](scripts/kernel_consumers)。安装代、Go 探针和受信制品均由调用方显式提供。

## 许可与署名

本仓项目源码采用 [Apache-2.0](LICENSE)。[REUSE.toml](REUSE.toml) 沿用原仓的版权声明，文件头和相邻 `.license` 文件中的明确标注优先。外部依赖和随附材料各自保留上游许可。

本仓的 Git 历史保留了 chenxya、AndrewY、pen-duo 的署名。完整贡献记录见 `git log`。此处按历史记录致谢，版权归各自权利人所有。

Python 包保留[许可正文](ghrah-kernel/LICENSES/Apache-2.0.txt)，Node SDK 随附[同一许可](ghrah-kernel-node/LICENSE)。
