# 按席位导出公开时间线

`sim.perspectives` 基于 `Session.replay` 对本机已保存的 `sim.session.v1` 模拟会话存档做整档核验，并按指定席位分别导出各席本来可见的公开时间线，用于复核战争迷雾、可见操作、拒单回执、资源变化和可见施工。只依赖 Python 3.11+ 标准库，不读取任何游戏录像，不把多席位合并为全知视角。

## 命令行用法

```bash
# 单席输出到标准输出（默认完整帧 full）
python3 -m sim.perspectives match.json --seat 2

# 单席输出紧凑增量并写到显式文件（不覆盖已有文件）
python3 -m sim.perspectives match.json --seat 2 --mode delta --out seat-2.json

# 多席分别导出到显式指定的目录（生成 seat-2.json、seat-7.json、seat-11.json）
python3 -m sim.perspectives match.json --seats 2,7,11 --out-dir audit_out --mode delta --expected <sha256>
```

- `--seats` / `--seat` 接受单个或逗号分隔的正整数席位编号，也可重复传入；编号不可重复，且必须存在于存档中。
- `--mode` 支持 `full`（完整帧）与 `delta`（紧凑增量）。`delta` 在第 0 帧保留初始视图，后续帧仅输出变更字段与本帧公开变化，可通过 `expand()` 无损还原为 `full`。
- 导出多席时必须通过 `--out-dir` 显式指定目标目录，每席单独写出 `seat-<id>.json`。单席可用 `--out` 写单个文件或直接输出到标准输出。
- 所有写盘操作均在完成整档哈希、预算与逐帧重放校验之后执行，且拒绝覆盖已存在文件或符号链接；任意席位或存档校验失败时不会留下半成品文件或空目录。
- 可用 `--expected` 核对 `Session.save` 返回的摘要，也可用 `--max-bytes`、`--max-frames`、`--max-ticks`、`--max-orders`、`--max-entities` 覆盖 `Limits` 预算上限。CLI 不支持动态导入任意 Python 模块，仅支持内置模式。

## Python 接口

```python
from sim.perspectives import expand, export_seat, export_seats, write_perspectives
from sim.session import Limits

full_doc = export_seat("match.json", 2, mode="full", expected=signature)
delta_docs = export_seats("match.json", [2, 7, 11], mode="delta", limits=Limits())
assert expand(delta_docs[2]) == full_doc

paths = write_perspectives("match.json", [2, 7, 11], "audit_out", factories=my_factories)
```

Python 侧允许显式传入本地受信任的 `factories` 映射（透传给 `Session.replay`），不会从存档中读取路径或执行代码。

## 导出格式与隔离边界

每个席位文件采用 `sim.perspective.v1`，仅由该席 `Session.replay` 返回的 `Frame` 序列派生：

- 顶层包含 `schema`、`mode`、`seat`、`hz`、`civ`、`allies`、`disabled`、`pop_cap`、`frame_count`、`summary` 和 `frames`。
- 每帧包含本席 `step`、`active`、己方 `orders` 与 `receipts`、完整 `view`（或 `delta` 模式下的 `view_delta`）以及本帧公开事件 `changes`：
  - `stock_delta`：己方库存四项资源的本轮净变化。
  - `resources_discovered` / `resources_changed` / `resources_depleted`：按本席负整数句柄记录的新发现资源点、已知储量变化与耗尽。
  - `enemies_visible` / `contacts_discovered` / `contacts_rediscovered` / `contacts_disappeared` / `memory_cleared`：按本席局部接触句柄记录可见敌人、首次发现、移出视野（标注 `in_memory`）、旧目击清空及再发现。
  - `construction`：记录本席可见的 `building_workers`（仅局部工人句柄，不含敌方订单或工地映射）、可见未完工外方建筑 `visible_foundations`、己方未完工建筑 `own_foundations` 及可见完工 `completed_visible`。
- 不导出其他席位命令与回执、原存档精确内容或存档 SHA-256、未见坐标、敌方真相 actor ID、跨席位关联识别码、裁判日志或任何未知字段。视野外隐藏单位或资源的增删改不会改变本席公开时间线。
