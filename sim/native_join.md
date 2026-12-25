# 合并原生对照分片（`sim.native_join`）

[实现](native_join.py) · [对照入口](native_check.py) · [离线测试](tests/test_native_join.py) · [外部配置测试](tests/test_native_profiles.py)

`sim.native_join` 仅使用 Python 3.11+ 标准库，将并行拆跑得到的多个 `sim.native_check` 完整分片（带 `--case ... --mirror` 且不带 `--seconds`）校验并归并为一份与单跑全集结构一致的 `sim.native-check.v1` JSON 报告。

## 用法

```bash
python3 -E -S -B -m sim.native_join PART1.json PART2.json ... --output NEW.json
python3 -E -S -B -m sim.native_join PART1.json PART2.json ... --rules RULES.json --openings OPENINGS.json --output NEW.json
```

- 省略 `--output` 时将合并结果打印到标准输出；指定 `--output` 时拒绝覆盖已有文件，校验失败不会创建输出文件。
- 默认要求 `sim.native_check.cases()` 中全部用例的正反方向（`reverse=False` 与 `reverse=True`）各出现恰好一次，并按 `cases()` 顺序归并。
- 如分片全部以非镜像方式运行，可显式传入 `--no-mirror`，此时要求全部用例的 `reverse=False` 各出现恰好一次并拒绝 `reverse=True`。
- 外部成对配置：`sim.native_check` 支持成对传入 `--rules PATH --openings PATH`（与 `--combined` 互斥，载入失败直接报错不回落），仅替换常规 `Match` 用例与 `resume` 会话的规则和开局，三种 `Arena` 场景保持默认参考对照。对应报告包含专属标识 `"custom_profile": true` 与实际 `match_rules`/`openings` 摘要，不记录用户路径、规则标签或配置原文。归并此类分片时必须在 `sim.native_join` 显式传入相同的 `--rules` 与 `--openings`。

## 校验规则

- **完整性与去重**：拒绝空输入、空分片（`cases: []`）、缺失用例或方向、分片内或跨分片重复的 `(case, reverse)`，以及重复 JSON 键和非有限数（`NaN`/`Infinity`）。
- **未截断与配置一致**：要求 `limit_s` 恒为 `null`；逐项核对 `schema`、`settings` 与 `native_check.cases()` 精确一致；无外部配置时保持旧版报告字段（无 `custom_profile`），核对 `combined` 标志与对应内置规则摘要（`match_rules`）及开局摘要（`openings`），拒绝默认档与 `--combined` 混用，也拒绝混入自定义分片。
- **外部配置强校验**：显式传入成对 `--rules` 与 `--openings` 时，要求两者均有效且兼容，每个分片均带 `"custom_profile": true` 且 `combined: false`，`match_rules` 与 `openings` 严格匹配所给文件摘要；拒绝缺一参数、内置分片冒充、不同规则或开局、附加路径/标签等额外字段、已有 `--output` 路径及任一分片校验失败。
- **环境、库与会话一致**：要求所有分片的 `platform`、`machine`、`python`、`library_sha256`、`seed`、`repeats` 及 `session`（`ticks`、`checkpoint`、`calls`）完全一致，并校验全部 64 位小写十六进制摘要和字段类型/范围。
- **调用计数与覆盖**：逐分片核实 `counts` 严格等于各行 `calls` 之和，且每行与 `session` 均实际触发视野与移动内核（`visible > 0`、`advance > 0`）。单个分片允许无寻路或直线调用（`route == 0` 或 `straight == 0`），但合并后的全集必须覆盖全部四个内核（`visible`、`straight`、`route`、`advance` 均 `> 0`）。
- **阶段证据**：带 `coverage` 的分片还要核对库来源、每个案例、方向与恢复阶段的计数，并据此重新计算 `status` 与 `problems`，不采信分片自报的结论。各分片的库信息、引擎摘要、要求的内核与恢复阶段须一致。单个分片可以是 `incomplete`（例如只含 `fleet`），合并后仍有缺口时返回退出码 3。标为 `fail` 的分片直接拒绝。
- **旧分片**：没有 `coverage` 的旧报告仍可按原格式合并，结果不含 `status`，并在标准错误中说明不能证明各阶段的覆盖。不能与新分片混合。
- **计时样本一致**：`repeats == 0` 时禁止出现 `timing`；`repeats > 0` 时要求所有分片 `repeats` 相同，每行均含合法 `timing`，样本长度等于 `repeats` 且为有限正数，`ticks`/`final` 与行一致，`median_speedup` 与样本中位数比值（保留 4 位小数）一致。

## 信任边界与局限

- 本工具**只检查报告结构、配置一致性与计数覆盖**，不加载动态库，不重跑对局，也不重算状态或轨迹摘要。
- **输入分片必须来自可信的本地运行**（使用自己核验过并构建的原生库执行 `sim.native_check`）。仅凭 JSON 中的摘要与调用计数无法从密码学上证明原生内核确实被真实执行过。

## 离线测试

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_native_join.py' -v
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_native_profiles.py' -v
```
