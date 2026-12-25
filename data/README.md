# 本地输出目录

[Studio](../docs/studio.md) 在这里读取 `profiles/live-v1/`，可选的本机脚本包放在 `profiles/local-ai/`，在 Studio 中导入的脚本副本放在 `studio-ai/`。默认回放写入 `simulations/studio/`。这些文件与个人 `.env` 一样仅留在本机。

本文件保证全新克隆后即有可用的输出目录。除本说明以外，本目录的内容默认不进 Git。

- 在本仓库运行示例会写入 `simulations/`，用 `--output` 指定的回放示例写入 `viewer/`。
- 由其他项目调用时，输出路径由调用方传入。引擎不会把原始数据复制回此仓库。
- 结果文件不会自动覆盖。复跑前使用新的文件名，或为本次实验创建专属目录。
