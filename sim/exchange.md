# CORE-05 · 市场交换、进贡和陆海贸易

[入口](exchange.py) · [测试](tests/test_exchange.py) · [模拟器](README.md)

`sim.exchange` 是可选的离线研究抽象，只依赖标准库和 `sim/` 现有模块，不导入 `World`。主控实例化 `Exchange(config)` 挂到 `w.exchange`，并按下文顺序调用接口。未挂载时核心玩法不受影响。

```powershell
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_exchange*.py'
```

## 配置

`config` 是可 JSON 序列化的字典。省略的键取默认值，未知键、类型错误或可套利的组合会抛出 `ValueError`。可带 `"schema": "sim.exchange.v1"`。

| 键 | 默认 | 含义 |
|---|---:|---|
| `market` / `dock` | `"market"` / `"dock"` | 市场和码头的类型名。`dock` 可为 `null`，表示关闭海贸 |
| `trade_cart` / `trade_ship` | `"trade_cart"` / `"trade_ship"` | 贸易车和商船的类型名，可为 `null` |
| `lot` | 100 | 一手买卖的资源数量 |
| `tribute_lot` | `null` | 一手进贡数量，`null` 时等于 `lot` |
| `prices` | food 100, wood 100, stone 130 | 每手的起始金价，可只覆盖部分资源 |
| `price_min` / `price_max` | 20 / 9999 | 每手金价的上下限 |
| `price_step` | 3 | 每笔交易后价格的变动量，至少 1 |
| `sell_fee` | 30 | 卖出损耗百分比，1 到 99 |
| `tribute_tax` | 30 | 进贡税百分比，0 到 99，向上取整 |
| `route_linear` / `route_quadratic` | 0.25 / 0.01 | 往返一趟的收益系数，按格计 |
| `route_min_distance` | 10 | 两站中心距离低于此值时拒单 |
| `route_cap` | 500 | 单趟收益上限 |
| `cart_percent` / `ship_percent` | 100 / 100 | 车和船的收益百分比 |
| `own_routes` | `false` | 是否允许在本方两座站点之间往返，供单挑等无盟友对局使用 |

类型名只需与所用规则文件一致。参考规则里没有贸易车和商船，测试用自定义规则补充，也测了 `bazaar`/`caravan`/`harbor`/`cog` 等改名配置。

## 接口

| 方法 | 说明 |
|---|---|
| `command(w, u, order)` | 处理 `buy`、`sell`、`tribute`、`trade`。返回 `''` 表示已生效，否则返回拒绝原因，拒绝时不改任何状态 |
| `plan(w, u, moves)` | 主控在 `w.step` 中对 `u.order.verb == "trade"` 的单位逐拍调用，最多切换一个阶段并调用一次 `combat.travel` |
| `cancel(w, u)` | 其他命令替换商路时调用。未入库的货物作废 |
| `on_death(w, u)` | 任何单位从 `w.units` 移除后调用。清理商路，本方站点被毁时结束依赖它的商路 |
| `state()` | 返回配置、价格、商路、细分指标和计数，全部可 JSON 序列化 |
| `Exchange.restore(state)` | `state()` 的逆操作 |
| `quotes()` | 当前公开报价，`Quote(item, lot, buy, sell)` 组成的元组，下一笔交易前保持不变 |
| `route_value(distance, ship=False)` | 给定两站距离时单趟的金币收益 |
| `check(w)` | 账目自检：各席 `trade_in`/`trade_out` 必须等于细分指标之和，进贡总量守恒 |

Order 不扩字段：

- `Order(market, "buy"/"sell", item=资源)`：actor 是本方已完工的市场。`gold` 是计价货币，不能买卖。
- `Order(market, "tribute", target=玩家编号, item=资源)`：可进贡四种资源。
- `Order(cart_or_ship, "trade", target=句柄)`：句柄取自本席当前可见的同盟市场或码头，由 `p.identities` 和 `p.visible` 解析。真实 ID 一律按未见处理。开启 `own_routes` 后才接受本方站点的真实 ID，因为本方 ID 在 `View.own` 中本就公开。`u.order` 只保存公开句柄。

拒绝原因：`unknown`、`unavailable`、`not_market`、`not_tradable`、`resources`、`unknown_player`、`self_tribute`、`not_allied`、`defeated_player`、`unknown_item`、`not_trader`、`no_visible_station`、`not_station`、`no_home_station`、`too_close`。看不见的句柄、已从记忆中消失的句柄和敌方真实 ID 都返回 `no_visible_station`，不区分是否存在。

## 账目

主控在 audit 中加 `trade_in`，减 `trade_out`，两者都是正数向量：

- 买入：`trade_out` 记金币，`trade_in` 记一手资源。
- 卖出：`trade_out` 记一手资源，`trade_in` 记金币。
- 进贡：发出方 `trade_out` 记一手，接收方 `trade_in` 记扣税后的数量。税额被销毁，记在发出方的 `tribute_tax` 指标里。
- 商路：完成往返时 `trade_in` 记金币。

细分指标只存在 `state()["metrics"]`，不写入 `p.totals`，包括 `market_bought`、`market_paid`、`market_sold`、`market_earned`、`tribute_sent`、`tribute_received`、`tribute_tax`、`route_income`、`route_lost`。`route_lost` 记录因打断、站毁或阵亡作废的已装货价值，不影响库存。计数在 `state()["counts"]`。

## 每拍顺序

建议主控的 `w.step` 按以下顺序调用，测试中的 `Harness` 也按这个顺序逐拍驱动：

1. `_refresh()` 冻结视野。
2. 处理意图。`buy`/`sell`/`tribute`/`trade` 交给 `command`，其他命令若替换了 `trade` 订单就调用 `cancel`。
3. 按 `w.units` 顺序规划。`trade` 订单调用 `plan`，其余交给 economy 或 combat。
4. `combat.move` 用真实碰撞统一提交位移，然后开火、结算伤害。每个被移除的单位都调用 `on_death`。
5. 生产、胜负判定。

## 计价

市场价格对所有席位共享并公开，每种资源一条整数价格阶梯：

- 买入一手支付当前价 `P`，价格升至 `min(max, P + step)`。
- 卖出一手先把价格降至 `P' = max(min, P - step)`，收到 `floor(P' × (100 - fee) / 100)`。

买入付的是台阶下端，卖出按回落后的下端计价再扣损耗，所以同一资源任何回到原持仓的买卖循环都会亏金，触及上下限时也一样。配置校验要求 `price_min` 扣损耗后仍至少值 1 金。测试对每个起始价做了先买后卖和先卖后买的遍历，并用随机游走验证。

商路收益为 `min(cap, floor((linear × d + quadratic × d²) × percent / 100))`。`d` 是母站与目的站中心的直线距离，在装货时按公开位置算定。

## 商路循环

1. 接单时选定母站：车对应市场、船对应码头，在本方已完工的该类站点中取离单位最近的一座，距离相同取较小的 ID。母站在本条商路内固定，被毁后商路结束。
2. 单位不在母站旁时，先回母站（阶段 `home`），这一段不计收益。
3. 前往目的站（`out`）。目的站可见且接触时装货，记下收益（`back`）。
4. 返回母站后入账，再自动开始下一趟。

规则：

- 每拍最多切换一个阶段，单位不能同时接触两站。站点过近时拒单。
- 重复下达相同的 `trade` 订单不重置进度，不额外结算，也不重新查看目的站。
- 被其他命令打断后，已装货物作废。重新下单要从母站完整跑一趟。
- 封路时单位按 `combat.travel` 等待，不结算。障碍消失、路线图更新后继续。
- 目的站不在视野时，行进目标取本席记忆中的位置。看不见的目的站被毁时行为不变，直到本席看到该位置、记忆被清除，才以 `destination_lost` 结束。
- 单位阵亡时商路和货物一并清除。

## 局限

- 价格是全局公开的。其他席位能从报价变化推断有人交易，这是有意的设计。
- 没有共享视野。下单时目的站必须在本席自己的视野中，通常要先侦察盟友基地。
- 收益按站点直线距离计算，不按实际路径。绕路、封路只增加耗时。
- 贸易单位视野需大于站点半宽加接触距离，否则到站后看不到目的站，会停在原地等待。
- 默认不允许本方站点互贸，单挑中商路没有收益，需要时开启 `own_routes`。
- 目的站属于盟友时，盟友不分成。进贡即时到账，没有在途时间。
- `state()` 含裁判侧真实 ID，只供存档和复现，不能交给策略。
- 贸易单位的训练、成本和人口由规则文件和 economy 管理，本模块不检查。
