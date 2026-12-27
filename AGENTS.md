# 内核协作约定

- 在 `main` 维护 Python 内核、两端 SDK、命名服务、共同契约与进程联验。`migration/kernel` 保留导入时的文件和历史。提交用中文说明并签名。
- 生产代码在 `ghrah-kernel/src` 和 `ghrah-kernel-node/src`。系统包配方在 `ghrah-kernel/ghrah`，命名服务从组件声明导出。不得引用相邻工作树或把测试输入打入运行包。
- 契约在 `contracts/kernel`。变更须复核两端样本、失败反例、兼容范围和来源锁。Rust 只接收显式指定的外部受信制品。禁止在测试里自行构建或回退。
- 先跑 [本地验证](README.md)，再运行 `uv run ruff check .`、`uv run ruff format --check .`、`uv run python ghrah-kernel/tools/check_file_lengths.py`。Python 公开接口写类型和中文文档字符串，生产代码和工具每文件最多 600 行，测试最多 800 行。
- 交付按[开发说明](ghrah-kernel/docs/development.zh-CN.md)从干净检出复建。相同版本、修订和目标的系统包必须字节一致。独立交付不改变发行仓的来源锁。
