"""Bounded RMS reader. Only in-memory, explicitly supplied dependencies exist here."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import PurePosixPath
import re

from ..per.host_map import SIZES, TYPES
from .rms_draws import MapRandom

MAX_BYTES = 2 * 1024**2
MAX_TOKENS = 120_000
MAX_BLOCKS = 3000
MAX_DEPTH = 32
SIZES_DE = {n: k.replace("-", "_") for k, n in SIZES.items() if n <= 480}
# Small, documented names only. Numeric IDs and explicit #const aliases work too.
NAMES = {
    "grass": 0, "water": 1, "beach": 2, "shallow": 4, "shallows": 4, "forest": 10,
    "dirt": 6, "dirt2": 11, "dirt3": 3, "grass2": 12, "grass3": 9,
    "desert": 14, "road": 24, "deep_water": 22, "medium_water": 23, "snow": 32,
    "dirt_snow": 33, "grass_snow": 34,
    "ice": 35, "pine_forest": 19, "palm_desert": 13, "jungle": 17,
    "town_center": 109, "villager": 83, "scout": 448, "scout_cavalry": 448,
    "mill": 68, "stone_wall": 117, "house": 70, "barracks": 12, "archer": 4, "militia": 74, "dock": 45,
    "gold": 66, "stone": 102, "forage": 59, "forage_bush": 59, "berry_bush": 59, "relic": 285,
    "outpost": 598, "snow_forest": 21, "leaves": 5, "dlc_rock": 40, "dlc_beach2": 51,
    "sheep": 594, "deer": 65, "boar": 48, "wild_boar": 48, "wolf": 126,
    "oak_tree": 349, "tree": 349, "turkey": 833, "cow": 705,
    "fish": 53, "shore_fish": 69, "deep_fish": 457, "transport_ship": 545,
    "oaktree": 349, "hawk": 96, "pinetree": 350, "snow_pine_tree": 413,
    "dlc_baobabtree": 1052, "dlc_snowleopard": 1241, "bear": 486, "dlc_goose": 1243,
    "tuna": 457, "marlin": 450,
}
# Each attribute has a fixed arity. Unknown instructions never become input to a shell.
SECTIONS = {"player_setup", "land_generation", "elevation_generation", "cliff_generation", "terrain_generation",
            "connection_generation", "objects_generation"}
CLIFFS = {"min_number_of_cliffs", "max_number_of_cliffs", "min_length_of_cliff",
          "max_length_of_cliff", "cliff_curliness", "min_distance_cliffs", "min_terrain_distance"}
BLOCKS = {
    "create_player_lands": ("land_generation", 0), "create_land": ("land_generation", 0),
    "create_elevation": ("elevation_generation", 1), "create_terrain": ("terrain_generation", 1),
    "create_connect_all_lands": ("connection_generation", 0),
    "create_connect_all_players_land": ("connection_generation", 0),
    "create_connect_teams_lands": ("connection_generation", 0),
    "create_connect_land_zones": ("connection_generation", 2),
    "create_connect_same_land_zones": ("connection_generation", 0),
    "create_connect_to_nonplayer_land": ("connection_generation", 0),
    "create_object": ("objects_generation", 1),
}
LAND = {"terrain_type", "land_percent", "number_of_tiles", "base_size", "land_position",
        "clumping_factor", "left_border", "right_border", "top_border", "bottom_border",
        "assign_to_player", "land_id", "other_zone_avoidance_distance", "zone",
        "border_fuzziness", "land_conformity", "base_elevation", "set_circular_base", "set_zone_by_team",
        "generate_mode", "min_placement_distance"}
TERRAIN = {"base_terrain", "land_percent", "number_of_tiles", "number_of_clumps", "clumping_factor",
           "set_scale_by_size", "set_scale_by_groups", "set_avoid_player_start_areas",
           "spacing_to_other_terrain", "spacing_to_other_terrain_types", "terrain_mask", "height_limits"}
ATTRS = {
    "land_generation": LAND,
    "terrain_generation": TERRAIN | {"beach_terrain", "set_flat_terrain_only"},
    "elevation_generation": (TERRAIN - {"spacing_to_other_terrain", "height_limits",
                                        "spacing_to_other_terrain_types", "terrain_mask"}) | {"spacing", "enable_balanced_elevation"},
    "connection_generation": {"replace_terrain", "terrain_cost", "terrain_size", "default_terrain_cost",
                              "default_terrain_size", "default_terrain_replacement"},
    "objects_generation": {
        "number_of_objects", "number_of_groups", "group_placement_radius", "set_loose_grouping",
        "set_tight_grouping", "set_place_for_every_player", "min_distance_to_players",
        "max_distance_to_players", "min_distance_group_placement", "min_distance_to_map_edge",
        "terrain_to_place_on", "set_gaia_object_only", "place_on_specific_land_id", "find_closest",
        "temp_min_distance_group_placement", "avoid_forest_zone",
        "set_scaling_to_map_size", "set_scaling_to_player_number",
        "override_actor_radius_if_required", "actor_area", "actor_area_radius", "actor_area_to_place_in", "avoid_actor_area", "avoid_all_actor_areas",
    },
}
FLAGS = {k for group in ATTRS.values() for k in group if k.startswith("set_")}
ARITY = {**dict.fromkeys(FLAGS, 0), "find_closest": 0, "avoid_all_actor_areas": 0,
         "override_actor_radius_if_required": 0, "enable_balanced_elevation": 0,
         "land_position": 2, "height_limits": 2, "replace_terrain": 2,
         "terrain_cost": 2, "terrain_size": 3, "default_terrain_size": 2}
RND = re.compile(r"rnd\(\s*([+-]?\d+)\s*,\s*([+-]?\d+)\s*\)", re.I)
DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)")


def _bounded(number):
    # Reject non-finite values and large intermediates before taking another step.
    if not -(2**31) <= number <= 2**31 - 1:
        raise ValueError("数值或中间结果超过有符号 32 位范围")
    return number


def _operand(word, constants):
    if word in constants:
        if constants[word] is None:
            raise ValueError(f"常量 {word} 没有有效的值")
        return constants[word]
    if not DECIMAL.fullmatch(word):
        raise ValueError(f"未知数值或常量 {word}")
    return _bounded(float(word) if "." in word else int(word))


def _expression(value, constants):
    """A single bounded token. Equal precedence, no nesting or function calls."""
    parts = value[1:-1].split()
    if len(parts) < 3 or not len(parts) % 2:
        raise ValueError("表达式需要以空白分隔的数值和运算符")
    acc = _operand(parts[0], constants)
    for i in range(1, len(parts), 2):
        op = parts[i]
        n = _operand(parts[i+1], constants)
        if op == "+":
            acc += n
        elif op == "-":
            acc -= n
        elif op == "*":
            acc *= n
        elif op == "/":
            if not n:
                raise ValueError("除数为零")
            acc /= n
        elif op == "%":
            # Both operands truncate toward zero. As of DE 153015 a zero
            # integer divisor returns the truncated left side unchanged.
            acc, divisor = int(acc), abs(int(n))
            if divisor:
                acc = acc % divisor if acc >= 0 else -(-acc % divisor)
        else:
            raise ValueError(f"不支持的运算符 {op}")
        _bounded(acc)
    return acc


# An unquoted include path may contain single slashes. A comment delimiter
# still ends the current word even without separating whitespace.
WORD = r'(?:[^\s{}()"/<>*]|/(?![/*])|\*(?!/))+'
TOKEN = re.compile(r'/\*|\*/|//|[{}]|"[^"\r\n]*"|<[^<>\r\n]+>|(?:rnd)?\([^()\r\n]*\)|'+WORD+r'|\S', re.I)


@dataclass(frozen=True)
class Token:
    file: str
    line: int
    value: str
    symbol: str | None = None
    invalid: bool = False
    bound: int | float | None = None

    @property
    def where(self):
        return f"{self.file} · L{self.line}"


@dataclass
class Block:
    name: str
    number: int | None
    where: str
    attributes: dict = field(default_factory=dict)
    repeat: list = field(default_factory=list)
    symbol: str | None = None
    zones: tuple[int, int] | None = None


@dataclass
class Program:
    blocks: list = field(default_factory=list)
    base: int = 0
    placement: str = "random_placement"
    behavior_version: int | None = None
    circle: tuple[int, int] | None = None
    map_id: int | None = None
    balanced: bool = False
    accumulate: bool = False
    color_correction: str | None = None
    waves: int | None = None
    actor_areas: list = field(default_factory=list)
    area_rules: int = 0
    cliffs: dict = field(default_factory=dict)
    cliff_origin: str = ""
    dependencies: dict = field(default_factory=dict)
    branches: list = field(default_factory=list)
    sections: list = field(default_factory=list)
    statements: int = 0
    inactive: int = 0
    parse_draws: int = 0
    expressions: int = 0
    decimals: int = 0


def logical(name):
    if (not isinstance(name, str) or not name or len(name) > 210 or name.startswith(("/", "\\"))
            or any(c in name for c in ':"<>|*?') or any(ord(c) < 32 for c in name)):
        raise ValueError("无效的 RMS 逻辑文件名")
    parts = name.replace("\\", "/").split("/")
    if any(not k or k in (".", "..") or k != k.strip() for k in parts):
        raise ValueError("RMS 依赖不得跨目录、使用绝对路径或空路径")
    return "/".join(parts).casefold()


def tokenize(name, data):
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError(f"{name} 需要 UTF-8 编码，不自动猜测文本编码") from None
    if "\x00" in text:
        raise ValueError("RMS 含二进制内容")
    comment = 0
    for number, line in enumerate(text.splitlines(), 1):
        if len(line) > 16_384:
            raise ValueError(f"{name} 第 {number} 行过长")
        for m in TOKEN.finditer(line):
            value = m[0]
            if value == "/*":
                comment += 1
            elif value == "*/":
                if not comment:
                    raise ValueError(f"{name} 第 {number} 行的注释未配对")
                comment -= 1
            elif not comment:
                if value == "//":
                    break
                if len(value) > 256:
                    raise ValueError(f"{name} 第 {number} 行的标记过长")
                yield Token(name, number, value.lower())
    if comment:
        raise ValueError(f"{name} 缺少注释结束符")


class Reader:
    def __init__(self, name, data, dependencies, seed, players, size, issues):
        if len(dependencies) > 64 or len(data) + sum(map(len, dependencies.values())) > MAX_BYTES:
            raise ValueError("RMS 主文件及依赖合计最多 2 MiB、64 个依赖")
        self.name = logical(name)
        self.sources = {self.name: data}
        for label, content in dependencies.items():
            label = logical(label)
            if label in self.sources:
                raise ValueError("重复的 RMS 依赖名称")
            self.sources[label] = content
        self.issues = issues
        self.program = Program()
        self.rng = MapRandom(seed)
        self.constants = dict(NAMES)
        self.symbols = {f"{players}_player_game", SIZES_DE.get(size), "de_available"}
        self.active, self.stack = True, []
        self.remaining = MAX_TOKENS
        # Comments and whitespace can be large while costing no tokens. Bound
        # re-expansion even if a dependency contains no statements at all.
        self.bytes_left = 4*MAX_BYTES
        self.expansions_left = 512
        self.files = []
        self.stream = deque()

    def block(self, token, message, code=None):
        self.issues.add("block", code or "rms_" + token.value[:50], message, token.where)

    def tokens(self, name):
        self.bytes_left -= len(self.sources[name])
        self.expansions_left -= 1
        if self.bytes_left < 0 or self.expansions_left < 0:
            raise ValueError("RMS 依赖展开次数或总字节数超过上限")
        result = deque()
        for token in tokenize(name, self.sources[name]):
            self.remaining -= 1
            if self.remaining < 0:
                raise ValueError("RMS 展开长度超过上限")
            result.append(token)
        return result

    def take(self, token):
        if not self.stream:
            raise ValueError(f"{token.where} · {token.value} 缺少参数")
        return self.stream.popleft()

    def number(self, token, *, constant=False, lookup=False, default=0, object_count=False, fractional=False):
        if token.invalid:
            return default
        value = token.value
        try:
            if match := RND.fullmatch(value):
                a, b = map(int, match.groups())
                if a > b:
                    raise ValueError("随机范围上下界倒置")
                return _bounded(a)+self.rng.bounded(_bounded(b)-a+1)
            if token.bound is not None:
                number = token.bound
            elif value.startswith("(") and value.endswith(")"):
                number = _expression(value, self.constants)
                self.program.expressions += 1
            else:
                # Unresolved names encountered before a later #const must
                # not be bound retroactively when parsing the expanded stream.
                number = _operand(value, self.constants if constant or lookup else {})
                if "." in value:
                    self.program.decimals += 1
            if constant or fractional:
                return number
            # #const retains fractions until a map command consumes the value.
            rounded = round(number)
            if abs(rounded-number) == 0.5:
                if object_count and number > 0:
                    self.issues.add("review", "rms_count_half",
                                    "对象或组数恰好为正半整数，按编辑器样本向上取整", token.where)
                    return int(number) + 1
                self.block(token, "数值恰好在两个整数之间，原版取整方向未核实", "rms_rounding")
                return default
            return rounded
        except ValueError as exc:
            self.block(token, f"无法解析数值 {value} · {exc}", "rms_value")
            return default  # Blocked programs cannot generate maps.

    def _test_symbol(self, token, active):
        arg = self.take(token)
        if active and not re.fullmatch(r"[\w-]+", arg.value):
            self.block(arg, "条件需要名称，不能用表达式作比较", "rms_condition")
            return False
        return arg.value in self.symbols

    def _random_operand(self, token):
        # Identical calls on one line still consume one draw each.
        value = self.number(token, constant=True, default=None)
        return Token(token.file, token.line, token.value if value is None else str(value),
                     invalid=value is None, bound=value)

    def _random_block(self):
        # rnd operands in a start_random block are sampled before the arm
        # is selected, even in the arms not taken. Only numeric literals
        # are read here. Do not expand includes, directives or conditions.
        depth = 1
        pending = []
        while self.stream:
            item = self.stream.popleft()
            if item.value == "start_random":
                depth += 1
            elif item.value == "end_random":
                depth -= 1
            elif not item.invalid and RND.fullmatch(item.value):
                item = self._random_operand(item)
            pending.append(item)
            if not depth:
                break
        self.stream.extendleft(reversed(pending))
        return self.rng.bounded(100)

    def condition(self, token):
        op, args = token.value, self.program
        if op in ("if", "start_random"):
            if len(self.stack) >= MAX_DEPTH:
                raise ValueError(f"{token.where} · 条件嵌套超过上限")
            state = dict(kind=op, parent=self.active, matched=False, final=False, total=0)
            self.stack.append(state)
            if op == "if":
                test = self._test_symbol(token, self.active)
                self.active = self.active and test
                state["matched"] = test
            else:
                state["roll"] = self._random_block() if self.active else None
                self.active = False
            return
        conditional = op in ("elseif", "else", "endif")
        if not self.stack or self.stack[-1]["kind"] != ("if" if conditional else "start_random"):
            raise ValueError(f"{token.where} · {op} 没有对应的开始标记")
        state = self.stack[-1]
        if op in ("endif", "end_random"):
            self.active = self.stack.pop()["parent"]
            return
        if op == "percent_chance":
            weight = self.take(token)
            if not state["parent"]:
                return
            chance = self.number(weight, lookup=True)
            total = state["total"]
            if not 0 <= chance <= 100:
                self.block(token, "随机分支的单项概率应在 0 至 100 之间")
            if total <= 100 < total+chance:
                self.issues.add("review", "rms_percent_chance", "累计权重超过 100，先命中的分支优先", token.where)
            state["total"] += chance
            self.active = not state["matched"] and state["roll"] <= state["total"]
            state["matched"] |= self.active
            if self.active:
                args.branches.append(dict(at=token.where, roll=state["roll"], chance=chance))
            return
        if state["final"]:
            raise ValueError(f"{token.where} · else 之后仍有分支")
        test = op == "else" or self._test_symbol(token, state["parent"] and not state["matched"])
        self.active = state["parent"] and not state["matched"] and test
        state["matched"] |= test
        state["final"] = op == "else"

    def include(self, token):
        name = self.take(token)
        resource_id = None
        if token.value == "#include_drs" and self.stream and re.fullmatch(r"\d+", self.stream[0].value):
            resource_id = int(self.take(token).value)
        if not self.active:
            return []
        raw = name.value.strip('"')
        child = logical(raw)
        parent = PurePosixPath(name.file).parent
        path = logical(str(parent / child))
        if path in self.files or len(self.files) >= 12:
            raise ValueError(f"{token.where} · 循环或过深的依赖 {path}")
        if path not in self.sources:
            self.block(token, f"未提供依赖 {path}"+(f" · DRS {resource_id}" if resource_id is not None else ""),
                       "missing_include")
            return []
        self.program.dependencies[path] = sha256(self.sources[path]).hexdigest()
        if resource_id is not None:
            self.issues.add("review", "drs", f"DRS {resource_id} 来自显式提供的 {path}，未打开游戏包", token.where)
        return self.expand(path)

    def expand(self, name):
        parent, nesting = self.stream, len(self.stack)
        self.files.append(name)
        self.stream = self.tokens(name)
        out = []
        while self.stream:
            token = self.stream.popleft()
            op = token.value
            if op in ("if", "elseif", "else", "endif", "start_random", "percent_chance", "end_random"):
                if op not in ("if", "start_random") and len(self.stack) <= nesting:
                    raise ValueError(f"{token.where} · 不允许跨文件结束条件")
                self.condition(token)
            elif op in ("#include", "#include_drs"):
                out.extend(self.include(token))
            elif op in ("#const", "#define", "#undefine"):
                key = self.take(token).value
                value = self.take(token) if op == "#const" else None
                if self.active:
                    if not re.fullmatch(r"[\w-]+", key):
                        self.block(token, f"无效的标识符 {key}")
                    elif value is not None:
                        if DECIMAL.fullmatch(key):
                            self.block(token, f"数值不能作为常量名称 {key}")
                            continue
                        self.constants[key] = self.number(value, constant=True, default=None)
                        self.symbols.add(key)
                    elif op == "#define":
                        self.symbols.add(key)
                    else:
                        self.symbols.discard(key)
            elif self.active:
                # Bind operands at their original position, even when an
                # include or a later declaration redefines the same name.
                if RND.fullmatch(op) and not token.invalid:
                    out.append(self._random_operand(token))
                elif op in self.constants or (op.startswith("(") and op.endswith(")")):
                    # Delay rounding until the consuming command is known.
                    value = self.number(token, lookup=True, default=None, fractional=True)
                    out.append(Token(name, token.line, op if value is None else str(value),
                                     op if op in self.constants else None, invalid=value is None, bound=value))
                else:
                    out.append(token)
            else:
                self.program.inactive += 1
        if len(self.stack) != nesting:
            raise ValueError(f"{name} · 条件或随机分支未结束")
        self.files.pop()
        self.stream = parent
        return out

    def unknown(self, token):
        self.block(token, f"不支持的 RMS 指令或参数 {token.value}", "unsupported")
        # Report the instruction once, not one diagnostic per numeric operand.
        while self.stream and re.fullmatch(r"[-+]?\d+", self.stream[0].value):
            self.stream.popleft()

    def attributes(self, block, section):
        while self.stream:
            token = self.stream.popleft()
            op = token.value
            if op == "}":
                return
            if op == "{" or op.startswith("<"):
                raise ValueError(f"{token.where} · 代码块未正确结束")
            if op not in ATTRS[section]:
                self.unknown(token)
                continue
            if op == "spacing_to_other_terrain_types":
                op = "spacing_to_other_terrain"
            if op in ("set_scaling_to_map_size", "set_scaling_to_player_number"):
                for other in ("set_scaling_to_map_size", "set_scaling_to_player_number"):
                    if other != op and block.attributes.pop(other, None):
                        self.issues.add("review", "rms_last_scaling",
                                        f"本组同时写了两种缩放，按后出现的 {op} 计算", token.where)
            if op in ("set_scale_by_size", "set_scale_by_groups"):
                for name in ("set_scale_by_size", "set_scale_by_groups"):
                    block.attributes.pop(name, None)
            self.program.statements += 1
            if (op == "set_avoid_player_start_areas" and section == "terrain_generation"
                    and self.stream and (self.stream[0].bound is not None
                                         or DECIMAL.fullmatch(self.stream[0].value)
                                         or RND.fullmatch(self.stream[0].value))):
                # DE permits a distance after this flag. A bare flag must not
                # consume the next instruction, including an unknown one.
                distance = self.number(self.take(token))
                if not 0 <= distance <= 480:
                    self.block(token, "set_avoid_player_start_areas 支持的距离为 0 到 480 格")
                else:
                    self.issues.add("review", "rms_terrain_avoidance",
                                    f"出生点周围 {distance or 13} 格限制种子，扩张时按距离加权避让", token.where)
                values = (distance,)
            elif (op == "avoid_forest_zone" and self.stream
                    and self.stream[0].value in ATTRS[section] | {"}"}):
                values = (1,)
            elif op == "terrain_cost":
                values = self.number(self.take(token)), self.number(self.take(token), fractional=True)
            elif op == "default_terrain_cost":
                values = (self.number(self.take(token), fractional=True),)
            elif section == "objects_generation" and op in ("number_of_objects", "number_of_groups"):
                values = (self.number(self.take(token), object_count=True),)
            else:
                values = tuple(self.number(self.take(token)) for _ in range(ARITY.get(op, 1)))
            if "actor_area" in op:
                self.program.area_rules += 1
                if op == "actor_area_radius":
                    if not 0 <= values[0] <= 480:
                        self.block(token, "对象投放区半径应为 0 至 480 格")
                elif values and values[0] <= 0:
                    self.block(token, "对象投放区需要正整数编号")
            if op in ("replace_terrain", "default_terrain_replacement", "terrain_cost", "terrain_size", "avoid_actor_area"):
                block.repeat.append((op, values))
                continue
            if op in block.attributes:
                self.block(token, f"同一代码块重复指定 {op}")
            block.attributes[op] = values if len(values) > 1 else values[0] if values else True
        raise ValueError(f"{block.where} · 缺少代码块结束符")

    def map_info(self, token):
        """Read the public AI map type without pretending that it identifies a script."""
        name = self.take(token)
        kind = TYPES.get(name.value, TYPES.get(name.value.replace("_", "-")))
        if kind is None:
            kind = self.number(name)
        if kind not in TYPES.values() or kind < 0:
            self.block(name, f"未支持的 AI 地图编号 {kind}")
        if self.program.map_id is not None:
            self.block(token, "重复的 ai_info_map_type")
        self.program.map_id = kind
        if self.stream and re.fullmatch(r"[-+]?\d+", self.stream[0].value):
            nomad, michi, show = (self.number(self.take(token)) for _ in range(3))
            if nomad or michi:
                self.block(token, "尚未支持游牧或密林 AI 模式标记")
            if show not in (0, 1):
                self.block(token, "ai_info_map_type 的显示参数必须是 0 或 1")
            elif show:
                self.issues.add("review", "ai_objectives", "显示 AI 地图类型，未模拟原版目标窗口", token.where)

    def parse(self):
        self.stream = deque(self.expand(self.name))
        section = None
        while self.stream:
            token = self.stream.popleft()
            op = token.value
            self.program.statements += 1
            if op.startswith("<") and op.endswith(">"):
                section = op[1:-1]
                if section not in SECTIONS:
                    self.unknown(token)
                self.program.sections.append(section)
            elif op in BLOCKS:
                expected, n = BLOCKS[op]
                if section != expected:
                    self.block(token, f"{op} 必须位于 {expected} 段")
                operand = self.take(token) if n else None
                number = self.number(operand, default=None) if operand else None
                block = Block(op, number, token.where, symbol=operand.symbol if operand else None)
                if op == "create_connect_land_zones":
                    block.zones = (number, self.number(self.take(token)))
                if self.stream and self.stream[0].value == "{":
                    self.stream.popleft()
                    self.attributes(block, expected)
                if ("override_actor_radius_if_required" in block.attributes
                        and "actor_area_to_place_in" not in block.attributes):
                    self.block(token, "override_actor_radius_if_required 缺少 actor_area_to_place_in")
                if "actor_area_radius" in block.attributes and "actor_area" not in block.attributes:
                    self.block(token, "actor_area_radius 缺少 actor_area 编号")
                if len(self.program.blocks) >= MAX_BLOCKS:
                    raise ValueError("RMS 代码块数量超过上限")
                self.program.blocks.append(block)
            elif section == "objects_generation" and op == "create_actor_area":
                x, y, area, radius = (self.number(self.take(token)) for _ in range(4))
                if area <= 0 or not 0 <= radius <= 480:
                    self.block(token, "对象投放区需要正整数编号和 0 至 480 格半径")
                if len(self.program.actor_areas) >= MAX_BLOCKS:
                    raise ValueError("RMS 对象投放区数量超过上限")
                self.program.actor_areas.append((x, y, area, radius, token.where))
            elif section == "player_setup" and op == "circle_radius":
                radius = self.number(self.take(token))
                variation = self.number(self.take(token))
                if self.program.circle is not None:
                    self.block(token, "重复的 circle_radius")
                elif not 1 <= radius <= 50 or not 0 <= variation <= 480:
                    self.block(token, "circle_radius 半径限 1 至 50，偏移限 0 至 480")
                else:
                    self.program.circle = radius, variation
            elif section == "player_setup" and op == "behavior_version":
                value = self.take(token)
                if self.program.behavior_version is not None:
                    self.block(token, "重复的 behavior_version")
                elif value.value not in ("0", "1", "2"):
                    self.block(value, f"未支持 behavior_version {value.value}，只识别整数 0、1 和 2")
                else:
                    self.program.behavior_version = int(value.value)
            elif section == "player_setup" and op == "ai_info_map_type":
                self.map_info(token)
            elif section == "elevation_generation" and op == "enable_balanced_elevation":
                self.program.balanced = True
            elif section == "connection_generation" and op == "accumulate_connections":
                if self.program.accumulate or any(b.name.startswith("create_connect_") for b in self.program.blocks):
                    self.block(token, "accumulate_connections 仅支持在第一条连接指令前指定一次")
                else:
                    self.program.accumulate = True
            elif section == "cliff_generation" and op in CLIFFS:
                if op in self.program.cliffs:
                    self.block(token, f"重复的悬崖参数 {op}")
                self.program.cliff_origin = token.where
                self.program.cliffs[op] = self.number(self.take(token))
            elif section == "player_setup" and op in ("random_placement", "direct_placement", "grouped_by_team"):
                self.program.placement = op
            elif section == "terrain_generation" and op == "color_correction":
                key = self.take(token).value
                if self.program.color_correction is not None or key not in {
                        "cc_desert", "cc_jungle", "cc_autumn", "cc_winter"}:
                    self.block(token, f"重复或不支持的 color_correction · {key}")
                else:
                    self.program.color_correction = key
                    self.issues.add("review", "rms_color", f"已保留 {key.upper()} 色调，预览未模拟调色", token.where)
            elif section == "land_generation" and op == "enable_waves":
                flag = self.number(self.take(token))
                if self.program.waves is not None or flag not in (0, 1):
                    self.block(token, "enable_waves 只能指定一次，取 0 或 1")
                else:
                    self.program.waves = flag
                    self.issues.add("review", "rms_waves", f"已保留海浪开关 {flag}，预览未模拟海浪", token.where)
            elif section == "land_generation" and op == "base_terrain":
                self.program.base = self.number(self.take(token))
            else:
                self.unknown(token)
        if not self.program.blocks:
            self.issues.add("block", "no_blocks", "没有可生成地图的代码块")
        if self.program.inactive:
            self.issues.add("info", "inactive", f"当前条件和种子跳过 {self.program.inactive} 个词元，未展开未选分支")
        self.program.parse_draws = self.rng.draws
        return self.program
