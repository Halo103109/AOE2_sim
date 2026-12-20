# 多地图多方换边配对矩阵（`sim.matrix`）

[入口](matrix.py) · [示例](examples/matrix.json) · [文明示例](examples/matrix-civs.json) · [测试](tests/test_matrix.py) · [批量执行](batch.md)

基于现有 [sim.match](match.py)、[sim.arena](arena.py) 与 [sim.batch.run_batch](batch.py) 的公开 JSON 接口，按地图池、规则标签、固定种子与席位配置生成换边/旋转配对任务，并按逻辑组聚合结果。不另造模拟器，不修改 `sim/batch.py`，不导入训练端，也不在矩阵配置 JSON 中读取额外脚本或文件路径。模拟统计仅作离线对照，不代表实机胜率。

## 快速用法

从 `sim/` 的上级目录运行 Python 3.11+（仅标准库）：

```bash
# 1. 生成计划并导出 sim.batch.v1 任务表，再交由 sim.batch 执行并汇总
python3 -E -S -B -m sim.matrix plan sim/examples/matrix.json --output plan.json --batch-output jobs.json
python3 -E -S -B -m sim.batch jobs.json --workers 2 --output results.json
python3 -E -S -B -m sim.matrix summarize plan.json results.json --output report.json

# 2. 直接规划、运行并汇总（支持通过命令行传入自定义规则、命名 profile 与开局册）
python3 -E -S -B -m sim.matrix run sim/examples/matrix.json --workers 2 --output report.json
python3 -E -S -B -m sim.matrix run sim/examples/matrix-civs.json --profile standard=sim/standard.json --output civ-report.json

# 3. 离线单测
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_matrix*.py' -v
```

Python 调用支持直接传入内存中的 `book` 开局字典与 `Rules` 实例：

```python
from sim.batch import run_batch
from sim.match import openings
from sim.matrix import build_plan, run_matrix, summarize

book = openings()
book["plans"]["boom"]["wave"] = 10
plan = build_plan(spec, book=book)
batch_results = run_batch(plan["jobs"], workers=2)
report = summarize(plan, batch_results)
# 或一步执行：report = run_matrix(spec, workers=2, book=book)
```

## 配置与防泄露约定（`sim.matrix.v1`）

- `profiles` 仅写规则标签（如 `["default"]`、`["standard"]`），不在 JSON 中写规则路径或脚本路径；实际规则由调用方参数或 CLI `--rules` / `--profile NAME=PATH` 提供。
- `cases` 支持 `match`（两人单挑、两人组队对一人、不等队伍、自由混战、自定义 `strategies`/`civs`/`ages`/`seats`）与 `arena`（自选左右编成、战术、科技、文明与时代）。
- `rotations`（`match` 支持整数列表或 `"all"`，按席位数取模去重）与 `mirrors`（`[false, true]`）组合出至少两个物理位置；所有变体保持逻辑席位编号、队伍、策略与文明不变，绝不随物理位置偷换身份。
- 分区支持三种互斥写法：`seeds` 按分区映射（`{"dev": [...], "holdout": [...]}`）、地图项显式 `partition`，或顶层 `partitions` 权重（按 `(mode, geometry, seed)` 哈希分配，与方向无关）。校验阶段禁止同一组正反两侧或同一 `(mode, map, seed)` 跨分区泄露。

## 组级记账与边界说明

每个 `(case_id, map_id, profile, seed)` 是一次统计单位（`planned_groups`），不按单个方向局数（`planned_jobs`）夸大有效样本：

| 组结局 (`outcome`) | 含义 |
|---|---|
| `win` | 组内全部换边/旋转方向均合法结束且由同一逻辑阵营获胜；计入 `wins_by_side` 与 `decisive_groups` |
| `draw` | 组内全部方向均为和局 |
| `split` | 组内全部方向均正常结束但方向结论不一致（如一边赢一边输，或一胜一和）；计入 `direction_disagreements`，不归为任何一方胜局 |
| `incomplete` | 至少一方向为 `timeout` 或 `running`（无失败/缺失/非预期）；不计入 `effective_groups` |
| `failed` | 至少一方向被 `sim.batch` 标为 `error` 或 `unsupported`（明细保留于 `job_outcomes`） |
| `missing` | 至少一方向在批次结果中缺失 |
| `unexpected` | 输入摘要、种子、席位、队伍、文明、规则指纹、胜方集合不合法、未知状态或重复行 |

- `sum(outcomes.values()) == planned_groups`，`effective_groups = win + draw + split`，`valid_groups = effective_groups + incomplete`。批次中不属于计划的额外行与畸形行分别记录在 `extra_rows` 与 `malformed_rows`，不会静默丢弃。
- 退出码：`plan`/`run`/`summarize` 在存在 `failed`、`missing`、`unexpected`、额外行或畸形行时返回 `1`，输入结构错误返回 `2`；单纯出现 `incomplete`（超时）、`draw` 或 `split` 属于合法模拟结果，返回 `0` 并在报告中完整保留。
- 已知边界：`sim/batch.py` 保持未修改，其 CLI 直接读取扩展规则 JSON（含 `extends`/`civilizations`，如 `sim/standard.json`）会受原始字段白名单限制；涉及文明扩展档时，请通过 `python -m sim.matrix run --profile ...` 或在 Python 中向 `run_matrix` / `run_batch` 传入 `Rules` 实例。
