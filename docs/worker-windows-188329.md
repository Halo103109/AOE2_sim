# Windows 长局诊断为什么会在开局报错

[进度总览](worker-evidence-188329.md) · [长局诊断工具](host-long-window-diagnostics.md) · [村民交货实测](worker-cargo-188329.md)

**P0，已复现缺陷。** 在本机 Windows、Python 3.12 上，旧命令行工具只收到规则和开局时，双 Immortal v0.10f、双法兰克的两次换边都在第 0 拍、第 3628 条规则报脚本错误。工具缺了对象编号索引和文明绑定表。修正后，允许近似处理的对局能够推进。严格执行仍在第 3729 条失败。

## 1　脚本目录缺表

在 [#159](https://github.com/Halo103109/AOE2_sim/pull/159) 的 `f4476fb` 中，`tools/host_long_window_diagnostics.py` 新增 `--profiles`，Python 的 `diagnose` 也接受 `profiles`。传入包含 `live-v1` 的父目录。不能同时传入 `--rules` 或 `--openings`。选用该入口并使用外部脚本时，`sim/converted.py` 还需验证两张配套表。表不齐时停止。父进程读入已核对的材料，每局绑定该文明的编号。实际目录摘要纳入配置摘要。

下面给出复查参数。使用含上述候选的独立工作树。PowerShell 变量 `$profileRoot` 指向转换档父目录，`$entry` 是本机脚本的入口文件，或压缩包及其入口。两处均由材料持有人在本机设置。

```powershell
python -m tools.host_long_window_diagnostics --profiles "$profileRoot" --a "script:$entry" --b "script:$entry" --civ-a franks --civ-b franks --seeds 771 --window-s 30 --match-limit-s 5400 --allow-approximate --script-shares
```

|核对方式|实际结果|
|---|---|
|允许近似处理，只传规则和开局|两次换边均在第 3628 条失败，未完成第一拍|
|改用完整目录，保留近似处理和脚本采集比例|两次都跑完指定的 30 秒。重跑的配置摘要、游戏摘要与逐局字段一致，耗时除外|
|完整目录，去掉近似处理和脚本采集比例两项|两次都在第 3729 条失败|
|Python 入口，完整目录和本机登记的两席脚本，允许辅助派工|两次都推进到第 2400 拍，两席均到封建，未发生脚本错误或进程超时|

最后一行使用 Build 188329、种子 771、人口上限 200、每秒两拍，观察 1200 秒，比赛上限 5400 秒。每局每席扫描 1200 次。每局记录经济进展 1056 次、生产进展 140 次、交战进展 119 次。观察结束时仍未决。这些是工具的进展计数，不能当成交付笔数、击杀数或完整对局胜负。相同脚本互换席位也不能算成不同对手。

## 2　子进程确实退出了吗

**P1，已复现缺陷。** 旧测试在进程清理后使用 `os.kill(pid, 0)`。Windows 上该调用可能终止进程，不能用于安全查询是否仍存活。参见 [Python 对 Windows 信号的说明](https://docs.python.org/3/library/os.html#os.kill) 和 [Process.sentinel](https://docs.python.org/3/library/multiprocessing.html#multiprocessing.Process.sentinel)。

[#158](https://github.com/Halo103109/AOE2_sim/pull/158) 的 `a22de60` 只改 `tests/test_host_long_window_diagnostics.py`。在现有清理过程关闭句柄之前，通过 `multiprocessing.connection.wait` 以零超时检查退出信号。增加仍在运行的对照进程。POSIX 的检查、清理时限和生产代码保留原样。

原来失败的两项及新增反例均通过。另在两组真实脚本换边中检查了 4 个进程，关闭前都已退出，退出码都是 0。其中两局仍有脚本错误。进程正常退出并不能证明模拟正常推进。

## 3　回归和剩余问题

**已实测通过限定范围。** 目录入口的 30 项定向测试通过。与 [#155](https://github.com/Halo103109/AOE2_sim/pull/155) 和 #158 合测，247 项中 243 项通过，4 项按原条件跳过，涉及 POSIX 链接、文件权限和进程机制。上述数字有重叠。

**无法验证。** 以上未证明严格模式兼容，也未证明与同版本决定版客户端行为一致。第 3729 条和后续读数单独跟踪，见[总览](worker-evidence-188329.md)。所有运行仅供诊断，私有输入、恢复点、日志和输出均未纳入仓库。
