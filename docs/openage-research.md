# Openage 源码核对：对模拟器的参考价值

2026-12-25，对应 [#74](https://github.com/Halo103109/AOE2_sim/issues/74)。只读开源文本，没有编译或运行 openage，没有接触游戏文件，没有改动我方程序。

## 结论

1. **不能替换我方引擎，也不能当决定版的真值。** 单位目前只会待机和移动。没有战斗、采集、生产、视野、AI 和存档。
2. **最值得借鉴的是四个设计：** 寻路按分区失效、属性按时间存关键帧、科技按补丁顺序叠加、单位流程写成显式的图。前三个能对应到我方的具体缺口。
3. **确定性和无界面运行，我方已经领先。** openage 的无界面模式仍由真实时钟推进，源码里还有几处顺序不固定。
4. **顺带测到我方一个缺口，建议最先处理：** 远处盖一座无关房屋，会让全席行进中的单位重新寻路，并改变行军轨迹。小场景中最大偏离 4.3 格，见[测量](#我方测量)。
5. **决定版转换器“登记了”不等于“实现了”。** 53 项单位属性处理中 32 项是空函数，81 项文明资源处理中 73 项是空函数，而且空函数不会告警。

## 版本与许可

| 项目 | 提交 | 日期 | 许可 |
|---|---|---|---|
| [SFTtech/openage](https://github.com/SFTtech/openage/tree/600a29efc622c575f92668ac98b6e09b2ef1843c) | `600a29efc622c575f92668ac98b6e09b2ef1843c`，核对时是 `master` 最新 | 2026-12-23 | GPL-3.0 或更新，见 [`copying.md`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/copying.md)。个别第三方文件另有许可 |
| [SFTtech/nyan](https://github.com/SFTtech/nyan/tree/f64ed1e9db08ffb6de66f9136cef8cd82e2ca00c) | `f64ed1e9db08ffb6de66f9136cef8cd82e2ca00c` | 2026-10-20 推送 | LGPL-3.0 或更新 |
| AOE2_sim | `a757f3e636c2ddf22817995db64fb5cf0ab84e43` | 工单基线 | MIT |

我方是 MIT。把 openage 代码复制、翻译或移植进来，会带来 GPL 义务，所以下文只借鉴思路，实现应自行编写。以上不是法律意见。

证据分三类：

- **源码**：读到了实现及其调用处。
- **作者声明**：只见于 README 或设计文档。
- **推断**：我从代码推出，没有运行验证。

## 哪些已实现，哪些只是目标

README 自述：[“gameplay” 基本不可用](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/README.md#L80)。源码与此一致。

| 领域 | 已有实现 | 尚无实现或未接通 |
|---|---|---|
| 事件与时间 | 事件队列、依赖重排、定点时间、曲线，有单元测试 | 固定步长驱动 |
| 单位活动 | 流程图执行器、待机、移动、等待命令 | 攻击、采集、建造。[系统编号](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/system/types.h#L11-L20)只有待机、移动和流程推进 |
| 组件 | [九种](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/component/types.h)：位置、命令队列、归属、活动、待机、转向、移动、可选中、生命 | 生命值会初始化，但 `Live::set_attribute` 没有调用者，所以不会掉血 |
| 朝向与动画 | 转向耗时、角度曲线、按角度选图、按时间选帧 | 声音、攻击动画 |
| 渲染分离 | 渲染器可选，单向接收位置、角度和动画 | 界面仍是测试页面 |
| 寻路 | 分区、入口图、流场，有单元测试 | 建筑阻挡、单位碰撞、运行中改地形 |
| 地形 | 分块地形与每类移动的通行成本 | 游戏中固定生成 20×20 的测试地图 |
| 视野 | 无 | nyan 接口文档有 `LineOfSight`，C++ 中没有对应代码 |
| 科技与文明 | 每位玩家独立的数据视图 | 引擎从不套用科技补丁 |
| 决定版转换 | 读取 DAT、生成 nyan、图形转换 | 大量科技效果为空，地形和声音导出待办 |
| AI | 无 | [早期草稿](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/doc/ideas/ai.md#L5)，自述接口尚不存在 |
| 存档与分支 | 无 | [`UnorderedMap::clean`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/curve/container/map.h#L191-L194) 只有一句“存到文件”的待办 |
| 联网与脚本 | 无 | 属于[目标架构](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/doc/code/architecture.md#L74-L88) |

## 源码逐项核对

### 1. 事件循环与时钟

[`EventLoop::reach_time`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/event/event_loop.cpp#L71-L107) 把世界推进到指定时刻，依次处理到期事件，直到不再产生新事件。它没有固定拍数。对象变化时，依赖它的事件会重新估算触发时间。

**无界面**：[`Engine::loop`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/engine/engine.cpp#L50-L87) 的 `HEADLESS` 模式不创建渲染器，这部分是真的。但还不能用来批量模拟：

- [`GameSimulation::run`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/simulation.cpp#L45-L52) 每次读取真实时钟，[`Clock::update_time`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/time/clock.cpp#L27-L60) 按实际经过的毫秒推进。
- 生成单位和下命令只来自[输入控制器](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/input/controller/game/controller.cpp#L135-L163)，无界面时没有输入来源。
- 停止模拟只由[渲染器退出](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/presenter/presenter.cpp#L70-L76)触发。

`reach_time` 可以接收任意时刻，它的单元测试就是这样用的。因此推断：自写驱动、传入固定时刻，就能脱离真实时钟。现有入口没有这样做。

**确定性**：时间和坐标用定点数，这是好的起点。以下几处会破坏“同输入必同结果”，均为读代码所得，没有运行复现：

| 位置 | 问题 |
|---|---|
| [`Map::Map`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/map.cpp#L23-L37) | 按无序集合给寻路网格编号，作者注明“非确定” |
| [`PortalNode::exits_t`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/pathfinder.h#L193) | 以指针为键排序，等价路线的取舍可能随内存地址变化 |
| [`Event::operator<`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/event/event.cpp#L55-L57) | 只比较时间，同一时刻没有第二排序键 |
| [`phys2_delta::to_angle`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/coord/phys.cpp#L34-L46)、[`Interpolated::get`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/curve/interpolated.h#L68-L76) | 角度和插值仍用浮点，两处都留有待办 |

我方对照：[`World.step`](../sim/world.py) 固定步长，随机流按名称隔离，[`World.checksum`](../sim/world.py) 覆盖完整状态。**不建议改成事件驱动。**

### 2. 单位流程图

[`system::Activity::advance`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/system/activity.cpp#L30-L121) 沿图执行：任务节点做事，条件节点选路，事件节点登记等待并停下。被唤醒后先取消其他等待，再走下一步。[`EntityFactory::init_activity`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/entity_factory.cpp#L226-L363) 能从 nyan 数据生成这张图，同类单位共用。

边界：没有配置图的单位使用[写死的测试流程](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/entity_factory.cpp#L51-L109)，而且图里能执行的动作只有待机和移动。

我方对照：[`Unit`](../sim/model.py) 用 `order`、`aiming`、`windup`、`path`、`blocked`、`returning` 等字段组合表示状态，合法转换散在 [`combat.plan`](../sim/combat.py) 和 `economy.plan` 中，没有一处集中列出。

### 3. 移动、朝向与渲染分离

[`Move::move_default`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/system/move.cpp#L95-L187) 一次算完整段路程：每到拐点先按 `turn_speed` 原地转向，再直线前进，把结果写成位置和角度的关键帧。文档说这与《帝国时代》相同，这是作者声明，没有附实测。

渲染端 [`WorldObject::fetch_updates`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/renderer/stages/world/object.cpp#L51-L92) 只在有变化时同步曲线，再由 `update_uniforms` 按当前时间算出位置、朝向和帧号。模拟不等待渲染。

我方对照：

- 显示层的八方向和真实动作已由 #66、#77 合入，不需要再做。
- 内核没有朝向，单位可瞬间掉头。[改进清单](improvements.md) C01 已把“转身”列为待实测。
- 常规对局回放按 [`Tape`](../sim/studio/archive.py) 的步长每 2 秒存一帧，存满后再减半。[播放时停在上一帧，不插值](../studio/src/playback.ts)，所以看起来会跳。

### 4. 寻路

[`Pathfinder::get_path`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/pathfinder.cpp#L24-L190) 分两层：先在分区入口之间做 A*，再为经过的分区计算流场并取拐点。流场可供去往同一目标的多个单位共用。[`Integrator::get`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/integrator.cpp#L156-L219) 按分区缓存结果，并只在**该分区**成本变化时作废。

有三点不能照搬：

- **缓存实际用不上（推断）。** 地图把成本有效期设为 0，之后每次查询都判为过期。清除标记的 [`CostField::clear_dirty`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/cost_field.cpp#L59-L65) 没有调用者。
- **缓存键可能冲突（推断）。** [键](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/types.h#L120)只含入口号和分区号。每个网格的入口都[从 0 编号](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/pathfinding/grid.cpp#L67-L82)，却共用一个缓存。若只修好上一条，陆地和水路可能互相取错。
- **没有动态障碍。** 游戏中只有建图时设置一次成本，建筑不挡路，单位之间也不碰撞。

我方对照：[`Grid.route`](../sim/map.py) 有固定的平手规则，会处理贴边射程和镜像，并只使用本席已知的障碍，这些都比 openage 完整。缺口在失效范围：[`combat.travel`](../sim/combat.py) 的路径键包含整张图的 `routes.revision`，任何已知建筑变化都会让本席所有路径作废。

### 5. nyan、文明与科技

nyan 用继承和补丁描述数据。[`Transaction`](https://github.com/SFTtech/nyan/blob/f64ed1e9db08ffb6de66f9136cef8cd82e2ca00c/nyan/transaction.cpp) 在某个时刻套用补丁，下传到子视图并保留历史，[`View::get_raw`](https://github.com/SFTtech/nyan/blob/f64ed1e9db08ffb6de66f9136cef8cd82e2ca00c/nyan/view.h) 可按时刻查询。openage 给[每位玩家一个子视图](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/entity_factory.cpp#L136-L145)，科技因此互不影响。

边界：全仓库唯一创建补丁事务的地方是[乒乓演示](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/main/demo/pong/physics.cpp#L178)。游戏模拟没有研究流程，玩家资源和外交也是待办。

我方对照：[`civilizations.derive`](../sim/civilizations.py) 已能按席位隔离、按研究顺序叠加，并真实用于对局。缺的是来源：它只返回最终数值，不能回答“攻击 +3 分别来自哪项科技或文明加成”。

### 6. 决定版数据转换

[`DE2Processor`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/processor/conversion/de2/processor.py) 大量复用征服者版的处理步骤。用语法树统计函数体是否只返回空列表：

| 效果类别（[登记表](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/processor/conversion/de2/tech_subprocessor.py#L33-L173)） | 已登记 | 空函数 | 有实现 |
|---|---:|---:|---:|
| 单位属性 | 53 | 32 | 21 |
| 文明资源 | 81 | 73 | 8 |

- 决定版专用的 59 个处理函数（46 个资源、13 个属性）**全部为空**，包括蓄力攻击和招降修正。
- 编号完全没登记时会[告警](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/processor/conversion/de2/tech_subprocessor.py#L302-L309)。登记了但为空时，不会留下任何提示。
- 单位[只读 Gaia 一份](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/processor/conversion/de2/processor.py#L187-L195)，注释对“各文明相同”自带问号。[#76 的报告](genieutils-research.md)指出数值按文明分槽，不能只读 Gaia。
- 版本表只登记了 Build [36906](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/cfg/converter/games/de2/version_hashes.toml#L14-L20)，配置却标注支持 [118476 以上](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/cfg/converter/games/game_editions.toml#L280-L283)。遇到未知摘要[只写调试日志](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/service/init/version_detect.py#L42-L60)并继续。能否读取我方锁定的 188329 **未验证**。

我方 [`converted.verified`](../sim/converted.py) 遇到未知指纹会停止，更稳妥。解析器选择以 #76 的结论为准，不建议引入 openage 转换器。它的[单位字段表](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/openage/convert/value_object/read/media/datfile/unit.py#L919-L977)可用来交叉核对字段含义，例如 `turn_speed`、`frame_delay`、`smart_mode`。

### 7. 存档、分支与性能

- 曲线能查询过去的值，也支持预测。但 [`BaseCurve`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/curve/base_curve.h#L46-L50) 禁止复制，[`GameEntity::copy`](https://github.com/SFTtech/openage/blob/600a29efc622c575f92668ac98b6e09b2ef1843c/libopenage/gamestate/game_entity.cpp#L22-L27) 仍共用原来的组件。推断：现状不能安全分叉整局。
- 我方已有 `World.fork`、`Session` 重放校验和 [Studio 精确恢复点](../sim/studio/branch.py)，不需要参考它。
- 仓库没有可直接引用的整局性能数据，本次也没有测。**没有证据支持“换成 C++ 或 openage 会更快”。** [#63](https://github.com/Halo103109/AOE2_sim/pull/63) 估算过，三个短场景中即使原生内核耗时为零，整局也只快 1.03 至 1.14 倍。

## 我方测量

目的是确认第 4 节的失效范围是否真有影响。40×40 地图，中间一道墙，只在下方留口。12 名骑士绕墙去同一点。对照组不盖房，另一组在第 9、13、17 拍前各盖一座房屋，位置在左下角，没有任何规划路径经过。

| 指标 | 不盖房 | 盖三座无关房屋 |
|---|---:|---:|
| 寻路次数 | 12 | 48 |
| 寻路占用 CPU，仅供参考 | 0.19 至 0.23 秒 | 0.69 秒 |
| 轨迹 | 重复运行逐拍相同 | 第 9 拍起不同，最大偏离 4.312 格 |

偏离的原因是从新位置重算时，选中了另一条等长路线。这不是随机错误，同样的输入仍得到同样的结果。但它会干扰分支对照：只想比较“多盖一座房”，军队路线也跟着变了。

限制：这是一个人造小场景，使用纯 Python 和内置参考规则，机器当时有其他任务。次数和轨迹可复现，耗时只供参考，不能推算整局。

另查了哈希随机化：同一场 40 秒三方常规对局，用默认、1、4242 三种哈希种子各跑一次，输出逐字节相同。

## 建议

都属于后续工作，本 PR 没有实现。冻结训练继续用旧引擎，凡会改变结果的都应做成默认关闭的选项。

| 顺序 | 最小任务 | 借鉴 | 验收 |
|---|---|---|---|
| 1 | **只让受影响的路径失效。** 新增障碍没有碰到剩余路径时保留原路径。有格子重新开放时仍全部重算，因为可能出现近路 | `CostField::is_dirty`、`Integrator::get` | 上述场景寻路保持 12 次，轨迹与不盖房逐拍相同。房屋压住路径时当拍重算。拆墙、砍树、开门后能走新路。未侦察到的建筑不影响路径。左右镜像、存读档和分支一致。选项关闭时旧校验和不变 |
| 2 | **给数值加来源说明。** 新增只读函数，列出每一步的来源、属性、改前和改后 | nyan `Transaction`、`View` | 对 `standard.json` 的每个文明和多种研究顺序，逐步累加等于 `Rules.profile` 的结果。规则指纹不变。对手视角看不到。先与 [#67](https://github.com/Halo103109/AOE2_sim/pull/67) 协调 |
| 3 | **试验关键帧回放。** 先写离线脚本，把逐拍画面压成按属性的关键帧，暂不改格式 | `curve::Continuous`、`Segmented`、`Discrete` | 每一拍都能逐字段还原。同一局的体积不大于现有逐拍存法的一半才继续。传送、上下船、死亡处不得插值。达不到就放弃 |
| 4 | **列出单位状态转换表，用测试核对。** 不引入流程图引擎 | `Activity::advance`、`cancel_events` | 小场景覆盖移动、攻击、采集、返程、施工、受阻和撤令。实际出现的转换都在表内。撤令后不残留瞄准、前摇和旧路径 |
| 5 | **转向先取证，再决定是否建模。** 转换档只记录 `turn_speed`，标为“已读取、未模拟” | `Move::move_default` | 实机测原地掉头、直角转弯和追逃，另留场景复验。无法稳定测出差异就不加入内核 |
| 6 | **覆盖清单区分“登记”和“生效”。** 并入 #76 的建议 3 | `DE2TechSubprocessor` 的反例 | 每条效果必须产生实际改动，或带有明确的拒绝原因。放入一个空处理函数时，测试必须失败 |

任务 1 应排在 [#71](https://github.com/Halo103109/AOE2_sim/issues/71) 之后。该分支当前（`60fe111`）仍使用全图 `revision` 作为路径键，两者不重复。`path_goal` 含有 `revision` 且计入校验和，实现时要一并处理存档兼容。

**暂不建议：**

- 整体移植 C++ 引擎、事件循环或 nyan。
- 改用流场。多单位同目标确实可以共用计算，但会改变平手取舍和所有旧轨迹。应先在真实长局中测出寻路占比，再决定。
- 参考它的 AI、视野、战斗或经济，因为没有可参考的实现。

## 本次检查与未验证

| 检查 | 方式 | 结果 |
|---|---|---|
| openage 源码 | 按指定提交取一次 5.8 MB 压缩包，只解出文本，压缩包 SHA-256 为 `b621ea7d1651f8943f4cdd26dd241ef7b7a2fca09130b60227bfd8f69e745555` | 已核对文中路径 |
| 空函数统计 | Python 标准库解析语法树，不执行 openage 代码 | 见第 6 节 |
| 寻路影响 | 附录脚本 | 见测量一节 |
| 哈希随机化 | 三次短对局 | 输出相同 |

未验证：openage 能否编译、单元测试是否通过、上述推断能否在运行中复现、转换器能否读取 188329、决定版的真实转向行为。最初一次较大的寻路测量（96×96，40 名单位）超过 100 秒被终止，没有产生数据，之后改用本文的小场景。

## 附录：寻路测量脚本

在仓库根目录保存为临时文件，用 `python -E -S -B 文件名 .` 运行，通常几秒内完成。

```python
import sys
from math import dist

sys.path.insert(0, sys.argv[1])
from sim.map import Grid
from sim.model import Order, Slot
from sim.world import World

calls, lowest, original = 0, 0., Grid.route


def route(self, *args, **options):
    global calls, lowest
    path = original(self, *args, **options)
    calls += 1
    lowest = max([lowest] + [p[1] for p in path])
    return path


def run(houses):
    global calls
    calls = 0
    rows = [["."] * 40 for _ in range(40)]
    for y in range(30):
        rows[y][20] = "#"
    w = World(Grid("".join(r) for r in rows), [Slot(1, 1), Slot(2, 2)], seed=1, hz=4, limit_s=900)
    for i in range(12):
        w.spawn(1, "knight", (4.5 + i % 4 * 1.5, 4.5 + i // 4 * 1.5))
    ids = list(w.units)
    w.issue({1: [Order(u, "move", point=(34.5, 6.5)) for u in ids]})
    track = []
    for k in range(160):
        if houses and k in (8, 12, 16):
            w.spawn(1, "house", (k - 5., 37.))
        w.step()
        track.append([w.units[u].pos for u in ids])
    return calls, track


Grid.route = route
(n0, a), (n1, b), (_, again) = run(False), run(True), run(False)
gap = [max(map(dist, p, q)) for p, q in zip(a, b)]
print("route calls", n0, n1, "repeatable", a == again, "lowest waypoint y", lowest)
print("first difference at tick", next(i + 1 for i, g in enumerate(gap) if g > 1e-9),
      "largest gap", round(max(gap), 3))
```
