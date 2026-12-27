# 精确目标点作搜索中心时的坐标单位

2026-12-26 · 基线 `d0f79ed` · [脚本宿主](script-host.md) · [测试](../sim/tests/test_host_search_center.py)

`up-set-precise-target-point` 之后用 `up-filter-distance` 搜索，严格模式可能以 `point:unchecked-search-center` 停止。宿主分别把中心当作整格和百分之一格，两种结论不同时不猜。现在，本次扫描能证明中心是地图内的整格坐标时按整格搜索，其余情形照旧停止。

## 复现

地图 40×27，村民站在格 (10, 8)，金矿在 (11.5, 8.5)，过滤距离 `-1` 到上限。

| 坐标来源 | setter | 上限 | 基线 | 现在 |
| --- | --- | --- | --- | --- |
| `up-get-point position-object` | 精确 | 3 | 停止 | 找到 1 处 |
| `up-get-point position-object` | 精确 | 40 | 找到 1 处 | 不变 |
| `up-get-point position-object` | 普通 | 3 | 找到 1 处 | 不变 |
| `set-goal` 写入 10、8 | 精确 | 3 | 停止 | **仍然停止** |
| `set-goal` 写入 10、8 | 精确 | 40 | 找到 1 处 | 不变 |
| `set-goal` 写入 10、8 | 普通 | 3 | 找到 1 处 | 不变 |

按整格算距离为 1.58，按百分之一格算约 14.2，因此上限 3 有分歧，上限 40 没有。

## 证据

2026-12-26 读取。AIRef 以 DE 为主，两处对 setter 的说明一致。

- UserPatch `reference.html`，SHA-256 `c51be0f45ff6f008812735be90ca59c698f28cd9e5147f4a9d724e92aed657f8`
- AIRef `js/commands.js`，2026-12-03 修改，SHA-256 `d8f1919e8cebf03665cc81b0a22f4ea5e3df02d6d7e9f9326459e1c1ff5ec921`

| 来源 | 原文 | 能证明什么 |
| --- | --- | --- |
| [UserPatch](https://userpatch.aiscripters.net/reference.html)、[AIRef](https://airef.github.io/commands/commands-details.html#up-set-precise-target-point) 的 `up-set-precise-target-point` | "identical to up-set-target-point, except it will not bound the point inside the map" | 限界不起作用时，两个 setter 等价 |
| 同上 | "A precise point is expected to be a normal point x100" | 约定的输入是百分之一格。同一条命令可能收到两种单位，数值本身不说明单位 |
| AIRef 对象字段 80 | "divides the target point's location by 100 before calculating the distance, even if the target point was set with up-set-target-point" | setter 不换算也不留单位标记，由读取方决定比例 |
| AIRef 对象字段 44 | "Do not use object-data-distance with a precise target point" | 普通距离字段不适用于精确点 |
| AIRef 对象字段 45 | "assumes the target point is a normal point" | 同上，且说明它固定按整格读取 |
| 两处的 `up-filter-distance` | "distance from the point specified by up-set-target-point" | 只定义了普通点。没有提到精确点 |
| 两处的 `up-get-point`、`up-copy-point`、`up-bound-point`，AIRef 对象字段 8、9 | 精确点示例先取 `up-get-point` 再乘 100，字段 8、9 为 "coordinate of the tile" | 这些命令产出整格坐标 |

没有找到说明 `up-filter-distance` 如何解释精确点的公开资料。由字段 44、45、80 可以推测过滤器总是按整格读取，那样所有来源都能放行。但这只是推断，没有实机对照，所以没有采用。

## 规则

放行须同时满足：

1. 两个寄存器的当前值都由本次扫描内的整格来源写入，横纵坐标没有错位。
2. 之后没有任何写入，写回相同的数也算写入。检查覆盖普通命令、间接写入、XS、批处理循环和原生加速。
3. 坐标在地图内，普通 setter 的限界不会改动它。

| 类别 | 命令 |
| --- | --- |
| 整格来源 | `up-get-point`，返回 (-1,-1) 时除外。`up-get-object-data`、`up-get-object-target-data` 的字段 8、9，没有对象时除外 |
| 保留来源 | `up-copy-point`、`up-bound-point`、选项 0 的 `up-bound-precise-point`。源点未知时结果仍未知 |
| 回读目标点 | `up-get-point position-point` 仅在本次扫描已设置普通点或已证明的点时有效 |

来源按寄存器分别记录。先用 `up-copy-point` 保留副本，再对原点或其他点做运算，不影响副本，可以从副本设置中心。改动副本本身，或改用运算后的点，仍会停止。`KeptCopyTests` 用多组寄存器位置覆盖这两个方向，并在双席对局中复验。

setter 保存的是值。之后改写原寄存器不影响目标点，最后一次 setter 决定当前状态，重置搜索和过滤器不改变它。

本机真实脚本复验（2026-12-26，由维护者完成）确认，首个阻塞在两席都是同一次扫描内的这种写法。

## 仍会停止

下列来源只在两种比例会得出不同结论时停止，原因代码不变：

- 脚本写入的字面量，包括看似整格的 10、8
- 乘以 100 的点、字段 38 和 39、选项 1 的 `up-bound-precise-point`
- 用 `up-modify-goal … g:=` 逐个复制的坐标。原生加速只上报写入，不上报来源，单独在 Python 放行会使两条路径不一致
- `up-add-point`、`up-lerp-*`、`up-cross-tiles` 的结果
- 地图外的点和失败值 (-1,-1)
- 上一次扫描留下的坐标或精确目标点。同一扫描内重新读取并设置即可

## 存档与摘要

来源只存在于单次扫描。`State`、`memory`、快照格式和 `machine_digest` 的组成都没有变化。

用基线代码写出 16 拍的恢复档，再用新代码恢复：没有分歧的严格档和诊断档均逐字节一致。若旧诊断档记录过 `point:unchecked-search-center`，而该来源现在可证明，近似标记会消失，恢复时会以 `diverged` 拒绝。这类档须用原版本恢复或重录。直接快照只认写出它的模拟器版本，这一点没有变化。

## 复测

```sh
python -E -S -B -m unittest sim.tests.test_host_search_center sim.tests.test_host_resources
SIM_NATIVE_AI_LIBRARY=/absolute/path/to/library python -B -m unittest sim.tests.test_host_search_center sim.tests.test_native_ai
```

对真实脚本运行 `python -m sim.per strict …`。若 `first_failure.reason` 仍是 `point:unchecked-search-center`：

1. 记下 `first_failure.rule`，沿执行顺序往回找到最近一次 `up-set-precise-target-point`。
2. 找出它读取的两个寄存器各自最后一次写入的命令，以及是否在同一次扫描。
3. 反馈命令名、是否跨扫描、过滤上下限的数量级即可，不需要脚本原文。

## 未处理

- 实机中 `up-filter-distance` 对乘 100 的点怎样取值。需要在 DE 里用已知距离的金矿、上限 3 和乘 100 的中心做一次对照。
- AIRef 2025-07-03 的已知问题称，DE 的字段 80 从目标点所在格的左角量起。宿主按精确点计算，本次未改。
- `up-target-point 0` 在战略数 292 为 6 时直接使用目标点原值，没有除以 100。公开脚本 [The General 1.3](https://github.com/airef/the-general-ai) 有这种写法。这属于移动命令，本次未改。
