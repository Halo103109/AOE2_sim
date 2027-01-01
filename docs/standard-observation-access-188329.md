# Standard 对照中的视野计数和墙体施工

两项独立的研究选项都默认关闭。它们不改官方脚本、不授予额外视野，也不产生训练资格。墙体接触和计数清理周期仍待实机标定。[同版实测](de-observations-188329.md)补充了直接人口、已见单位数和可见搜索的短窗对照。不能用胜率或提前结束对局来判断哪种配置更接近原版。

## 一格墙的接近点

陆地上的一格木墙和石墙在建造、补工时共用以下寻路规则，付款保护关闭时也生效。

1. 施工距离按村民外缘到方形占地最近点计算。距离上限仍为 0.9，只补偿地图最大坐标一个浮点间距（ULP）的舍入误差。尚未接触时先移动，下一次施工检查通过才增加进度。
2. 直线路径仍瞄准距墙边 0.8 的位置。终点若落在阻塞格边界，按来向退入当前侧格内，使用和 A* 一致的 0.000001 格内缩量。旧版的精确终点经向下取整，可能使镜像中的一边落入墙格，另一边落入开放格。
3. 直线不通时优先沿用原来成功的 A* 路线。如果目标中心的停止圆没有可达落点，Python 再按方形墙体的实际施工距离查找格内工位。工人仍受速度、碰撞和不可斜穿封闭格角的约束。普通移动、攻击、采集和其他建筑沿用原目标规则。

在 `4507a20` 的一次封存对照中，自动接近会在付款后堵住，打开保护则会拒单。后来从两个原存档分别做独立干预，发现村民只要在孤立格内移动一小步就能补工或新建。因此，旧版静态判定失败不能证明没有合法工位。公开用例保留原有孤立格，分别验证自动建造、补工和手动移动后补工，再把目标移远一格验证真正不可达的情形。以上结果只检验模拟器内的施工和寻路一致性，仍需同版实机对照。

## 一格墙的付款保护

`systems.construction.require_wall_access` 默认关闭。启用后，Python 按实际接单顺序检查一格墙。预检只用公开地形和本席固定占地，假设门能打开，忽略资源、移动物体和其他席的建筑。只要本席仍有一名场上工人能够接触或接近工地，发令者自身受困就不足以拒单。

- `wall_unreachable` 表示即便按这些乐观条件计算，也没有工人能到拟建或待补工的墙边。
- `wall_blocks_site` 表示新墙会封死本席另一处原本可施工的未完工一格墙。同拍较早接单的地基也参与检查。若旧工地本来就无法接近，或仍有绕路、留在内侧的帮手等可行方案，则不会因此拒单。
- 两种拒单都保留已有地基和原任务，不分配新命令序号，不扣款。通过检查只代表可能施工。地块被工人占用时仍会收到 `occupied`，需要先挪开工人。

菜单可用 `sim.reach.wall_accessible(rows, rules, view.own, point, gates=gate_kinds)` 判断当前工地的可达性。给出 `actor=worker.id` 可筛查单次派工。拟建时用 `wall_access_reason(rows, rules, view.own, point, gates=gate_kinds, placing=True)` 同时检查已有工地，空字符串表示未发现阻碍。可传入本席升级后的 `types=own_types`。下单时仍需核对当时的占地、视野、资格和价格，较早一次菜单查询无法预知随后放置的地基。

## 敌方已探索计数

`script_explored_counts` 只供启用近似的 PER 控制器使用。AIREF 对 [players-building-count](https://airef.github.io/commands/commands-details.html#players-building-count) 和 [players-unit-count](https://airef.github.io/commands/commands-details.html#players-unit-count) 的描述涉及探索记录、未完工建筑和约五分钟的周期清理。旧的可见计数会在侦察单位丢失视野后立刻丢掉已知建筑。

实验从当前席的可见对象和记忆重建列表，按本席句柄去重，优先取当前观察。只改敌方普通单位和建筑的总数、明确类型与兵种线查询，对应事实号 24、25、27、28。单位只计完工者，建筑包含地基。类查询、特殊工种、牧群、己方队列和 `cc-` 路径沿用原行为。记忆中的对象不会变成可指定的攻击目标。

首个清理边界取开局后 300 游戏秒，以后每 300 秒清理一次。本席已核实原位置为空、或记忆本身已经消失时，不另造记录。这个周期、起算点和死亡对象的保留时长仍需实机对照。使用该读数会标注 `count:explored-contacts`。一处实档中，保留侦察兵刚看到的建筑反而使一次军队订单消失。不能把出兵增加当作计数准确的证据。

## 复核与回退

在仓库根目录运行下面的自写小场景，无需私有 AI 包。用 `tools.behavior_profile.build_research` 建立独立配置，每次只改变一个同名选项。引擎和配置都要与存档匹配。关闭保护会恢复无预检的付款规则，接近点修复仍生效。重现旧路径需检出旧提交并使用原配置及旧档。对照新版时从相同开局重新提交命令，单独保存结果，不能跨版本或跨配置替换中途状态。

```sh
python -B -E -X utf8 -m unittest -v sim.tests.test_wall_approach sim.tests.test_wall_access sim.tests.test_navigation sim.tests.test_travel_mirror
python -B -E -X utf8 -m unittest -v sim.tests.test_host_explored_counts tests.test_behavior_profile.BehaviorProfile.test_explored_counts_and_wall_access_are_independent_research_settings
```

对受击信息可另外使用已有的 `systems.incoming = {"threats": "damage"}`。该配置在实际伤害发生时记录本席受害者，可包括致命一击。只有来源当时可见时才提供敌方身份。旧配置从幸存者的血量变化推断伤害，可能遗漏阵亡事件或记下另一名受害者。两种观察不能视为等价。实际购买还取决于脚本的后续目标、生产资格和命令回执。
