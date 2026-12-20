# 离线会话比对与最小反例提取

[入口](reproduce.py) · [会话接口](session/README.md) · [测试](tests/test_reproduce.py)

面向主机离线调试：比对两份经 `sim.session.Session` 完整核验的会话存档，定位首个分叉发生在哪一轮、哪一拍、哪个席位，并按需导出分叉前共同前缀或到达指定回合的最短有效存档。仅使用 Python 3.11+ 标准库和 `sim/` 公开接口，不读取真实游戏文件或私有目录。

> [!IMPORTANT]
> 本模块仅供可信主机离线排错使用。会话存档、摘要及比对报告属于主机调试数据，不要把主机存档或裁判内部真相交给普通玩家或策略。报告本身不输出本地文件路径、完整 `World` 状态或隐藏单位明细。

## 命令行用法

从项目根目录运行。所有写盘参数均需显式指定且只创建新文件，已存在时报错退出且不覆盖旧文件。

```bash
# 比对两份存档；完全一致返回退出码 0，存在差异返回 1，输入或校验错误返回 2
python3 -m sim.reproduce compare run-a.json run-b.json

# 核对可信摘要，并显式保存分叉前共同前缀、双侧最短反例和比对报告
python3 -m sim.reproduce compare run-a.json run-b.json \
  --expected-left <sha256-a> --expected-right <sha256-b> \
  --fork-out fork.json --left-out min-a.json --right-out min-b.json \
  --output diff.json

# 从正常存档提取到第 4 回合为止的最短有效前缀（不指定 --output 则只输出摘要不写盘）
python3 -m sim.reproduce prefix match-full.json --at 4 --output match-at-4.json
```

## Python 接口

```python
from pathlib import Path
from sim.reproduce import compare, prefix, trim
from sim.session import Limits

# 1) 比对两份已核验存档（支持 Session、Path、UTF-8 JSON bytes/str）
diff = compare(Path("run-a.json"), Path("run-b.json"),
               fork_out="fork.json", left_out="min-a.json", right_out="min-b.json")
print(diff["same"], diff["first"], diff["reconverged"])

# 2) 提取到指定回合的完整可复放 Session（保留初始规则与对应外控声明）
short = trim(Path("match-full.json"), at=4, limits=Limits())
print(short.turn, short.external, short.checksum)

# 3) 提取并输出前缀摘要（可选写盘）
summary = prefix(Path("match-full.json"), at=4, output="match-at-4.json")
print(summary["sha256"], summary["rules_fingerprint"])
```

- 传文件路径请使用 `Path`；普通 `str` 与 `bytes` 仅按 UTF-8 JSON 字节流解析，绝不会把存档内或未受信任的字符串当作文件路径打开。
- 比对两个自定义后端工厂时，可向 `compare` 分别传入 `factories` 和 `right_factories`（均须由主机显式提供，不从存档加载或执行代码）。

## 核验与比对规则

1. **先完整核验再接受**：所有输入均先通过 `Session.loads` 的字节、地图、实体、命令、轮次、拍数预算检查与逐帧重算，含尾部校验和整档摘要回环。损坏尾部、篡改检查点、嵌入路径、非法 JSON 或超预算输入一律抛出 `ReplayError`，绝不截断后当作有效前缀。
2. **开局差异分类（`scope: "start"`）**：区分 `mode`（模式）、`rules`（规则及指纹）、`seed`（随机种子）、`limit`（时限 `limit_s`）、`hz`（物理拍频）、`interval`（默认决策间隔）、`reverse`（镜像朝向）、`book`（普通局开局册）与 `scenario`（其余地图、队伍、策略、单位或编成配置），并在 `categories` 和 `fields` 中列出全部差异项。
3. **逐帧线性定位（`scope: "initial" | "turn" | "length" | "final"`）**：从第 0 拍初始态开始逐回合线性比对，按因果顺序定位 `ticks`（本轮步长）、`orders`（席位控制命令）、`external`（外控席位声明）、`receipts`（席位回执）、`tick`（结束拍数）、`observation`（席位观察摘要）、`events`（事件摘要）和 `state`（状态摘要）。
4. **中途分叉后重新会合**：因为逐帧线性扫描而非按终态二分，即使两份运行在中途不同后于后续某拍达到完全相同的状态与观察，仍会准确报告最早的分叉轮次、拍数与席位，并额外通过 `reconverged` / `reconverged_at` 标出会合点。
5. **最短前缀与外控声明**：提取到第 `N` 回合时，复用 `Session.loads(..., at=N)` 保留完整初始规则、开局表与配置，将第 `N+1` 回合的 `external`（或满长度时的最终 `external`）设为前缀的外控席位，并生成前缀自身独立的 SHA-256 摘要。当双侧在 `start` 或 `initial` 阶段即已不同时没有共同前缀，`common_turns` 为 `None`，此时请求 `--fork-out` 会直接拒绝且不写盘。

## 离线测试

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_reproduce*.py' -v
```
