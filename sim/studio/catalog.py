"""JSON-safe picker catalog for Studio, derived from the supplied rules and match book.

The rules decide which rows exist. The tables here only supply short Chinese names,
so a name without a translation is still listed under its raw key.
"""
from __future__ import annotations

from ..match import openings

# Names shared with sim/viewer/viewer.js use the same wording.
UNITS = {
    # Bundled profiles
    "villager": "村民", "militia": "民兵", "swordsman": "剑士", "spearman": "长矛兵",
    "pikeman": "长枪兵", "scout": "斥候", "knight": "骑士", "cavalier": "重装骑士",
    "archer": "弓箭手", "crossbowman": "弩手", "skirmisher": "掷矛手",
    "elite_skirmisher": "精锐掷矛手", "ram": "冲车", "mangonel": "轻型投石车", "monk": "僧侣",
    "trade_cart": "贸易马车", "trade_ship": "贸易船", "fishing_ship": "渔船", "transport": "运输船",
    "galley": "战船", "war_galley": "中型战船", "fire_ship": "喷火船",
    "heavy_fire_ship": "重型喷火船", "cannon_galleon": "炮舰",
    "town_center": "城镇中心", "house": "民居", "mill": "磨坊", "farm": "农田",
    "lumber_camp": "伐木场", "mining_camp": "采矿场", "barracks": "兵营", "stable": "马厩",
    "range": "靶场", "workshop": "攻城武器厂", "smith": "铁匠铺", "market": "市场", "dock": "船坞",
    "castle": "城堡", "tower": "箭塔", "wall": "城墙", "gate": "城门", "monastery": "修道院",
    "university": "大学", "wonder": "奇观",
    # Common names in supplied rules
    "man_at_arms": "披甲剑士", "long_swordsman": "长剑士", "two_handed_swordsman": "双手剑士",
    "champion": "冠军剑士", "halberdier": "戟兵", "eagle_scout": "鹰斥候", "eagle_warrior": "鹰勇士",
    "elite_eagle_warrior": "精锐鹰勇士", "arbalester": "劲弩手", "imperial_skirmisher": "帝国掷矛手",
    "hand_cannoneer": "火枪手", "cavalry_archer": "骑射手", "heavy_cavalry_archer": "重装骑射手",
    "light_cavalry": "轻骑兵", "hussar": "骠骑兵", "paladin": "圣骑士", "camel_rider": "骆驼骑兵",
    "heavy_camel_rider": "重装骆驼骑兵", "battle_elephant": "战象",
    "elite_battle_elephant": "精锐战象", "steppe_lancer": "草原枪骑兵",
    "elite_steppe_lancer": "精锐草原枪骑兵", "battering_ram": "冲车", "capped_ram": "加盖冲车",
    "siege_ram": "攻城冲车", "onager": "中型投石车", "siege_onager": "重型投石车",
    "scorpion": "弩炮", "heavy_scorpion": "重型弩炮", "bombard_cannon": "火炮",
    "trebuchet": "巨型投石机", "siege_tower": "攻城塔", "petard": "爆破兵", "missionary": "传教士",
    "galleon": "大型战船", "fire_galley": "火焰战船", "fast_fire_ship": "快速喷火船",
    "demolition_raft": "爆破筏", "demolition_ship": "爆破船", "heavy_demolition_ship": "重型爆破船",
    "transport_ship": "运输船", "archery_range": "靶场", "siege_workshop": "攻城武器厂",
    "blacksmith": "铁匠铺", "outpost": "前哨站", "watch_tower": "瞭望塔", "guard_tower": "警戒塔",
    "bombard_tower": "炮塔", "palisade_wall": "木栅栏", "palisade_gate": "栅栏门",
    "stone_wall": "石墙", "fortified_wall": "强化城墙", "fish_trap": "渔栅",
    "settlement": "聚落", "folwark": "庄园",
}
TECHS = {
    # Bundled profiles
    "loom": "织布机", "wheelbarrow": "独轮车", "hand_cart": "手推车", "horse_collar": "马轭",
    "double_bit_axe": "双刃斧", "bow_saw": "弓锯", "gold_mining": "金矿开采",
    "stone_mining": "石矿开采", "bloodlines": "血统", "fletching": "箭羽", "bodkin_arrow": "锥头箭",
    "forging": "锻造", "scale": "锁鳞甲", "masonry": "石工技术", "pikes": "长枪兵升级",
    "crossbows": "弩手升级", "elite_skirm": "精锐掷矛手升级", "weapons_drill": "兵器操练",
    "cavalier_line": "重装骑士升级", "naval_drill": "海军操练",
    # Common names in supplied rules
    "heavy_plow": "重犁", "crop_rotation": "轮作", "two_man_saw": "双人锯",
    "gold_shaft_mining": "金矿竖井", "stone_shaft_mining": "石矿竖井", "town_watch": "城镇瞭望",
    "town_patrol": "城镇巡逻", "husbandry": "畜牧", "squires": "侍从", "arson": "纵火",
    "supplies": "补给", "gambesons": "软甲", "thumb_ring": "拇指环", "iron_casting": "铸铁",
    "blast_furnace": "鼓风炉", "bracer": "护腕", "ballistics": "弹道学", "chemistry": "化学",
    "murder_holes": "杀人孔", "siege_engineers": "攻城工程师", "architecture": "建筑学",
    "heated_shot": "热弹", "arrowslits": "箭孔", "conscription": "征兵", "hoardings": "木围板",
    "sappers": "工兵", "careening": "倾船检修", "dry_dock": "干船坞", "shipwright": "造船工匠",
    "gillnets": "刺网", "caravan": "商队", "coinage": "铸币", "banking": "银行", "guilds": "行会",
    "redemption": "救赎", "atonement": "赎罪", "sanctity": "圣洁", "fervor": "热忱",
    "theocracy": "神权政治", "faith": "信仰",
}
CIVS = {
    # Bundled profiles
    "agrarian": "农耕", "maritime": "海洋", "cavalry": "骑兵",
    # Common names in supplied rules
    "armenians": "亚美尼亚", "aztecs": "阿兹特克", "bengalis": "孟加拉", "berbers": "柏柏尔",
    "bohemians": "波希米亚", "britons": "不列颠", "bulgarians": "保加利亚", "burgundians": "勃艮第",
    "burmese": "缅甸", "byzantines": "拜占庭", "celts": "凯尔特", "chinese": "中国",
    "cumans": "库曼", "dravidians": "达罗毗荼", "ethiopians": "埃塞俄比亚", "franks": "法兰克",
    "georgians": "格鲁吉亚", "goths": "哥特", "gurjaras": "瞿折罗", "hindustanis": "印度斯坦",
    "huns": "匈人", "incas": "印加", "italians": "意大利", "japanese": "日本", "khmer": "高棉",
    "koreans": "高丽", "lithuanians": "立陶宛", "magyars": "马扎尔", "malay": "马来",
    "malians": "马里", "mayans": "玛雅", "mongols": "蒙古", "persians": "波斯", "poles": "波兰",
    "portuguese": "葡萄牙", "romans": "罗马", "saracens": "萨拉森", "sicilians": "西西里",
    "slavs": "斯拉夫", "spanish": "西班牙", "tatars": "鞑靼", "teutons": "条顿", "turks": "土耳其",
    "vietnamese": "越南", "vikings": "维京",
}
STRATEGIES = {"balanced": "均衡", "rush": "快攻", "boom": "经济发展"}
CIVS.update({"danes": "丹麦", "indians": "印度", "jurchens": "女真", "khitans": "契丹",
             "magyar": "马扎尔", "mapuche": "马普切", "muisca": "穆伊斯卡", "saxons": "萨克森",
             "shu": "蜀", "tupi": "图皮", "varangians": "瓦良格", "wei": "魏", "wu": "吴"})
def local_names(info, index):
    """Fill unlabelled keys from the verified local conversion index."""
    for category, section in (("units", "units"), ("techs", "research")):
        names = {row["key"]: row["name_zh"] for row in index[section].values()
                 if row.get("key") and row.get("name_zh")}
        names.update({"upgrade_heavy_scorpion": "升级重型弩炮", "upgrade_onager": "升级中型投石车",
                      "upgrade_siege_onager": "升级重型投石车"})
        for item in info[category]:
            if item["kind"] == item["label"]:
                item["label"] = names.get(item["kind"], item["label"])


def _named(kind, names):
    return {"kind": kind, "label": names.get(kind, kind)}


def _unit(spec):
    return {
        **_named(spec.name, UNITS), "group": spec.group, "hp": spec.hp, "attack": spec.attack,
        "reach": spec.reach, "armor": spec.armor, "shield": spec.shield, "speed": spec.speed,
        "medium": spec.medium, "footprint": spec.footprint, "age": spec.age, "pop": spec.pop,
        "cost": list(spec.cost), "garrison": spec.garrison,
    }


def catalog(rules, book=None):
    """Return fresh rows sorted by kind. Costs are food, wood, gold, stone.

    Values are the base definitions, before civilization or research effects. Age
    advances are omitted from techs. Without a book, use the bundled opening plans.
    """
    if book is None:
        book = openings()
    return {
        "units": [_unit(spec) for _, spec in sorted(rules.types.items())],
        "techs": [{**_named(name, TECHS), "age": tech.age}
                  for name, tech in sorted(rules.techs.items()) if not tech.new_age],
        "civs": [_named(name, CIVS) for name in sorted(rules.civilizations)],
        "strategies": [_named(name, STRATEGIES) for name in sorted(book["plans"])],
    }
