# 手动观测归档的离线复核

`tools.check_observation_archive` 只核对 **DE calibration evidence v1** 交换目录的文件、图包索引及最终观测表引用。它没有导入、修复、训练或写回功能。请在可信的仓库根目录运行，指定本机静止的只读副本。

```sh
python -B -E -S -m tools.check_observation_archive <directory> --build <game-build> --manifest-sha256 <trusted-digest>
```

两个选项均可省略。`--build` 匹配清单内的十进制 `versions.game_build`，不检测游戏安装。`--manifest-sha256` 验证清单原始字节，建议使用从独立可信渠道获取的完整 64 位十六进制摘要。清单不列自身，未指定摘要时，内部一致性无法识别整包连同清单一起替换。即使提供摘要也不认证采集者身份。

## 如何读结果

- 退出码 0 和 `ARCHIVE_INTEGRITY_ONLY` 表示归档与引用两层均通过。退出码 1 与 `FAILED` 给出首个固定错误代码。标准输出只含 JSON 汇总，不回显目录、文件名、账号、文本、时间或散列。
- `archive_integrity` 覆盖清单、顶层文件、ZIP 成员及图包索引。`references_verified` 另查最终表的每条引用、来源与时序。文件完整但表格引用异常时，前者可为真，后者仍为假。计数中的 `top_files` 不含清单本身。仅最终表贡献 `references`，`indexed_images` 还可包括历史裁图及未引用图片。截图条数不能当作独立对局数。
- `strict_intake` 恒为 `not_run`，`game_semantics` 恒为 `unknown`。`calibrated`、`compatibility_verified`、`training_eligible` 恒为假。[原有严格入库预检](observation-intake.md)的格式、判定与结果保持独立。归档复核成功不能撤销该预检的失败，也不能授权任何正式标定或训练。

## 本工具接受的交换格式

1. 平铺目录至少含 `manifest.json`、`observations.csv`、`README.md`。清单使用 `format`、`versions.game_build` 正整数、`observations` 正整数及 `files` 数组。每项严格使用 `path`、`bytes`、`sha256`，列全除清单外的顶层文件与每个 ZIP 成员。顶层允许小写后缀 `.md .json .csv .jpg .png .zip`。若有 `00-provenance.json`，其对应字段应与 `versions` 一致。其余附表、说明、未随包交付的私有原件声明不参与逐条引用核对。文件清单以外的路径声明不会被读取。
2. 成员写作 `pictures.zip!/alpha.jpg`。目录、软链接、重解析点、硬链接、重复名称或大小写冲突均拒绝。每层名称限 ASCII 字母、数字、下划线、短横线和内部点，最多 128 字符，不含连续点或 Windows 设备名。只接受无注释、无附加字段、无加密、无数据描述符的单卷普通 ZIP，压缩方法为存储或 Deflate。核对各层长度与 SHA-256、中央目录、连续本地记录、数据终点与 CRC。仅流式读取，绝不解包到磁盘、解码图片或运行脚本。
3. 每个图包仅含 JPEG 文件与 `index.json`。单图可使用一个对象，多图使用数组。每条用唯一 `tag` 对应 `<tag>.jpg`，带 `utc` 以及正整数 `width`、`height` 或裁图矩形列表 `rect_xyxy`。尺寸及坐标上限 32768，每个裁图条目最多 64 个矩形。元数据只核对形状，不验证图像内容和尺寸。独立文本包仅接受同名配对的非空 `.per` 和空 `.ai`。全包唯一允许重复摘要的是这些空入口，且不可作为截图引用。
4. 最终 CSV 使用[严格工具的 11 列及列序](observation-intake.md)，来源固定 `DE UI`，引用必须唯一且精确命中已核对的索引。索引内及最终表各自按 UTC 严格递增。时间使用 `YYYY-MM-DDTHH:MM:SS[.ffffff]Z`，允许 1 至 6 位小数，按时刻比较。游戏秒使用非负整数，同一局内已知值严格递增，`unknown` 单独计数且不补值。UTC 不能替代游戏时钟。
5. 解析的 JSON、最终 CSV 限 UTF-8，可有 BOM。上限为 128 个顶层文件（含清单）、2048 项清单记录、每包 512 个成员和 128 KiB 中央目录。单个顶层文件限 32 MiB，单个成员限 16 MiB，解析的单份元数据限 1 MiB。顶层列出文件合计限 256 MiB，所有成员未压缩合计限 512 MiB。超出这些格式限制会拒绝，需保留原件另行复核。

工具只在本机单进程读取，对目录做前后清点。请勿在有人并发改写的目录中使用。若需确认画面选中状态、命令因果、真实时钟、脚本返回或原生重放，仍需独立人工或实机验证。
