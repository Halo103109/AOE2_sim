# 官方 Standard 的运行边界与复验

[难度、优先级与中立资源的进一步复验](standard-compatibility-188329.md)记录了显式开启新配置后出现的规则 22 阻塞。下面保留原有配置和复验结果。

[不列颠出兵与采木对照](standard-production-188329.md)单列兵营完工后的拒单、敌情变化、长矛兵真实付款和伐木场实验。

**严格模式仍不能开局。** 在 Build 188329 登记的五份转换档和有权使用的本地脚本包上，两席都在第 0 拍、第 12 条规则的 `set-difficulty-parameter` 停止。启用反应实验后能写入这两项参数，下一处阻塞为第 15 条的 `up-set-defense-priority`。两个位置都按展开后从 0 编号。失败时脚本状态回滚，未向世界提交订单。另有一个静态未解析的 XS 调用，中途新接入时确实可以触发。

下面的行为证据只限此配置和窗口。没有原版对局标定、整局通过或训练授权。工具固定输出 `training_eligible=false` 和 `calibrated=false`，不生成训练包或审批凭据。

## 接入改动

- 在 Studio 里，若入口文件的目录和上级均找不到直接的 PER 依赖，可选包内完整匹配这些相对路径的其他根目录。唯一且传递依赖齐备时才预选。不会把两棵目录树拼接在一起。实测包中原来缺少的 22 个直接引用已全部找到。两席的展开结果都与手动指定正确根目录相同。发现文件不代表文件提供了每个被调用的函数。
- UI 的 Standard 对应 PER 的 `difficulty-easy`，数值 3。Moderate 只作负对照，数值 2。`standard` 是游戏模式名，过去错误的 `difficulty-standard` 会被读成 0。正式对局现在拒绝这种歧义配置。参见 [PER 载入符号](https://airef.github.io/tables/load-if.html)。
- XS 的 [难度常量](https://ugc.aoe2.rocks/general/xs/constants/constants/#cdifficultyeasy) 和零参数 [xsGetDifficulty()](https://ugc.aoe2.rocks/general/xs/functions/functions/#xsgetdifficulty) 由同一难度表提供。每次调用使用当前脚本的载入条件，不从其他席位取值。无难度时查询会失败。独立小脚本在双席分别读到 3 和 2，同配置恢复后仍一致。这组接口测试与官方包中的实际 XS 调用分别统计。
- 在已登记的开局中，远程反应所需的姿态和来弹预警模块未启用。离线实验保留原有投射物配置，另外启用 `posture={}` 和 `incoming={"threats":"damage","reactions":true}`。两席实际写入的保持距离和躲弹均为 100。[参数说明](https://airef.github.io/commands/commands-details.html#set-difficulty-parameter)中的方向是 0 充分响应、100 关闭主动拉开及普通弹首次命中前的提前躲避。既往命中和部分攻城类仍有例外。具体响应时序和移动规则[仍属近似](script-host.md#躲弹和保持距离)。短局内没有发生躲弹，不能把参数写入算成躲弹验证。

## 云端实测

Dot 云，Linux、CPython 3.12、Python 后端。种子 771，双法兰克，开阔地，间距 36，人口上限 100，黑暗时代开局，征服胜利，无动态动物，2 拍每秒，每席每 2 拍决策。用完整对象索引和文明表。每席首轮实际比较了 13 次难度值，其中 6 真、7 假，执行 2 次 XS 调用。Standard 各展开 5764 条规则，Moderate 各 5839 条。负对照首轮实际查询 19 次。去掉数值记录后，命令和机器摘要保持一致。

| 近似模式，180 秒 | 登记开局一席 / 二席 | 反应实验一席 / 二席 |
| --- | --- | --- |
| 已向世界提交的命令 | 29 / 24 | 30 / 25 |
| 世界拒单 | 0 / 0 | 0 / 0 |
| 辅助选工及选址的命令 | 16 / 15 | 16 / 15 |
| 完成村民训练 | 5 / 5 | 5 / 5 |
| 建筑完工 | 3 / 2 | 3 / 2 |
| 入库事件 | 24 / 27 | 24 / 27 |
| 实收入库 | 180 食 60 木 / 200 食 70 木 | 同左 |
| 实际付款，退款另计 | 250 食 350 木 / 250 食 50 木 | 同左 |
| 近似调用次数 | 69059 / 69691 | 66873 / 67689 |

两席首个村民均在第 0 拍支付 50 食物，第 50 拍完成。首座住房在第 20 拍支付 25 木材，第 62 拍完成。一席另在第 298 拍为地基付款，第 300 拍取消，退回 100 木材。逐拍核对命令、价格、支出、退款、完成对象及经济守恒。从第 294 拍的完整恢复点续跑 12 拍，逐拍检查世界和两席机器，第 306 拍重新编码完整状态相同。换成 Moderate 会拒绝恢复。

上述两列都使用 `allow_approximate=True, auto_gather="shares"`，对应 Studio 的 `approximate=true, gather=false`。脚本决定采集比例，模拟器近似选择工人和地点。相同开局下的独立对照中，完全关闭派工的两席也能用初始库存完成生产，但 180 秒内均无入库。启用完整派工时，两个配置各自的 360 拍世界摘要序列均与按比例派工一致。该对照没有证明两种派工长期等价。世界零拒单也不代表全部宿主提案都能发出。

## 新控制器和完整恢复

独立封建时代开局，沿用同一时刻、同一席位的真实观察。在第 10 拍（5 秒）首次扫描的控制器能运行。第 12 拍（6 秒）首次扫描的两席都在第 1575 条规则的第 3 次 XS 调用处失败并回滚。持续运行的控制器可以推进，从第 12 拍完整状态恢复到第 18 拍的结果也相同。不要用新控制器接管半局来代替恢复。缺乏相应实现及原版证据时，保留拒绝，不添加空函数。

## 复验方法

在同一候选源码根目录执行。公开测试只使用自写输入。

```bash
python -B -E -X utf8 -m unittest -v sim.tests.test_host_xs_difficulty sim.tests.test_host_reactions sim.tests.test_studio_imports tests.test_standard_probe tests.test_behavior_profile
```

实档命令只适用于有权使用这些输入的隔离环境。四项基础输入均来自独立登记。不要将脚本、路径、存档或私有输出写进仓库。

| 环境变量 | 所需内容 |
| --- | --- |
| `AOE2_TEST_PROFILES` | 含已核验 `live-v1` 五份转换档的 profiles 目录 |
| `AOE2_STANDARD_ZIP` | 同版 28 个依赖文件的私有 ZIP，保留完整相对路径 |
| `EXPECTED_STANDARD_ZIP` | 独立记录的原压缩包 SHA-256 |
| `EXPECTED_STANDARD_TREE` | 每个相对文件名到原始字节 SHA-256 的字典经 `sim.rules.digest` 计算的登记值 |
| `EXPECTED_STANDARD_ID` | 每次执行前独立核准的该项身份摘要，分别绑定程序、转换档、两席、难度对照、开局和选项 |

给下表每条命令追加 `--identify` 只列出待核对身份，不扫描对局。执行时从独立记录提供对应的 `EXPECTED_STANDARD_ID`，禁止把刚输出的值自动当成审批。程序不改写审批库。切换版本、配置或难度需要重新核对。每项串行运行，使用 CPU，不需要 GPU。

| 命令 | 本次预期退出码与证据 |
| --- | --- |
| `python -B -E -X utf8 -m tools.standard_probe --strict` | 1，首扫规则 12 拒绝并回滚 |
| `python -B -E -X utf8 -m tools.standard_probe --strict --reactions` | 1，首扫规则 15 拒绝并回滚 |
| `python -B -E -X utf8 -m tools.standard_probe --diagnostic` | 0，180 秒登记开局的近似诊断 |
| `python -B -E -X utf8 -m tools.standard_probe --diagnostic --reactions` | 0，180 秒反应配置的近似诊断 |
| `python -B -E -X utf8 -m tools.standard_probe --diagnostic --late-entry` | 1，新控制器实际遇到未解析 XS，完整恢复检查通过 |

退出码 1 保留真实兼容性失败。退出码 2 表示输入、身份或检查本身不满足要求。意外退出、漏账、提前结束或摘要不符时先停止迁移。反应实验只能使用自己的恢复点。引擎与 Studio 版本均已变化，旧存档继续使用产生它的精确版本，不能重新标记。原有对局、训练数据和模型保留原身份。
