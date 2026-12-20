# 文明研究触发效果与初始资源场总量

`Civilization` 支持两项可选声明式配置：

1. `on_research`：某文明取得指定科技（含升代科技）时，仅对该席位附加一组 `Effect`。
2. `starting_supplies`：覆盖该文明首次解析时 `Rules.supplies` 中既有供应建筑的初始资源总量（保持资源种类不变），用于区分水面与陆地等文明初始资源场。

## 结构与生效顺序

```json
"civilizations": {
  "artisan": {
    "starting_supplies": {
      "farm": 250,
      "fish_trap": 900
    },
    "on_research": {
      "feudal": [
        {"targets": ["villager"], "multiply": {"work_multiplier": 1.15}, "add": {"hp": 5}}
      ],
      "loom": [
        {"targets": ["villager"], "multiply": {"hp": 1.2}}
      ]
    }
  }
}
```

- **解析入口**：统一沿用 `Rules.profile(civ, researched)`，在每席独立副本上依次应用：
  1. 文明基础 `effects`、`rates` 与 `starting_supplies`（仅替换 `Rules.supplies` 中已有建筑的总量，不改变其资源种类）。
  2. 按 `researched` 顺序逐项应用各科技通用 `changes`、`effects`，随后立即按序 `apply` 本文明的 `on_research[tech]`，再叠加科技的 `rates`、`supplies` 增量与 `upgrades`。
- **高时代起步**：`World.__init__` 会将 `0 < new_age <= slot.age` 且该文明在 `on_research` 中配置了触发的升代科技纳入起始 `p.techs`（即使该升代科技本身没有通用效果）；每项科技仅记录和应用一次，后续升代不重复叠加。
- **对局运行**：研究中时钟、完成后的现有单位生命比例换算、建造/补种资源场、跨席位隔离、会话存取与分叉均复用既有内核逻辑。

## 严格校验与兼容

- `on_research` 拒绝非字典、空/未知/非科技名、本文明已 `disabled` 的科技、空列表、空 `Effect`、非法目标或分组、对非采集者使用 `work_multiplier`、对科技修改 `cost`/`seconds` 以外字段、以及越界结果；`profile` 拒绝重复科技名。
- `starting_supplies` 复用既有 `pairs` 规范，拒绝未知建筑、非 `Rules.supplies` 目标（单位、普通建筑、科技、分组、资源名）、本文明已 `disabled` 的供应建筑、非正整数、布尔值、浮点数、重复项及非法容器。
- 未配置或为空 `{}` 时，`Rules.export()` 不写入 `on_research` 与 `starting_supplies`，内置 `reference.json`、`standard.json`、旧摘要和旧会话指纹与输出保持不变。

## 边界

- 仅提供声明式 `Effect` 触发与初始供应量覆盖，不引入通用解释器，不改动旧规则 JSON、工具或 `sim/session/factory.py`、`sim/accounting.py` 等外部估算模块。

测试：`python3 -m unittest sim.tests.test_civ_research_effects`
