# 水面资源场建造、采集与续造

[经济内核](economy.py) · [多人施工](construction.py) · [测试](tests/test_water_fields.py) · [模拟器](README.md)

为可配置合成规则中的水面资源供应建筑（`medium == "water"` 且登记在 `rules.supplies` 中）提供由对应水面工人付费建造、同席接手完工、自动采集交付与耗尽后重新付费续造的通用机制。不硬编码任何建筑名、单位名、资源名或游戏数值，也不修改内置 JSON 规则。

## 规则配置方式

在自定义 `sim.rules.v1` 规则中，于 `types` 声明 `medium: "water"`、`footprint >= 1` 的专用建筑，并在 `supplies` 中登记其 `[资源名, 总量]`；水面单位声明 `medium: "water"` 并在 `gathers` 中包含对应资源名即可启用。若启用 `harvest` 子系统，可在 `farm_sources` 中为该建筑绑定 `medium: "water"` 的资源源定义。

```json
{
  "types": {
    "tidal_net": {
      "hp": 120,
      "medium": "water",
      "footprint": 2,
      "sight": 3,
      "cost": [0, 80, 10, 0],
      "seconds": 5.0,
      "requires": ["dock"]
    }
  },
  "supplies": {
    "tidal_net": ["food", 5]
  }
}
```

## 准入与放置规则

- **工人准入**（`sim/economy.py` `_can_build` 与 `sim/construction.py` `Construction.contribute`）：
  - **水面资源供应建筑**（`footprint > 0`、`medium == "water"` 且位于 `rules.supplies`）：仅允许非建筑、非未完工的水面单位（`medium == "water"`），且 `gathers` 包含该建筑产出资源；若挂载 `harvest` 子系统并配置了对应资源源的 `gatherers` 白名单，还需通过该来源的采集者准入校验。陆地工人、无关船只（如战船、运输船或仅采其他资源的船）及跨席单位一律拒绝。
  - **其余建筑**（陆地建筑、陆地农田及非供应类水面建筑如普通码头）：保持原有陆地工人（`medium == "land"` 且 `gathers` 非空）准入不变；水面工人不可建造或协助普通码头与陆地建筑。
  - **修理权限不变**：`Construction._is_builder` 仍仅允许陆地工人执行 `repair`，水面工人不会获得修理建筑或船只的权限。
- **放置与地形校验**：
  - 仍完整校验时代、前置建筑、禁用表、建造者自身视野（`unseen_site`）、网格对齐（`bad_alignment`）、可建水面（`Grid.buildable(..., "water")`，仅允许开阔水面 `~`，拒绝陆地 `.`、浅滩 `=`、峭壁 `#`、已有建筑/同位叠建、在场单位与未耗尽资源点）及原子扣款（`resources`）。
  - 仅对**非资源供应类**水面建筑（如普通码头）保留邻岸校验（`no_shore`）；水面资源供应建筑可放置在深水区或完全由陆地包围的内陆水面中。
  - 建筑占地保持可通行（`Grid.walkable`），船只可正常航行通过，但不可重叠建造；未完工地基被摧毁或取消后会清理占地并允许重放。

## 生命周期与记账

1. **付费建造与耗时**：`build` 立即按 `spec.cost` 原子扣款并生成 `hp=1` 地基，工时直接取结构自身 `max(w.ticks(spec.seconds), 1)`；挂载 `construction` 时经 `register()` 登记实付成本，支持多人递减施工（`extra_builder_rate` / `extra_builder_rates`）与 `cancel_build` 按剩余工时退款。
2. **同席接手完工**：原建造者中断或阵亡后，同席合规水面工人可通过 `finish` 接手施工；跨席（含同盟与敌方）一律拒绝。敌方观测者仅在同时看见施工船与工地且正在施工时收到 `View.building_workers`。
3. **自动采集与交付**：竣工后生成对应 `medium="water"` 的本方专属资源节点，完工者自动转入 `gather` 并在满载后向本方已完工且接收该资源的水面仓库（如码头）交付；同一资源场同一时刻仅允许一名采集者（`field_busy`），耗尽并交付完余货后自动转 `idle`。
4. **耗尽续造**：余量为 `0` 且无采集者占用时，合规同席水面工人可通过 `renew` 再次按 `spec.cost` 扣款并按 `spec.seconds` 续造；续造不回复结构受损血量，完成后按当前玩家 `supplies`（含科技/文明加成）补充总量并通知 `harvest.on_renew`，再自动转入采集。

## 局限与说明

- **未做实机参数校准**：建造与续造工时沿用规则结构自身的 `seconds`，费用与产出完全来自外部或测试合成规则，不代表特定实机文明或版本数值。
- **不扩展 AI 策略或内置规则**：本说明仅覆盖核心经济与施工准入机制；`sim/reference.json`、`sim/openings.json`、`sim/settlement.py` 等保持原状。
- **无自动绕过机制**：不改变人口上限、库存扣款、时代前置、视野范围、单场单工采集及既有陆地工人筑岸边码头与陆地耕地逻辑。

## 验证命令

```bash
python3 -E -S -B -m unittest \
  sim.tests.test_water_fields \
  sim.tests.test_construction \
  sim.tests.test_integrated_economy \
  sim.tests.test_harvest \
  sim.tests.test_economy \
  sim.tests.test_accounting \
  sim.tests.test_fields -v
```
