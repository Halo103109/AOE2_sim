# CORE-06 · 多目标攻城伤害、地势与战地治疗

[实现](battlefield.py) · [系统分派](systems.md) · [测试](tests/test_battlefield.py) · [战斗整合测试](tests/test_field_combat.py) · [目标整合测试](tests/test_integrated_goals.py) · [模拟器](README.md)

可配置的战场规则扩展，仅依赖 Python 3.11+ 标准库与现有 `sim/` 代码。常规用法通过 `World(..., systems={"battlefield": config})` 挂接（同步设置 `w.systems.battlefield` 与 `w.battlefield`），一次性启用地势修正、范围溅射、`heal` 命令、治疗规划与校验和。仅直接赋值 `w.battlefield = Battlefield(config)` 而不配置 `systems` 时，只触发 `sim/combat.py` 中的 `adjust` 与 `splash`，不会接入 `heal` 命令或 `World.checksum()`。未启用或传入空配置 `{}` 时全部机制保持静默，不改变既有模拟行为。

## 接入点与调用顺序

| 方法 | 调用点与接线状态 | 职责与副作用 |
|---|---|---|
| `adjust(w, source, target, damage)` | **已接入** `sim.combat._launch`（在 `getattr(w, "battlefield", None)` 为 `Battlefield` 实例时启用） | 读取裁判网格 `w.grid.elevation(point)`，即 `Grid(rows, heights=...)` 的真实整数高程（未给 `heights` 时全为 `0`，兼容没有可调用 `elevation` 的旧网格对象按 `0` 处理），在发射时按高低地冻结修正伤害。`damage <= 0` 或未启用地势时原样返回 |
| `splash(w, shot, *, attacker=None)` | **已接入** `sim.combat.resolve`（在 `getattr(w, "battlefield", None)` 为 `Battlefield` 实例时启用） | 对每个到期原始弹先完成直接命中或落空判定，再以 `shot.aim` 为落点调用一次 `splash` 返回额外 `tuple[Shot, ...]`（按 `target` 升序）并追加到同一拍的 `due[extra.target]`。**只排除本拍被直击结算的原目标**（躲出 `shot.radius` 或精度落空的原目标仍按普通候选判定），排除 `inside` 驻扎者、逐目标计算防御，**不直接扣血、不递归溅射**。对配置在 `weapons` 中的兵种，`_launch` 生成 `FieldShot`（`frozen=True, slots=True` 的 `Shot` 子类，携带发射时冻结的 `attacker: Spec`），飞行中完成的研究不会改变爆炸伤害。未配置武器或无配置世界仍生成普通 `Shot`，不改变轨迹与 `checksum` |
| `command(w, u, order)` | **已接入** `World._install`（经 `Systems.command` 处理 `order.verb == "heal"`） | 校验施治者、公开句柄与目标合法性，返回 `""` 表示接单，否则返回拒绝原因。`u.order` 一律保存公开句柄 `Order(u.id, "heal", handle)`，**不调用 `w._refresh()`**，只读本拍统一冻结的视野 |
| `plan(w, u, moves)` | **已接入** `World.step`（经 `Systems.plan` 处理 `u.order.verb == "heal"`） | 基于同一份冻结视野校验目标有效性，超出治疗距离时调用 `combat.travel` 靠近，进入距离后逐拍治疗至满血并自动切回 `idle`，**不调用 `w._refresh()`** |
| `state()` | **已接入** `World.checksum()`（经 `Systems.state()`） | 返回可 JSON 序列化的持久状态字典。本实现无额外运行时状态，返回 `{}`，配置随 `Systems.state()["settings"]` 参与摘要 |

当前 `combat.py` 与 `World` 的实际接线如下。

```python
# 1. sim/combat.py -> _launch（已接入，按需延迟导入以避免导入环和缺失文件报错）
# 当 isinstance(getattr(w, "battlefield", None), Battlefield) 时
# - 调用 bf.adjust(w, u, target, base) 在发射时冻结地势修正伤害
# - 若 u.kind in bf.weapons，生成 FieldShot(..., attacker=spec) 冻结武器属性
#   否则保持普通 Shot，保证未配置或非溅射武器与旧 checksum 完全一致

# 2. sim/combat.py -> resolve（已接入）
# 对每个到期原始弹先判定直接命中或 miss，再调用一次
# bf.splash(w, shot, attacker=getattr(shot, "attacker", None))
# 将额外命中追加到同拍 due[extra.target]（不递归、同拍扣血与阵亡）

# 3. sim/world.py -> _install 与 step（已接入 sim/systems.py）
# World(systems={"battlefield": config}) 通过 Systems.command 与 Systems.plan
# 路由 "heal" 订单与治疗规划，本拍开头已统一 _refresh，规划阶段不再刷新视野
```

> **统一冻结视野**。`command()` 与 `plan()` 只读取 `w.players[owner].visible` 与 `identities` 的当前内容，从不调用 `w._refresh()`。`World.issue` 与 `World.step` 会在每拍开头统一刷新一次视野（与 `observe()` 一致），保证同一拍内所有施治者、所有席位看到同一份快照，治疗顺序不会改变别人的可见性。独立测试同样在外层循环中显式调用 `w._refresh()`。
>
> **治疗关系**。治疗资格优先以 `w.partner(a, b)` 判定（启用 `relations` 模块时转发到 `Relations.partner`，未启用时退回 `w.allied(a, b)`），因此休战（只提供战斗保护）不会被当作结盟而允许治疗。目标所属玩家已出局（`players[owner].defeated`）时一律拒绝。

> `World.observe()` 对非 `attack`/`gather` 订单原样透出 `u.order`。因此 `command()` 接收并写入 `u.order` 的目标始终是公开句柄（己方单位用本方 `Own.id`，同队盟友用 `View.visible` 中的 `Contact.id`），不会暴露其他席位的内部裁判编号。

## 配置字段

顶层为 JSON 对象，允许键：`schema`（可选，须为 `"sim.battlefield.v1"`）、`weapons`、`elevation`、`healers`。任意未知键、类型错误、布尔值冒充数字、非有限数（`NaN`/`Inf`）或自相矛盾的参数都会在构造时抛出 `ValueError`。

### `weapons.<kind>`（范围伤害武器）

键名匹配 `Shot.kind`（即 `Unit.kind`）。

| 字段 | 类型 | 必填 | 默认值 | 约束与说明 |
|---|---|---|---|---|
| `radius` | `float` | 是 | — | 须 `> 0`。以 `shot.aim` 到受害者碰撞体边缘的最大溅射半径（格） |
| `inner_radius` | `float` | 否 | `0.0` | `0 <= inner_radius <= radius`。核心满效半径，范围内不衰减 |
| `falloff` | `str` | 否 | `"linear"` | `"flat"` / `"linear"` / `"quadratic"` |
| `scale` | `float` | 否 | `1.0` | 须 `> 0`。核心区溅射倍率 |
| `edge_scale` | `float` | 否 | `flat` 或 `inner_radius == radius` 时为 `scale`，否则 `0.0` | `0 <= edge_scale <= scale`。外缘 `d = radius` 处倍率；`flat` 或无衰减带时若显式提供须等于 `scale` |
| `friendly_fire` | `str` | 否 | `"none"` | `"none"`（仅敌方）/ `"own"`（敌方+本席单位）/ `"all"`（敌方+本席与同队盟友） |
| `friendly_scale` | `float` | 否 | `none` 时 `0.0`，否则 `1.0` | 友伤倍率；`none` 时禁止 `> 0`，开启友伤时须 `> 0` |
| `self_damage` | `bool` | 否 | `false` | 是否允许溅射到发射者自身；为 `true` 时要求 `friendly_fire != "none"` |
| `on_miss` | `str` | 否 | `"none"` | 武器命中检定落空（`shot.damage <= 0`）策略：`"none"`（无溅射）或 `"splash"`（按 `miss_scale` 产生偏射溅射） |
| `miss_scale` | `float` | 否 | `none` 时 `0.0`，`splash` 时 `1.0` | `on_miss="none"` 时禁止 `> 0`，`"splash"` 时须 `> 0` |
| `min_damage` | `float` | 否 | `0.0` | 须 `>= 0`。当衰减系数 `> 0` 时的最低溅射伤害下限 |

### `elevation`（高低地修正）

可省略或设为 `null`（等价关闭）。

| 字段 | 类型 | 必填 | 默认值 | 约束与说明 |
|---|---|---|---|---|
| `high_multiplier` | `float` | 否 | `1.0` | 须 `>= 1.0`。高打低伤害倍率 |
| `low_multiplier` | `float` | 否 | `1.0` | 须 `0 < v <= 1.0`。低打高伤害倍率 |
| `threshold` | `float` | 否 | `0.0` | 须 `>= 0.0`。高差阈值，仅当 `|Δh| > threshold` 时生效 |
| `min_damage` | `float` | 否 | `1.0` | 须 `>= 0.0`。触发高差修正且原始伤害 `> 0` 时的最低伤害下限 |

### `healers.<kind>`（战地治疗者）

键名匹配 `Unit.kind`。

| 字段 | 类型 | 必填 | 默认值 | 约束与说明 |
|---|---|---|---|---|
| `range` | `float` | 是 | — | 须 `>= 0.0`。治疗边缘距离（格），按 `combat.separation` 判定 |
| `rate` | `float` | 是 | — | 须 `> 0.0`。每秒回复生命值（HP/s），每拍回复 `rate / w.hz` |
| `self_heal` | `bool` | 否 | `false` | 是否允许治疗自身 |
| `exclude_groups` | `list[str]` | 否 | `[]` | 额外禁止治疗的兵种分组；`"building"` 与 `"siege"` 始终强制禁止 |
| `exclude_kinds` | `list[str]` | 否 | `[]` | 额外禁止治疗的具体单位名 |

## 计算公式与判定规则

### 1. 地势修正 `adjust(w, source, target, damage)`

记高程函数 $h(p) = \text{w.grid.elevation}(p)$（若 `w.grid` 不存在可调用的 `elevation`，则 $h(p) = 0$），高差 $\Delta h = h(\text{source.pos}) - h(\text{target.pos})$：

- 若 `damage <= 0`、未配置 `elevation`，或 `high_multiplier == 1` 且 `low_multiplier == 1`：原样返回 `damage`。
- 若 $|\Delta h| \le \text{threshold}$：原样返回 `damage`。
- 否则取倍率 $m = \text{high\_multiplier}$（当 $\Delta h > \text{threshold}$）或 $m = \text{low\_multiplier}$（当 $\Delta h < -\text{threshold}$），返回：
  $$\text{damage}' = \max(\text{min\_damage},\ \text{round}(\text{damage} \cdot m,\ 9))$$

### 2. 范围伤害 `splash(w, shot)`

1. **落空判定**：
   - 武器未在 `weapons` 配置：返回 `()`。
   - 命中检定落空（`shot.damage <= 0`）：若 `on_miss == "none"` 返回 `()`；若 `on_miss == "splash"`，取 $m_{\text{miss}} = \text{miss\_scale}$。
   - 若 `shot.damage > 0`（含原目标躲开 `shot.radius`、原目标提前阵亡或驻扎、发射者在飞行中阵亡）：取 $m_{\text{miss}} = 1.0$，炮弹仍在 `shot.aim` 引爆。精度落空时原目标同样遵循 `on_miss`：`"none"` 不受任何伤害，`"splash"` 若在爆炸区内按 `miss_scale` 受溅射。
2. **发射者属性查找**：若传入 `attacker`（须为 `sim.rules.Spec`，否则抛 `ValueError`），直接使用这份发射时冻结的武器属性；否则取 `w.players[shot.owner].types[shot.kind]`（回退 `w.rules.types[shot.kind]`）。两种方式在发射者飞行中阵亡后都仍可用；只有冻结 `Spec` 能排除飞行期间完成的研究。
3. **候选过滤**：
   - 仅当原目标本拍**被直击结算**时排除 `v.id == shot.target`，判定与 `combat.resolve` 完全一致：目标仍存在、未驻扎、`shot.damage > 0`，且 `shot.radius < 0` 或目标中心距 `shot.aim` 不超过 `shot.radius`。原目标躲出 `shot.radius` 但仍在爆炸半径内，或精度落空且 `on_miss="splash"` 时，它与其他单位一样参与溅射，不会被直击与溅射重复命中。
   - 排除 `v.inside != 0`（驻扎者免疫溅射）与 `v.hp <= 0`。
   - 排除 `v.id == shot.source`（除非 `self_damage=True`）。
   - 按 `friendly_fire` 与 `w.allied(shot.owner, v.owner)` 过滤友军并确定友伤倍率 $m_{\text{ff}}$。
   - 遵循 `combat.can_target(attacker, vspec)`（陆上近战溅射不可隔岸命中移动船只；远程攻城可跨岸溅射）。
4. **落点边缘距离**：对瞄准落点 $a = (a_x, a_y)$ 与单位 $v = (v_x, v_y)$，记 $dx = |v_x - a_x|,\ dy = |v_y - a_y|$：
   - 建筑（`footprint > 0`，半宽 $w_h = \text{footprint}/2$）：$d = \sqrt{\max(0, dx - w_h)^2 + \max(0, dy - w_h)^2}$
   - 移动单位（`footprint == 0`）：$d = \max(0,\ \sqrt{dx^2 + dy^2} - \text{radius}_v)$
5. **衰减系数 $f(d)$**：
   - $d > R + 10^{-9}$：$f(d) = 0$（未命中）。
   - `falloff == "flat"` 或 $d \le r_{\text{in}} + 10^{-9}$：$f(d) = \text{scale}$。
   - 否则记 $t = \text{clamp}\big(\frac{d - r_{\text{in}}}{R - r_{\text{in}}},\ 0,\ 1\big)$：
     - `linear`：$f(d) = \text{scale} + (\text{edge\_scale} - \text{scale}) \cdot t$
     - `quadratic`：$f(d) = \text{edge\_scale} + (\text{scale} - \text{edge\_scale}) \cdot (1 - t)^2$
6. **防御与伤害**：当 $f(d) > 0$ 时调用 `combat.damage(attacker, vspec)`（同时支持简单护甲/护盾/克制加成与成对 `attacks`/`armors` 类别），得到：
   $$\text{dmg} = \text{round}(\text{raw} \cdot f(d) \cdot m_{\text{ff}} \cdot m_{\text{miss}},\ 9)$$
   若 `min_damage > 0`，再取 $\max(\text{min\_damage}, \text{dmg})$。仅当 `dmg > 0` 时生成 `Shot(shot.due, shot.source, shot.owner, shot.kind, v.id, dmg, shot.aim, -1.0)`。返回列表按 `target` 升序排列，保证确定性与左右镜像对称。

### 3. 战地治疗 `command(w, u, order)` 与 `plan(w, u, moves)`

- **目标句柄解析**：
  1. 若 `order.target` 是本席存活单位的 `Own.id`，直接命中该单位。
  2. 否则在 `w.players[u.owner].identities` 查找同席公开接触句柄 `Contact.id`，且对应的真实单位必须当前位于 `p.visible` 且存活。传入其他席位的内部裁判 ID、未见单位或仅剩迷雾记忆的句柄均统一拒绝为 `"no_visible_target"`，不泄露隐藏信息。
- **拒绝原因**：
  - `"unknown"`：非 `Order` 或 `verb != "heal"`。
  - `"unavailable"`：施治者不匹配、已阵亡、驻扎、未建成或所属玩家已败北。
  - `"cannot_heal"`：该兵种未在 `healers` 中配置。
  - `"invalid_target"`：目标句柄不是整数（拒绝布尔值）。
  - `"no_visible_target"`：目标不存在、已阵亡、未在视野中、处于迷雾记忆，或非法使用他方内部 ID。
  - `"defeated_target"`：目标属于已出局玩家（`w.players[target.owner].defeated`）。
  - `"enemy_target"`：目标不是治疗伙伴（含混战中其他独立玩家）；有 `w.partner` 时以其为准，休战不算伙伴。
  - `"garrisoned"`：己方目标处于驻扎状态（盟友驻扎不在视野内，返回 `"no_visible_target"`）。
  - `"self_target"`：目标为施治者自身且 `self_heal=False`。
  - `"ineligible_target"`：目标为建筑（含地基）、攻城类（`group == "siege"`）或位于 `exclude_groups` / `exclude_kinds`。
  - 在 `Session` 启用 `battlefield` 时，手工 `heal` 命令进入 `World` 前要求 `target` 为本方单位 ID 或当前可见接触句柄，否则抛出 `ValueError`。
- **靠近、治疗与打断**：
  - 接单时若 `u.order != Order(u.id, "heal", handle)` 则调用 `u.assign(...)`；重复下达相同治疗命令不清空已有路径。
  - 每拍 `plan` 按主控冻结的视野重新校验目标合法性；一旦目标阵亡、驻扎、所属玩家出局、伙伴关系解除、在最近一次统一刷新中脱离视野或已满血，立即切换为 `Order(u.id, "idle")`，绝不追踪迷雾位置。
  - 当 `combat.separation(u, target, uspec, tspec) > range + 1e-8` 时，调用 `combat.travel(w, u, target.pos, stop, moves)` 靠近（`stop = range + my_extent + target_radius`）。
  - 进入范围后每拍回复 $\Delta\text{hp} = \min(\text{tspec.hp} - \text{target.hp},\ \text{rate} / w.\text{hz})$，封顶于 `tspec.hp`，发出事件 `w.event("heal", u.id, target=target.id, amount=healed, hp=target.hp)`；满血当拍自动切回 `idle`。

## 简化与边界

- 地势修正采用单级阶梯倍率，不按高差层数线性叠加，也不提供坡面视线遮挡或射程变化。
- 现有 `Shot` 不携带发射点坐标与发射高程，因此地势修正仅通过 `adjust()` 作用于主弹丸；`splash()` 不从存活发射者反推高程，确保发射者飞行中移动或阵亡均不影响溅射结果。
- `FieldShot`（定义于 `sim/battlefield.py`）为 `frozen=True, slots=True` 的 `Shot` 子类，仅增加 `attacker: Spec` 字段（非 `Spec` 会抛出 `ValueError`），`dataclasses.asdict` 后可由 `World.checksum()` JSON 序列化并支持 `World.fork()` 与 `deepcopy`。`combat.py` 在挂载 `Battlefield` 实例且发射兵种配置于 `weapons` 时构造 `FieldShot`，`World(..., systems={"battlefield": ...})` 已统一接入构造、`heal` 命令分发、治疗规划与校验和。
- `w.grid` 是裁判网格；各席 `w.routes[seat]` 导航层不携带高程，也不参与本模块计算。
- 范围伤害按瞄准落点 `shot.aim` 结算，不模拟偏射随机落点偏移、障碍物遮挡或三维抛物线弹道。
- 治疗按每拍固定速率 `rate / w.hz` 结算，未模拟多治疗者同目标递减、治疗冷却蓄力、自动索敌回血或修理建筑/攻城器械。
- 仅使用可配置的离线研究参数，未与真实游戏数值逐帧校准。

## JSON 配置样例

```json
{
  "schema": "sim.battlefield.v1",
  "weapons": {
    "mangonel": {
      "radius": 1.5,
      "inner_radius": 0.5,
      "falloff": "linear",
      "scale": 1.0,
      "edge_scale": 0.25,
      "friendly_fire": "all",
      "friendly_scale": 0.5,
      "self_damage": false,
      "on_miss": "none",
      "min_damage": 0.0
    },
    "heavy_mortar": {
      "radius": 2.0,
      "inner_radius": 0.0,
      "falloff": "quadratic",
      "scale": 1.0,
      "edge_scale": 0.0,
      "friendly_fire": "own",
      "friendly_scale": 0.5,
      "on_miss": "splash",
      "miss_scale": 0.5,
      "min_damage": 1.0
    }
  },
  "elevation": {
    "high_multiplier": 1.25,
    "low_multiplier": 0.75,
    "threshold": 0.0,
    "min_damage": 1.0
  },
  "healers": {
    "monk": {
      "range": 4.0,
      "rate": 4.0,
      "self_heal": false,
      "exclude_groups": ["ship"],
      "exclude_kinds": []
    }
  }
}
```

## 独立验证

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_battlefield*.py' -v
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_field_combat*.py' -v
```
