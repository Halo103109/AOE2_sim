# 同版本客户端如何复查焦点起点

[军队根因和实测](worker-army-188329.md) · [研究选项 #166](https://github.com/Halo103109/AOE2_sim/pull/166)

**[Build 188329 首轮实测](de-observations-188329.md)已完成。** 两种写法显式写 0 时，两轮都读到 `R1 V1 G1`。保留以下独立短脚本供复查。它不含 Immortal 代码，不读取存档，不训练，只在离线测试局里写入一次焦点并报告两次结果。不要在联机或正式采集里运行。先确认客户端显示的 Build，记录地图、文明、席位、难度和原始文件名。不同 Build 的资料单列。

## 家机执行清单

开局前先备份游戏会自动覆盖的临时录像 `rec.aoe2record`、默认编辑器场景和 XS 数据。每次开新局前核对上一局归档。不要用仍在游玩的存档做实验。

1. 使用已有合法安装的本地 AI 测试环境。取下方唯一的 PER 代码块，原样保存成纯 ASCII 的 `FP188329.per`，按本机惯例与同名空白 `FP188329.ai` 配对。若已存在该名称，另取新名称保留原文件。原有配置和其他 AI 文件保持不变。可参考[社区的本地 AI 文件说明](https://forums.ageofempires.com/t/help-with-ai-personality-none/208469)。
2. 新建离线双人局，人类席位 1，探针席位 2。每轮只加载一个探针。先把 `fp-value` 的定义改成 1 做阳性对照，再分别用 2、0、4 重新开局。不要从上一轮读档。每轮保留从开局到两条结果都出现的连续画面和原始文本。没有看到两条就记录缺少哪条，不能补为假。
3. A 是写入当次扫描的结果，B 是下一次扫描的结果。两次采样都完成后才输出，聊天时间不等于检测时刻。R 表示读回值等于本次请求值，V 表示焦点引用通过有效性检查，G 表示通过在场检查。三项各自以 1 表示真，0 表示假。例如 `FP A R1 V0 G0` 表示当次读回相同，有效与在场均为假。若 R 为 0，另行保留实际读回值，不推断有效性差异的原因。
4. 核心对照完成后，只将 `(up-modify-sn sn-focus-player-number g:= 93)` 换成 `(set-strategic-number sn-focus-player-number fp-value)`，用相同席位和四种输入各开一局。若只在一种写法下有差异，先查写入操作。若 A、B 不同，先查扫描时序。
5. 客户端拒绝符号或取值时，保留原始报错、行号与版本。无需修改安装目录原有内容来绕过限制。只有对照输出可靠、两种写法读回明确，才能比较焦点为 0 的返回值。若确需补测直接引用 0、目标引用或 −1，请另存独立输入，不将它们混入首轮。

建议每条观测记录包含客户端 Build、探针版本、双方席位、请求值、写入方式、A 原文、B 原文、异常与截图时间。原始截图与记录只放私有材料目录。公开报告仅记录聚合判断。

## 证据边界

社区的[战略数值表](https://airef.github.io/strategic-numbers/sn-index.html)列出 251 的范围和初值，[指令索引](https://airef.github.io/commands/commands-index.html)说明脚本操作。这些资料不能决定 Build 188329 对零焦点的实际返回值。

以下保留旧选项 `script_focus_zero_valid` 的历史结果。此前在本项目本机环境用固定双人视图，以每秒一次的扫描检查了两种写入、四个输入和两种研究开关，共 16 对 Python 与原生 AI 运行。控制器状态摘要分别相同。用数字 0 时，关闭研究选项的 A、B 均为 `R1 V0 G0`，开启时均为 `R1 V1 G0`。数字 1 和 2 在两种设置下均为 `R1 V1 G1`，4 均为 `R1 V0 G0`。本机只核对脚本分支和输出命令，模拟器不会把它们发送给其他人。没有在此机验证原版 UI、客户端语法或规则。

## 可复制的独立探针

```per
; FP188329 offline two-player diagnostic
(defconst fp-value 0)
(defrule (true) => (set-goal 90 1) (enable-timer 1 4) (disable-self))

; Sample the following scan before any other write to the focus.
(defrule (goal 90 2) (up-compare-sn sn-focus-player-number c:== fp-value) => (up-modify-goal 92 c:+ 4))
(defrule (goal 90 2) (player-valid focus-player) => (up-modify-goal 92 c:+ 2))
(defrule (goal 90 2) (player-in-game focus-player) => (up-modify-goal 92 c:+ 1))
(defrule (goal 90 2) => (set-goal 90 3) (enable-timer 1 2))

; Write once, then sample on that same scan.
(defrule (goal 90 1) (timer-triggered 1)
 => (disable-timer 1) (set-goal 91 0) (set-goal 92 0)
    (set-goal 93 fp-value) (up-modify-sn sn-focus-player-number g:= 93) (set-goal 90 4))
(defrule (goal 90 4) (up-compare-sn sn-focus-player-number c:== fp-value) => (up-modify-goal 91 c:+ 4))
(defrule (goal 90 4) (player-valid focus-player) => (up-modify-goal 91 c:+ 2))
(defrule (goal 90 4) (player-in-game focus-player) => (up-modify-goal 91 c:+ 1))
(defrule (goal 90 4) => (set-goal 90 2))

; Emit saved measurements only after both scans have completed.
(defrule (goal 90 3) (timer-triggered 1) (goal 91 0)
 => (chat-to-all "FP A R0 V0 G0") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 1)
 => (chat-to-all "FP A R0 V0 G1") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 2)
 => (chat-to-all "FP A R0 V1 G0") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 3)
 => (chat-to-all "FP A R0 V1 G1") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 4)
 => (chat-to-all "FP A R1 V0 G0") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 5)
 => (chat-to-all "FP A R1 V0 G1") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 6)
 => (chat-to-all "FP A R1 V1 G0") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 3) (timer-triggered 1) (goal 91 7)
 => (chat-to-all "FP A R1 V1 G1") (set-goal 90 5) (disable-timer 1) (enable-timer 1 2))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 0)
 => (chat-to-all "FP B R0 V0 G0") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 1)
 => (chat-to-all "FP B R0 V0 G1") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 2)
 => (chat-to-all "FP B R0 V1 G0") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 3)
 => (chat-to-all "FP B R0 V1 G1") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 4)
 => (chat-to-all "FP B R1 V0 G0") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 5)
 => (chat-to-all "FP B R1 V0 G1") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 6)
 => (chat-to-all "FP B R1 V1 G0") (set-goal 90 6) (disable-timer 1))
(defrule (goal 90 5) (timer-triggered 1) (goal 92 7)
 => (chat-to-all "FP B R1 V1 G1") (set-goal 90 6) (disable-timer 1))
```
