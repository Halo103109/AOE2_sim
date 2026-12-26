# 本机原版观测入库前只读预检

`tools/check_observations.py` 是一个仅依赖 Python 标准库的独立离线命令，用于在本机采集的原版观测资料入库前做**只读完整性检查**与**脱敏可追溯索引**。

> **重要边界**：即使检查返回退出码 `0`（`status: "INTEGRITY_OK"`），也**只代表元数据与文件完整性一致**，不代表模拟器已校准、已兼容或可用于训练。所有输出中 `calibrated`、`training_eligible`、`compatibility_verified` 恒为 `false`。

## 命令用法

```sh
python -E -S -B -m tools.check_observations <directory> --build 188329
python -E -S -B -m tools.check_observations --list-sources
```

- 仅向标准输出打印 JSON 摘要与缺口，不写入目标目录、不联网、不执行任何附件。
- `--build` 与 `manifest.json` 的 `build` 不一致，或存在坏输入、路径越界、符号链接、重复证据、文件不匹配时，退出码为非零（`1` 或 `2`）。
- 支持可用的部分观测，不要求一次采齐所有机制；未填字段可显式记为 `unknown` 并在 `gaps` 中暴露。

## 目录结构与编码

目标目录及内部所有文件均不得为符号链接，文本文件须为 **UTF-8（兼容 UTF-8 BOM）**，且不含 NUL 字节：

```text
<directory>/
  manifest.json      # 必需：构建号与证据文件清单
  observations.csv   # 必需：逐条观测记录
  README.md          # 必需：本批采集说明
  shots/...          # 可选子目录：由 manifest.json 枚举的证据文件
  replays/...
  logs/...
```

除顶层三个元数据文件（`manifest.json`、`observations.csv`、`README.md`）外，目录中所有普通文件都必须在 `manifest.json` 的 `files` 中枚举；任何漏枚举文件、缺失文件、体积不符或 SHA-256 不符都会被拒绝。

## `manifest.json` 格式

建议最小格式：

```json
{
  "build": "188329",
  "files": [
    {
      "path": "shots/a.png",
      "size": 123,
      "sha256": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
    }
  ]
}
```

- `build` 须为非空无首尾空白的字符串；`size` 须为非负整数；`sha256` 须为 64 位十六进制摘要，工具流式分块计算磁盘文件摘要核对。
- 其他字段（如 `game_version`、`source`、`ai`、`map` 等）可写入，但**不作为已验证字段**，JSON 输出仅记录键名，绝不原样回显其值。
- 拒绝重复 JSON 键、`NaN`/`Infinity`、自引用 `manifest.json`、绝对路径、父路径（`..`）、反斜杠、重复路径（含大小写冲突）以及重复证据内容（相同 SHA-256）。

## `observations.csv` 格式

必需英文列名（内容可用中文）：

`case_id,run_id,game_time_s,actor,action,inputs,observed,source,evidence_path,evidence_time,notes`

### 支持的来源标签与严格分类

原版日志、人工界面、录像与推断严格分开统计；**未知来源或 `unknown` 绝不计入实测**，并会导致检查失败退出非零。

| 规范分类 | 是否实测 | 支持标签（英文不区分大小写） | 含义 |
|---|---|---|---|
| `per_log` | 是 | `per_log`、`per-log`、`per log`、`PER 日志`、`PER日志`、`原版日志`、`原版 PER 日志`、`原版PER日志` | 原版游戏或原版 AI 输出的 PER 日志实测记录 |
| `ui` | 是 | `ui`、`manual_ui`、`game_ui`、`原版界面`、`人工界面` | 原版游戏界面人工读取或截图的实测记录 |
| `replay` | 是 | `replay`、`recorded_game`、`rec`、`录像`、`原版录像` | 原版游戏录像回放定位的实测记录 |
| `inference` | 否（单独分类） | `inference`、`inferred`、`推断` | 基于源码、机制公式或间接现象的推断，不计入实测 |

### `unknown`、证据定位与引用时刻

- `unknown` 只能作缺失标记，绝不视作有效数值或有效来源：
  - `case_id`、`run_id` 必须填写具体标识，不可为空或 `unknown`。
  - `game_time_s`、`actor`、`action`、`inputs`、`observed` 不可留空；若暂缺可显式填 `unknown`，工具会在 `gaps` 中统计缺失字段，且含缺失字段的实测行不计入 `complete_measured_rows`。
  - 实测行（`per_log`、`ui`、`replay`）必须提供被 `manifest.json` 枚举的 `evidence_path` 和可定位的 `evidence_time`；不可引用 `manifest.json`、`observations.csv`、`README.md`。
  - `inference` 行可不附证据文件（`evidence_path` 与 `evidence_time` 为空或 `unknown`，会在 `gaps` 中标出）；若引用了 `evidence_path`，同样须通过路径安全、清单枚举、哈希核对与引用时刻校验。
- `evidence_time` 支持的定位格式：
  - 时间码或区间：`00:05:12`、`05:12`、`00:05:12.250`、`00:01:10-00:01:25`
  - 非负秒/毫秒：`0`、`120`、`12.5s`、`1200ms`
  - 日志行号：`L12`、`L12-L20`、`line 12`、`第12行`、`第12-20行`
  - 帧号或拍号：`frame=150`、`第150帧`、`tick=600`、`第600拍`
  - ISO-8601 时间戳：`2026-12-26T08:00:00Z`

## 脱敏与安全约束

- JSON 摘要不输出宿主目录绝对路径、不回显 `manifest.json` 额外字段值、不回显 `observations.csv` 的 `inputs`、`observed`、`notes` 及额外列内容。
- 严格只读：使用 `lstat` 逐级检查符号链接并配合 `O_NOFOLLOW`、`fstat` 只读打开普通文件，流式分块计算 SHA-256。

## 合格示例（自造合成文本）

仓库提供仅含自造小文本文件的公开格式示例目录 [observation-intake-minimal](examples/observation-intake-minimal/README.md)，可直接离线运行复验：

```sh
python -E -S -B -m tools.check_observations docs/examples/observation-intake-minimal --build 188329
```
