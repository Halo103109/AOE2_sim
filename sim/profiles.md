# 文明、时代与生产路径

`reference.json` 保留初始的 32 个对象和 9 项研究。`standard.json` 是附加规则示例，共 44 个对象、23 项研究和三种人为设定的文明效果。它们用于验证规则能否组合，没有针对任何真实文明校准。可在只含 `sim/` 的目录使用以下入口。

```powershell
py -3.11 -E -S -B -m sim list --rules sim/standard.json
py -3.11 -E -S -B -m sim match --teams 1,1,2 --civs agrarian,maritime,cavalry --ages 1,2,3 --terrain coast --rules sim/standard.json --seconds 120
py -3.11 -E -S -B -m sim arena --left knight:4 --left-tech bloodlines --left-civ cavalry --left-age 3 --right knight:4 --right-civ maritime --rules sim/standard.json --pairs 1
```

## 规则与状态

- `Slot.civ`、`Match.civs` 和 `Army.civ` 选择规则内的名称。空名称使用基础参数。常规局默认从时代 1 开始，竞技场默认时代 4。竞技场可直接指定已在场的部队和已研究的技术，跳过训练前置。文明禁用仍生效。
- 每个席位的 `Rules.profile(civ, researched)` 单独计算对象、科技、产率、可再生库存、替代关系和禁用项。观察只包含本席参数、公开存活席位和可见对象。已建设的房屋供给与文明额外供给分开计算，均受对局上限约束。
- `requires` 必须全部满足。`requires_any` 中至少 `min_required` 种不同已完工对象或已完成技术才有效，`bypass_any` 列举可直接满足这一条数量条件的替代项，不能绕过时代和固定前置。`producer` 和可选 `producers` 中的生产地点可任选其一。
- `effects` 可按具体名称或 `group:组名` 选择对象。先乘 `multiply`、再加 `add`，费用各项按 `cost` 倍率独立取整。`rates` 修改采集速度。`supplies` 只增加后建和续种农田的资源量。`convert` 或 `conversions` 同步更新已有部队和生产队列，保留剩余工时及实际支付。现有生命按比例换算。
- 只有 `extends: "reference"` 允许增量继承。场景不能指定其他本地文件作为父规则。导出和存档保存展开后的规则。自定义参数需确保生产路径可达，当前解释器不保证任意配置都有完整开局策略。

要查看某个数值由哪些文明和科技逐步改成，用[属性溯源](provenance.md)。

[组合与隔离测试](tests/test_civilizations.py)包含不同席位同时研究、多生产地点、同档升级、排队中转型、成本和资源守恒。[本地目录生成](../docs/sim-catalog.md)另有可选的实机版本参数适配，覆盖范围与这里的演示配置分别记录。
