# Standard 对照中的视野计数和墙体施工

两项独立的研究选项都默认关闭。它们不改官方脚本、不授予额外视野，也不产生训练资格。没有同版实机标定，不能用胜率或提前结束对局来判断哪种配置更接近原版。

## 一格墙的付款保护

`systems.construction.require_wall_access` 只作用于陆地上的一格木墙和石墙。在地基扣款前和补工接单前，先判断本席场上的施工单位中是否至少有一名能够接近工地或已经接触工地。发令者受困时，另一名村民仍可能完成施工，不能只看发令者的位置。

- 计算时把拟建地块和本席固定建筑占地视为障碍，使用公开地形。假定门能开，忽略移动物体、资源和全部外国建筑。这样，未发现的障碍不会通过这个拒单原因暴露。结果为真只代表仍有可能施工。
- 先按实际施工规则检查方形占地的边缘距离，已经能动工就无需抵达中心。需要移动时，使用当前寻路器对一格墙的目标中心、到达半径和连通规则。不会移动工人、放宽施工距离或允许穿墙。
- 如果全队都不满足条件，回执为 `wall_unreachable`。没有新扣款、命令序号或任务替换。已付费的地基保留，后续有工人可以接近时仍能接单。启用保护时相关命令交由 Python 裁定。
- 菜单可以调用 `sim.reach.wall_accessible(rows, rules, view.own, point, gates=gate_kinds)` 检查整个工地。给出 `actor=worker.id` 可筛查单次派工。若有本席升级后的规格表，可传 `types=own_types`。调用方仍需验证选址、视野、权限、价格等条件，不能把可达性当成完整合法性判断。

一次封存指令对照中，受困村民和目标之间的可通行区域不相连。旧配置接单、扣石，次拍即记录阻塞。打开保护后，两席在这笔指令前的视野、事件和回执逐项一致，此处首次拒绝且不扣款。两条路径均做了同配置恢复。另一段曾有补工者被挡，但其他村民完成了施工，保护没有误拦。对照不证明在更换配置后仍会生成相同的后续菜单。控制器重复选中、撤销和改派任务属于另一层问题。

## 敌方已探索计数

`script_explored_counts` 只供启用近似的 PER 控制器使用。AIREF 对 [players-building-count](https://airef.github.io/commands/commands-details.html#players-building-count) 和 [players-unit-count](https://airef.github.io/commands/commands-details.html#players-unit-count) 的描述涉及探索记录、未完工建筑和约五分钟的周期清理。旧的可见计数会在侦察单位丢失视野后立刻丢掉已知建筑。

实验从当前席的可见对象和记忆重建列表，按本席句柄去重，优先取当前观察。只改敌方普通单位和建筑的总数、明确类型与兵种线查询，对应事实号 24、25、27、28。单位只计完工者，建筑包含地基。类查询、特殊工种、牧群、己方队列和 `cc-` 路径沿用原行为。记忆中的对象不会变成可指定的攻击目标。

首个清理边界取开局后 300 游戏秒，以后每 300 秒清理一次。本席已核实原位置为空、或记忆本身已经消失时，不另造记录。这个周期、起算点和死亡对象的保留时长仍需实机对照。使用该读数会标注 `count:explored-contacts`。一处实档中，保留侦察兵刚看到的建筑反而使一次军队订单消失。不能把出兵增加当作计数准确的证据。

## 复核与回退

在仓库根目录运行下面的自写小场景，无需私有 AI 包。用 `tools.behavior_profile.build_research` 建立独立配置，每次只改变一个同名选项。存档按引擎和配置绑定。恢复到旧配置时使用对应版本的旧存档或从原始开局重建，不能跨配置替换中途状态。

```sh
python -B -E -X utf8 -m unittest -v sim.tests.test_wall_access sim.tests.test_host_explored_counts tests.test_behavior_profile.BehaviorProfile.test_explored_counts_and_wall_access_are_independent_research_settings
```

对受击信息可另外使用已有的 `systems.incoming = {"threats": "damage"}`。该配置在实际伤害发生时记录本席受害者，可包括致命一击。只有来源当时可见时才提供敌方身份。旧配置从幸存者的血量变化推断伤害，可能遗漏阵亡事件或记下另一名受害者。两种观察不能视为等价。实际购买还取决于脚本的后续目标、生产资格和命令回执。
