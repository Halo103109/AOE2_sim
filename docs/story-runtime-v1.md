# V1-01 独立剧情解释器

适用范围是 Python 3.11+ 标准库、原创程序和纯事实快照。此处定义项目自己的 v1 语义。没有验证与任何 DE 版本的等价性。包内仅使用相对导入和标准库，不创建 World、不接入 Session、不改启动指纹。仓库根目录导入 `sim.story` 仍会执行原有父包初始化。独立性测试把 `sim/` 放到子进程搜索路径后直接导入 `story`，关闭 site 并确认没有加载 sim 或 tools。现有安装包清单未改动，本单按源码使用。

## 从纯程序开始

在仓库根目录执行下面的 Python 代码即可复验[原创计数器](../tests/fixtures/story_runtime/counter.json)。示例中场景摘要标识独立测试输入。与 IR 关联时必须改用下文适配层核对过的身份。

```python
from hashlib import sha256
from pathlib import Path
from sim.story import Binding, StoryRuntime, load_program

program = load_program(Path("tests/fixtures/story_runtime/counter.json").read_bytes())
identity = Binding(sha256(b"original standalone fixture").hexdigest(),
                   program.program_digest, None, "fixture.v1", "fixture.context.v1")
engine = StoryRuntime(program, identity)
state = engine.initial()
for tick in range(11):
    result = engine.step(state, tick)
    state = result.state
    if result.fired:
        print(tick, result.fired, dict(state.variables))
assert dict(state.variables) == {"n": 3, "score": 34}
assert engine.restore(engine.save(state)) == state
```

| 拍 | 执行 | 拍末 n | 拍末 score |
|---|---|---:|---:|
| 0 | boot 排定第 2 拍启动 pulse | 0 | 1 |
| 2 | pulse 计时起点，已过 0 拍 | 0 | 1 |
| 4 | pulse 第一次到期 | 1 | 11 |
| 7 | pulse 冷却结束 | 2 | 21 |
| 10 | pulse 达上限，finish 读到 n 为 3 | 3 | 34 |

## 程序与身份

`sim.story.v1` 统一版本化 StorySpec、TriggerSpec、ConditionSpec、EffectSpec。记录使用冻结 dataclass 和元组。JSON 输入为 UTF-8 字节，元组写作数组，禁止重复键和未知字段。顶层字段为 schema、variables 和 triggers。变量为按声明顺序排列的名称与初值对，变量名和触发器 ID 各自唯一。标识符匹配 `[A-Za-z][A-Za-z0-9_.-]{0,127}`，区分大小写。全部整数限有符号 64 位，拒绝布尔值和浮点数。

每个触发器必填 id、execution_order、display_order、condition 和非空 effects。两个序号均为非负整数。enabled 默认为 true，max_fires 默认为 1，cooldown 默认为 0。可前向引用，构造程序时连未启用和短路的分支一起检查。程序摘要是补齐默认值后，按键排序、紧凑分隔、保留数组顺序、无末尾换行的 UTF-8 JSON 的 SHA-256。声明顺序和显示序号参与摘要。程序不含场景摘要，避免与 IR 描述中的 program_digest 相互依赖。

指令都有 op 和 args。表内每个逗号隔开的参数占一个数组元素。

| op | args | 语义 |
|---|---|---|
| always、init | 空数组 | 恒真、仅第 0 拍为真 |
| timer | 非负拍数 | 触发器累计活动时长大于等于阈值 |
| compare | 变量名，比较符，右值 | 支持 `== != < <= > >=` |
| and、or、not | 子条件 | 前两种至少两个，从左到右短路。not 恰好一个 |
| in_area | Target | 调用本拍的纯事实接口 |
| set、add、sub、mul、div、mod | 变量名，右值 | 赋值或用旧值计算后回写 |
| activate | 目标 ID，非负延迟，restart 或 resume | 启动已关闭且仍有次数的目标 |
| deactivate | 目标 ID | 关闭并取消待启动计划 |
| signal | Target | 追加一条世界意图 |

右值为整数常量或变量名。除法向零截断，余数等于被除数减去截断商与除数之积。计算使用整数，结果溢出不回绕。除数为常量零时拒绝程序，变量零在执行时中止本拍。最小整数除以 -1 溢出，取余为 0。

## 每拍顺序与冲突

1. initial() 生成 tick 为 -1 的初态。第一次 step 必须传 0，之后每次加 1。跳拍、重入已提交的拍或负拍均失败。对同一旧快照重放会得到独立结果。
2. 初始启用的触发器从第 0 拍计时。先对上一拍已活动的项累计 1 拍，再按 `(execution_order, id)` 升序各访问一次。display_order 不参与调度。关闭、尚未启动或距上次触发不足 cooldown 拍的项跳过。冷却按绝对拍差计算，暂停期间也走时。
3. 条件满足后，先增加次数、记录 last_fire、将 elapsed 清零，再依序执行效果。max_fires 为 1 表示一次性，大于 1 表示有限循环。达到上限即永久关闭，禁止重置次数或用自激活绕过冷却。拒绝零、负数、null 等无界约定。
4. 后续效果和触发器立即读到本拍较早的写入。同一变量的多次赋值以后写为准。关闭会阻止尚未执行的目标，不能撤销已经执行的效果，也不截断当前效果列表。
5. 在 t 拍激活时，起点为 `t + max(1, delay)`。延迟 0 或 1 都从下一拍起生效，等待期间不累计时间。restart 清零计时，resume 保留暂停时的累计值。对已启动或待启动的目标重复激活无效。先关后开按新起点，先开后关则取消。循环每次成功后重新计时，零冷却仍最多每拍一次。
6. 所有修改和意图先留在本次调用内部。全部完成才返回 StepResult，包含新状态、按序触发的 ID 和意图。错误抛 StoryError，带 code 与 path。调用方保留原快照即可重试，无需撤销写入。

## 事实、意图与证据边界

Target 包含实体 ref、区域 area 和正整数席位 seat。席位仅为查询上下文，不推断所有权或存活。Facts.in_area(tick, target) 必须从相同快照纯读取并返回 bool。无提供者、缺失事实、异常或非布尔结果都会中止本拍。解释器无法撤销调用方自身的副作用。

signal 只返回 Intent，包含绑定身份、tick、本拍从零开始的 ordinal、trigger_id、effect_index、op 和 target。外部回执为 Receipt(intent, accepted, code)。StepResult.check_receipts 要求逐条按原序一一匹配，允许明确拒绝。回执不更新状态，也不证明世界已经结算。本单未实现真实增援、外交、训练、XS 或剧情开局。

[测试适配层](../tests/test_story_runtime_ir.py)只从 `tools.scenario_ir` 公共入口读取[并行契约](scenario-ir-contract.md)。对合成夹具使用空清单和 fixture.context.v1，提供清单时核对其场景摘要。ArtifactHeader 的 component 为 story，跨组件通过 require_same_input 对齐场景摘要、清单摘要、契约版本和 context_id。仅对 available、格式 sim.story.v1、format_version 为 1、摘要和计数吻合且静态引用可解析的独立程序提供绑定。条件数包含组合节点。XS、未核实的外部依赖和未分类实体阻止绑定。

适配层的 CompatibilityReport 只提供 story 的证据。静态绑定成功仍保留 dynamic_story 为 NOT_CHECKED，真实世界交互和开局另记未核实项。用 merge_reports 保留 IR 和既有问题。F07、F08 原始描述只有元数据，F08 还含 XS。F09 没有剧情描述，来源对象 901 未分类。测试以独立合成变体核验程序，未把任何原始场景标成可玩或授予训练资格。

## 存档与预算

`sim.story_state.v1` 统一版本化 StoryState 和 TriggerState。存档包含五项 Binding 身份、最后提交拍、声明序变量和执行序触发器。starts_at 为 null 表示关闭，大于当前拍表示待启动。elapsed、count、last_fire 分别记录活动时长、已触发次数与上次触发拍。save 使用程序摘要相同的规范编码，restore 仅接受规范字节，并核对身份、结构、名称、次序和时间计数约束。存档不含外部事实和待处理回执。fork 复用不可变子记录。调用方保管每个分支的快照、输入和回执，恢复校验不证明快照的历史来源。

程序 JSON 上限 16 MiB，存档上限 4 MiB。最多 4096 个变量、4096 个触发器、65536 个条件与效果节点，条件树最多 32 层。每拍 Budget 默认允许 65536 次操作和 1024 条意图。每个触发器槽位、实际访问的条件节点和实际执行的效果各计一次。超限抛 STORY_BUDGET。只有意图预算允许为零。
