# 规则与开局预检

[入口](preflight.py) · [测试](tests/test_preflight.py)

面向用户本地提供的 `sim.rules.v1` 规则文件与 `sim.openings.v1` 开局册，在开局前批量校验跨文件引用、文明禁用与合法替代、资源点及采集者相容性，并按真实 `Rules.load`、`match.openings`、`match.setup`、`observe` 与控制器接口执行有界两席启动和一个决策间隔。仅依赖 Python 3.11+ 标准库，`sim/` 可单独复制运行。

## 命令行用法

```bash
# 对指定本地规则和开局册执行预检，输出 JSON 报告到标准输出
python3 -E -S -B -m sim.preflight --rules sim/standard.json --openings sim/openings.json

# 将报告写入新文件（拒绝覆盖已有文件或符号链接）
python3 -E -S -B -m sim.preflight --rules sim/standard.json --openings sim/combined.json --output preflight_report.json
```

- `--rules` 与 `--openings` 均为必填本地文件路径；缺档、空路径、目录或非法 JSON 直接非零退出（退出码 2），绝不静默回落到内置 `reference.json` 或 `openings.json`。
- 预检全部通过返回退出码 `0`；存在跨文件错误或任意组合失败返回退出码 `1`。
- 输出与报错仅含公开诊断原因、`rules_fingerprint` 与 `openings_fingerprint`，不输出用户本地路径，也不转储整份规则或开局明细。

## 组合覆盖与检查范围

1. **有界组合**：遍历规则中全部已提供文明（无文明时使用默认空文明 `""`），在 `open`、`coast`、`islands` 三种地形上按两席对局启动并推进一个决策间隔（默认 3 秒 / 6 拍），通过两席轮转覆盖开局册 `plans` 中全部已配置计划，避免无谓的全组合笛卡尔积。
2. **跨文件引用**：核验 `match._validate` 全部计划、`base`/`worker`/`house`/`port`/`fisher`/`field`/`depots` 角色属性，以及可选 `crossing`、`fallbacks`、`progression` 和 `systems`（含 `battlefield`/`exchange`/`endgame`/`harvest`/`objectives`）中的显式引用。其中 `systems.harvest` 同步核验 `worker_effects` 工种、其下 `civilizations` 与 `technologies`，以及 `growth.civilizations` 均可在传入 `Rules` 中解析，避免拼错被静默忽略，同时不因单个文明禁用某单位而全档误报。
3. **文明禁用与替代**：在 `match.setup` 完成逐席 `prepare` 适配后，核验各席核心基地、土地采集者、住房（非 `free_housing` 文明）、活跃资源入库点、沿海渔船与海岛渡船是否可用或已合法替代。
4. **资源与采集者相容性**：核验开局活跃资源存在可用地块，采集者具备对应 `gathers` 能力，且与 `systems.harvest` 的 `site_sources`、`landscape_sources` 和 `farm_sources` 规则相容。
5. **动态策略容错**：仅检查首轮观察、控制器返回合法 `Order`、无拒单回执与经济及系统守恒 `audit`；不将动态策略当前无命令（`0` 条指令）或暂不可研究的后续时代科技判为失败。兼容不含扩展字段的旧默认 `openings.json`。

## 局限

- 仅覆盖有界首轮决策间隔与开局相容性，不验证长局中后期经济胜率、多文明混合对战或实机版本数值校准。

## 离线测试

```bash
python3 -E -S -B -m unittest discover -s sim/tests -p 'test_preflight.py' -v
```
