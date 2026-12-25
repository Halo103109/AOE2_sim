# 资源经济原生内核（`aoes_economy_*` v1）

[Rust](src/economy.rs) · [Python 适配器](economy.py) · [场景对照](../native_economy_check.py) · [测试](../tests/test_native_economy.py)

默认仍由 Python 结算。`use_economy` 只在显式传入可信本地库时启用经济内核，与 `use_native`（视野、寻路、移动）互不影响，可以嵌套使用同一个库：

```python
from sim.native.economy import use_economy

with use_economy("/abs/path/to/libaoes_native.so") as api:
    world.step(intents)
    print(api.calls, api.completed, api.fallbacks)
```

规则、事件顺序和全部状态留在原 Python 模块。每次调用只传入一次计算的数值，Rust 不保存世界、席位或跨调用数据，因此快照、分支和存档格式不变，可以中途更换引擎。

## 覆盖范围

| 内核 | 计算 | 调用处 |
|---|---|---|
| `post` | 四资源足额检查与扣款、入账、只记账、直接借记 | 生产、研究、建造、补种、维修付款；取消与拆除退款；存放；买卖、贡品和商路收支；阵亡时的在途资源与中断订单 |
| `labor` | 每秒百万分之一单位的采集量，按偶数舍入 | 每次采集 |
| `gather` | 累计、取整、余量保留、容量与余矿上限 | 采集，含已登记来源的普通节点 |
| `clocks` | 全部生产队列首项同拍倒计时 | `economy.produce` |
| `raise` | 施工每拍生命值与上限 | 建造 |
| `assist` | 额外建造者的分数工时 | `construction.contribute` |
| `refund` | 未完工建筑按剩余工时退款 | `cancel_build` |
| `repair` | 维修分数累计、向上取整应付额、六位小数生命值 | `construction.plan` |
| `market` | 成交金币与下一档价格 | `buy`、`sell` |
| `tribute` | 固定份额或净额请求的到账与税 | `tribute` |
| `route_value` | 商路单程收益 | 商路装货与存档校验 |
| `balanced` | 单席四资源复式核对 | `economy.audit` |

同拍竞争仍按单位顺序逐个结算：先到者取走最后一份资源，后到者在同一拍看到余量为零。

## 未覆盖，仍由 Python 执行

- 有 `yield_ratios` 的来源：`labor` 使用 Rust，其余换算和装载使用 Python，计入 `gather:yield_conversion`。
- 来源系统的准备时间、衰减、生长和倍率。
- 选择存放点、返程路线、接触判定。
- 命令合法性、人口与住房、出生位置、科技效果、研究完成。
- 完工时的最终六位舍入、农田新库存、市场公开报价和 `Exchange` 明细账。
- `endgame` 清场记账和 `objectives` 奖励入账。

这些分支除第一项外从不请求 Rust，所以不出现在 `fallbacks` 中。

## 数值范围与错误

- 整数为 `int64`，中间积为带溢出检查的 `i128`。分数始终约分，不转为浮点累计。
- 超出 `int64`、分数过大或整数超过 2^53 而需要转成双精度时，本次计算改用 Python，结果仍精确，并以 `内核:range` 计数。`type` 和 `amount` 表示非整数或负数金额。
- 回退发生在写回之前。每个函数只接受下表列出的返回值，其他返回值抛出 `RuntimeError`，不会回退。`completed` 只统计得到结果的调用。
- 输出长度先于计算检查。长度错误时总是返回 `-1`，付款不足也不例外。
- 库中没有这组符号或版本不是 1 时，`use_economy` 拒绝进入。原 [ABI v1](abi.md) 的函数、版本号和旧库加载方式不变。

## C 接口

返回 `-1` 表示参数无效，`-3` 表示超出精确范围，两种情况都不写输出。长度均为元素数，输入与输出不得重叠。`I`、`J`、`D`、`Z` 沿用 [ABI 文档](abi.md)，`Q` 为 `int64_t`。除 `version` 外均返回 `J`。

| 函数 | 参数 | 成功返回 |
|---|---|---|
| `aoes_economy_version` | `()` | `I`，固定为 1 |
| `aoes_economy_post` | `I mode, Q* [库存4 账目4 金额4], Z 12, Q* [库存4 账目4], Z 8`；`mode` 为 0 付款、1 入账、2 记账、3 借记 | 1，付款不足为 0 |
| `aoes_economy_labor` | `D rate, D multiplier, Q* out, Z 1` | 1 |
| `aoes_economy_gather` | `Q* [新增 累计 hz 容量 携带 余量 已采], Z 7, Q* [单位 累计 携带 余量 已采], Z 5` | 1 |
| `aoes_economy_clocks` | `Q* ticks, Z n, Q* out, Z n` | 1 |
| `aoes_economy_raise` | `D hp, D maximum, Q ticks, D* out, Z 1` | 1，达到上限为 2 |
| `aoes_economy_assist` | `Q* [余数 分子分母, 份额 分子分母], Z 4, Q* [余数], Z 2` | 完整工时 0 或 1 |
| `aoes_economy_refund` | `Q* [已付4 剩余 总计 比例分子分母], Z 8, Q* [退款4], Z 4` | 1 |
| `aoes_economy_repair` | `Q* [生命 上限 步长 比例 累计×4（均为分数） 已付4 造价4], Z 24, Q* [完成 生命 累计×4 应付4], Z 15, D* 显示生命, Z 1` | 1 |
| `aoes_economy_market` | `I sell, Q* [价格 步长 下限 上限 手续费], Z 5, Q* [金币 新价], Z 2` | 1 |
| `aoes_economy_tribute` | `I net, Q* [金额 库存 税率], Z 3, Q* [到账 税], Z 2` | 1 |
| `aoes_economy_route_value` | `D distance, D linear, D quadratic, D minimum, Q percent, Q cap, Q* out, Z 1` | 1 |
| `aoes_economy_balanced` | `Q* [库存 初始 已采 已存 携带 丢失 退款 支出 贸易入 贸易出 目标入]×4, Z 44` | 1 平衡，0 不平衡 |

## 验证

```sh
cargo test --offline --manifest-path sim/native/Cargo.toml
cargo build --release --offline --manifest-path sim/native/Cargo.toml
SIM_NATIVE_LIBRARY=/abs/path/to/libaoes_native.so python -m unittest sim.tests.test_native_economy
python -m sim.native_economy_check /abs/path/to/libaoes_native.so --repeats 5 --output data/native-economy.json
```

六个短场景逐拍比较账本、状态摘要、事件、回执和各席观察，并在半程用快照和分支切换引擎。报告给出各内核的调用次数、回退原因和整段用时。`median_ratio` 小于 1 表示 Rust 更慢。未设置 `SIM_NATIVE_LIBRARY` 时，真实内核测试会跳过。

## 耗时构成

`use_economy(path, timed=True)` 返回带计时的适配器，`api.nanoseconds` 把每个内核的时间分为 `pack`（调用前的打包）、`call`（外部调用，含 `ctypes`）、`apply`（检查和写回）和 `declined`（没有进入库的计算）。默认的适配器不含计时代码。核对工具的 `tick_us` 给出每拍总用时和这四部分，单位为微秒。计时本身有开销，各部分只宜互相比较。

一次共享虚拟机上的短测量（2 核，Python 3.12，`--repeats 5`）仅供参考：

| 场景 | Python 用时 / Rust 用时 | 每拍总计 | `pack` | `call` | `apply` |
|---|---:|---:|---:|---:|---:|
| `harvest` | 0.86 | 216 | 42 | 22 | 14 |
| `fields` | 0.65 | 304 | 30 | 27 | 6 |
| `building` | 0.83 | 154 | 20 | 12 | 11 |
| `trade` | 0.93 | 125 | 2 | 1 | 1 |
| `extremes` | 1.07 | 43 | 7 | 3 | 3 |
| `sources` | 0.77 | 139 | 14 | 8 | 5 |

在这次测量中，除 `extremes` 外启用本模块都更慢。打包和写回通常多于调用本身，而每拍的大部分时间在模拟器其余的 Python 代码中，合并调用最多只能省下表中三列。因此本模块保持可选，暂不改为批量接口。正式的性能结论须在独立机器上测量。
