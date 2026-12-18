#!/usr/bin/env python3
"""
流放之路2（PoE2）装备词缀问答 Agent Demo

特点：
- 零第三方依赖（仅使用 Python 标准库），支持任意 OpenAI 兼容接口
  （OpenAI / DeepSeek / 通义千问 / 硅基流动 / Kimi / OpenRouter / Ollama 等）。
- 直接读取 output/poe2_mods.jsonl 与 output/md/00_词缀数据说明.md，
  通过 Function Calling 做精确查询与权重概率计算（不需要向量 RAG）。

使用方式：
  1. 复制 config.example.env 为 .env 并填入你的 API_KEY / BASE_URL / MODEL
  2. 运行交互对话：python3 agent_demo.py
  3. 无 API Key 本地测试工具：python3 agent_demo.py --test-tools
"""
from __future__ import annotations
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from collections import defaultdict, deque
from pathlib import Path

import p2f_gem_links

ROOT = Path(__file__).resolve().parent
DATA_PATH = ROOT / "output" / "poe2_mods.jsonl"
UNIQUES_PATH = ROOT / "output" / "uniques" / "poe2_uniques.jsonl"
UNIQUE_TAGS_PATH = ROOT / "output" / "uniques" / "unique_tags.json"
SKILLS_PATH = ROOT / "output" / "skills" / "poe2_skills.jsonl"
KEYWORDS_PATH = ROOT / "output" / "keywords" / "poe2_keywords.jsonl"
PASSIVE_GRAPH_PATH = ROOT / "output" / "passive_tree" / "poe2_passive_graph.json"
ASCENDANCIES_PATH = ROOT / "output" / "ascendancies" / "poe2_ascendancies.jsonl"
EMOTIONS_PATH = ROOT / "output" / "liquid_emotions" / "poe2_emotions.jsonl"
ANOINTS_PATH = ROOT / "output" / "liquid_emotions" / "poe2_anoints.jsonl"
BASES_PATH = ROOT / "output" / "bases" / "poe2_bases.jsonl"
VAAL_ENCHANTS_PATH = ROOT / "output" / "bases" / "poe2_vaal_enchants.jsonl"
CRAFTING_PATH = ROOT / "output" / "crafting" / "poe2_crafting.jsonl"
CUSTOM_LOGIC_PATH = ROOT / "output" / "custom_logic.md"
CUSTOM_LOGIC_EN_PATH = ROOT / "output" / "custom_logic.en.md"
SETTINGS_PATH = ROOT / "output" / "runtime_settings.json"
DOC_PATH = ROOT / "output" / "md" / "00_词缀数据说明.md"

SUPPORTED_LANGS = ("zh", "en")


def normalize_lang(lang: str | None) -> str:
    """将语言标识归一化为 'zh' 或 'en'（同时兼容前端 'cn' / 'us'）。"""
    s = (lang or "").strip().lower()
    if s.startswith("en") or s == "us":
        return "en"
    return "zh"


def get_data_paths(lang: str = "zh") -> dict[str, Path]:
    """按语言返回各离线数据文件路径（图片与图标目录中英共用，仅文本数据按语言隔离）。"""
    lg = normalize_lang(lang)
    base = (ROOT / "output" / "en") if lg == "en" else (ROOT / "output")
    return {
        "mods": base / "poe2_mods.jsonl",
        "uniques": base / "uniques" / "poe2_uniques.jsonl",
        "unique_tags": ROOT / "output" / "uniques" / "unique_tags.json",
        "skills": base / "skills" / "poe2_skills.jsonl",
        "keywords": base / "keywords" / "poe2_keywords.jsonl",
        "passive_graph": base / "passive_tree" / "poe2_passive_graph.json",
        "ascendancies": base / "ascendancies" / "poe2_ascendancies.jsonl",
        "emotions": base / "liquid_emotions" / "poe2_emotions.jsonl",
        "anoints": base / "liquid_emotions" / "poe2_anoints.jsonl",
        "bases": base / "bases" / "poe2_bases.jsonl",
        "vaal_enchants": base / "bases" / "poe2_vaal_enchants.jsonl",
        "crafting": base / "crafting" / "poe2_crafting.jsonl",
        "custom_logic": CUSTOM_LOGIC_EN_PATH if lg == "en" else CUSTOM_LOGIC_PATH,
    }

# 确定性黑话 / 外号 / 简繁同义词归一化（仅精确整词匹配的短词，避免误伤长词）
SLANG_EXACT_MAP: dict[str, str] = {
    "切": "消减预兆",
    "瓦": "腐化",
    "mom": "心灵升华",
    "eb": "异能魔力",
    "es": "能量护盾",
}

# 确定性黑话 / 外号 / 台服词映射（单次正则按长度降序匹配，避免嵌套替换）
SLANG_SUBSTR_MAP: dict[str, str] = {
    # 工艺 / 预兆
    "削切预兆": "消减预兆",
    "削切": "消减预兆",
    # 暗金外号
    "尿布头": "靛蓝之冠",
    "大血甲": "冈姆的壮志",
    "球杖": "阿多尼娅的自我",
    "银叉": "符文猎手的呼唤",
    "寡妇弓": "遗孀之雹",
    "小鸟弓": "骤雨之弦",
    "帝王杖": "暗影的重负",
    "女王杖": "阿兹里的统治",
    "狼杖": "森林灵像",
    "黑鸡爪": "幻梦者之掌",
    "鸡爪": "神圣之火",
    "大脸手": "毁面者",
    "中毒手": "毒疫之指",
    "女王手": "阿兹里的捷思",
    "智手": "智行之手",
    "偷盾手": "精华收割器",
    "雷弹项链": "暴风之语",
    "百属": "均衡之符",
    "卡戒": "卡兰德之触",
    "火花项链": "烈火繁花",
    "冰花项链": "黄昏花瓣",
    "狼头": "极地之眼",
    "极地之嗥": "极地之眼",
    "極地之嗥": "极地之眼",
    "盛怒手": "死神铰链",
    "扑杀手": "恐惧之翼",
    "药水衣": "幻梦曲",
    "华服": "无生之辱",
    "女王衣": "阿兹里的威权",
    "精魂法器": "明光丝缕",
    "打宝箭袋": "卡迪罗的赌局",
    "独创": "奇思妙想",
    "分叉矛": "纠缠之舌",
    "神巅矛": "天选之人",
    "女王矛": "阿兹里的蔑视",
    # 机制 / 台服常用词
    "撲殺": "终结",
    "扑杀": "终结",
    "爆伤": "暴击伤害",
}

_SLANG_SUBSTR_LOWER: dict[str, str] = {k.lower(): v for k, v in SLANG_SUBSTR_MAP.items()}
_SLANG_SUBSTR_RE = re.compile(
    "|".join(re.escape(k) for k in sorted(SLANG_SUBSTR_MAP, key=len, reverse=True)),
    re.IGNORECASE,
)


def normalize_query_text(text: str, lang: str = "zh") -> str:
    """将单个检索词或短语中的玩家黑话、外号及简繁异体归一化为库内标准词（仅中文模式启用）。"""
    s = (text or "").strip()
    if not s:
        return ""
    if normalize_lang(lang) != "zh":
        return s
    exact = SLANG_EXACT_MAP.get(s.lower())
    if exact:
        return exact
    return _SLANG_SUBSTR_RE.sub(lambda m: _SLANG_SUBSTR_LOWER[m.group(0).lower()], s)


def normalize_keywords(keywords: list[str] | None, lang: str = "zh") -> list[str]:
    """对关键词列表逐项执行黑话/外号归一化（仅中文模式启用）。"""
    out: list[str] = []
    for kw in keywords or []:
        norm = normalize_query_text(kw, lang=lang)
        if norm:
            out.append(norm)
    return out


def format_slang_prompt_block(lang: str = "zh") -> str:
    """生成注入 System Prompt 的黑话/外号权威映射表（仅中文模式注入）。"""
    if normalize_lang(lang) != "zh":
        return ""
    pairs = [f"{k}→{v}" for k, v in SLANG_EXACT_MAP.items()]
    pairs.extend(f"{k}→{v}" for k, v in SLANG_SUBSTR_MAP.items())
    return (
        "\n\n## PoE2 玩家外号与黑话权威映射（严禁自行脑补或联想 1 代外号！必须严格按此表并用标准名查库）\n"
        + "；".join(pairs)
        + "\n"
    )

DEFAULT_RUNTIME_SETTINGS = {
    # —— 界面与数据语言（'zh' / 'en'）——
    "lang": "zh",
    # —— 模型 / 请求层（设置中心 → 模型与 API）——
    # context_window：模型真实能吃下的 token 数，用来裁剪历史与工具结果（不是 API 参数，只是本地预算）
    "context_window": 64000,
    "expert_context_window": 0,
    # max_output_tokens：单次回复上限；0 = 不下发 max_tokens，交给服务商默认值
    "max_output_tokens": 0,
    # request_timeout_sec：单次模型请求的读超时（推理模型 + 长上下文会慢，120s 常常不够）
    "request_timeout_sec": 120,
    # —— Agent 循环层（设置中心 → 检索与返回上限）——
    "temperature": 0.0,
    "require_tool_first": True,
    # 8 步对「先查暗金 → 再查词缀 → 再算概率」这类多段查询常常不够，撞上限就只剩一句提示；
    # 12 步覆盖面更广，代价只是每轮多几次很便宜的本地检索。
    "single_max_steps": 12,
    "expert_max_steps": 6,
    "limit_mods": 80,
    "limit_uniques": 40,
    "limit_bases": 35,
    "limit_skills": 30,
    "limit_passives": 30,
    "limit_anoints": 30,
    "limit_keywords": 15,
    "limit_mech_uniques": 35,
    "limit_mech_mods": 40,
    "limit_mech_skills": 40,
    "limit_rank_top_n": 20,
}


# —— 技能宝石标签条（对照 poe2db 技能宝石页的关键词筛选）——
# 只用来给同次数的标签排个稳定顺序；实际展示按出现次数降序，常见标签排在前面。
SKILL_TAG_ORDER = [
    "伙伴", "光环", "冰霜", "印记", "危害", "双足飞龙形态", "变形", "召唤生物", "可重复",
    "吟唱", "命令", "咒祈", "图腾", "增益", "层数", "巨熊形态", "引爆", "弹药", "战吼",
    "打击", "投射物", "持续性技能", "持续时间", "捷", "攻击", "效果区域", "新星", "旅行",
    "旗帜", "条件", "植物技能与蔓生", "榴弹", "残片", "永久性", "法术", "法球", "混沌",
    "清算", "火焰", "物理", "狼人形态", "猛击", "融合", "触发", "诅咒", "近战", "连锁",
    "闪电", "非凡", "风暴", "风系", "秘术", "弓", "锤", "元素", "战矛", "战弩", "节杖", "原始",
]
_SKILL_TAG_CATEGORY_RE = re.compile(r"^类别\s*[:：]\s*")
_SKILL_TAG_NOISE_RE = re.compile(r"^(等级|Level|需求|Requires)\s*[:：]")


def normalize_skill_tag(raw: str) -> str:
    """把宝石卡片的标签行清洗成筛选用标签。

    辅助宝石的 `类别: 晕眩` 只留分类名 `晕眩`（玩家真正会去筛的词）；
    `等级: (1—20)` 这类属性行根本不是标签，直接丢掉。
    """
    tag = _SKILL_TAG_CATEGORY_RE.sub("", (raw or "").strip())
    if not tag or _SKILL_TAG_NOISE_RE.match(tag):
        return ""
    return tag


def skill_tags_of(skill: dict) -> set[str]:
    return {t for t in (normalize_skill_tag(x) for x in (skill.get("tags") or "").split(",")) if t}


def load_runtime_settings() -> dict:
    cfg = dict(DEFAULT_RUNTIME_SETTINGS)
    if SETTINGS_PATH.exists():
        try:
            saved = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k in cfg:
                        cfg[k] = v
        except Exception:
            pass
    cfg["lang"] = normalize_lang(cfg.get("lang"))
    return cfg


# 整数型设置各自的合法区间；没列出来的沿用 1~300（返回条数一类参数够用了）
SETTING_RANGES = {
    "context_window": (2000, 2_000_000),
    "expert_context_window": (0, 2_000_000),
    "max_output_tokens": (0, 200_000),
    "request_timeout_sec": (10, 1800),
    "single_max_steps": (1, 60),
    "expert_max_steps": (1, 40),
}


_TRUTHY_STRINGS = {"1", "true", "yes", "on", "是", "开"}
_FALSY_STRINGS = {"0", "false", "no", "off", "否", "关", ""}


def _coerce_bool(value) -> bool:
    """字符串布尔按字面意思解析，避免 bool("false") is True 这种坑。"""
    if isinstance(value, str):
        text = value.strip().lower()
        if text in _TRUTHY_STRINGS:
            return True
        if text in _FALSY_STRINGS:
            return False
    return bool(value)


def save_runtime_settings(updates: dict) -> dict:
    cfg = load_runtime_settings()
    for k, v in (updates or {}).items():
        if k not in DEFAULT_RUNTIME_SETTINGS:
            continue
        default_val = DEFAULT_RUNTIME_SETTINGS[k]
        if isinstance(default_val, bool):
            cfg[k] = _coerce_bool(v)
        elif isinstance(default_val, int):
            low, high = SETTING_RANGES.get(k, (1, 300))
            try:
                cfg[k] = max(low, min(high, int(v)))
            except (TypeError, ValueError):
                pass
        elif isinstance(default_val, float):
            try:
                cfg[k] = max(0.0, min(2.0, round(float(v), 2)))
            except (TypeError, ValueError):
                pass
        elif isinstance(default_val, str):
            if k == "lang":
                cfg[k] = normalize_lang(str(v))
    SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


# ---------------------------------------------------------------------------
# 1.5 上下文窗口预算（历史裁剪 + 工具结果裁剪）
#
# context_window 只影响「本地发什么给模型」，不是 API 参数：模型窗口只有 64K 时硬塞 200K
# 历史只会换来 400 invalid_request_error 或者被服务商静默截断（前端看到的就是答非所问）。
# 所以这里统一做两件事：
#   1) 历史超预算就丢最早的几轮（系统提示词与最新提问永远保留）；
#   2) 单条工具结果超预算就截断（一次 search_mods 能返回上万个中文字符）。
# ---------------------------------------------------------------------------
CONTEXT_FILL_RATIO = 0.85   # 只用窗口的 85%，剩下的留给回复正文与分词误差
TOOL_RESULT_SHARE = 0.15    # 单条工具结果最多占窗口的 15%
CHARS_PER_TOKEN = 2.5       # token → 字符的保守换算（中文约 1 字 1 token，ASCII 约 4 字符 1 token）


def estimate_tokens(text: str) -> int:
    """粗估 token：CJK 字符按 1 字 ≈ 1 token，其余按 3 字符 ≈ 1 token（偏保守）。"""
    if not text:
        return 0
    cjk = 0
    for ch in text:
        code = ord(ch)
        if 0x2E80 <= code <= 0x9FFF or 0xF900 <= code <= 0xFAFF or 0xFF00 <= code <= 0xFFEF:
            cjk += 1
    other = len(text) - cjk
    return cjk + other // 3 + (1 if other % 3 else 0)


def estimate_messages_tokens(messages: list) -> int:
    total = 0
    for m in messages or []:
        content = m.get("content") or ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        for field in ("tool_calls", "reasoning_content"):
            if m.get(field):
                total += estimate_tokens(json.dumps(m[field], ensure_ascii=False))
        total += estimate_tokens(content) + 4  # 每条消息的 role/分隔符开销
    return total


def context_budget(context_window: int | None = None, reserve_tokens: int = 0) -> int:
    """这一次请求最多能给「系统提示词 + 历史」用多少 token。"""
    if context_window is None:
        context_window = load_runtime_settings()["context_window"]
    usable = int(max(2000, context_window) * CONTEXT_FILL_RATIO) - max(0, int(reserve_tokens or 0))
    return max(1024, usable)


def trim_messages_to_context(
    history: list,
    budget: int,
) -> tuple[list, int]:
    """按预算从最旧的消息开始丢，返回 (保留的消息, 丢弃条数)。

    - 最新一条消息永远保留：否则这一轮就等于没问。
    - 裁剪后不能以 assistant 开头（它对应的提问已经被裁掉了），最多保留到只剩一条。
    - 不处理 tool / assistant(tool_calls) 配对：历史里的多步工具调用由调用方先整理成纯文本历史。
    """
    msgs = list(history or [])
    if not msgs:
        return [], 0
    kept: list = []
    used = 0
    for m in reversed(msgs):
        cost = estimate_messages_tokens([m])
        if kept and used + cost > budget:
            break
        kept.append(m)
        used += cost
    kept.reverse()
    while len(kept) > 1 and (kept[0].get("role") or "") != "user":
        kept.pop(0)
    return kept, len(msgs) - len(kept)


def prepare_messages(
    system_text: str,
    history: list,
    context_window: int | None = None,
    reserve_tokens: int = 0,
) -> tuple[list, int]:
    """组装 [system] + 裁剪后的历史；有裁剪时在系统提示词里说明，避免模型以为看全了对话。"""
    if context_window is None or reserve_tokens == 0:
        rs = load_runtime_settings()
        context_window = rs["context_window"] if context_window is None else context_window
        reserve_tokens = reserve_tokens or rs["max_output_tokens"]
    budget = context_budget(context_window, reserve_tokens) - estimate_tokens(system_text)
    kept, dropped = trim_messages_to_context(history, max(256, budget))
    if dropped:
        system_text = (
            f"{system_text}\n\n"
            f"（提示：更早的 {dropped} 条对话已因上下文窗口 context_window={context_window} 被省略，"
            "请只基于当前可见内容回答；需要旧信息时请让用户重述关键点。）"
        )
    return [{"role": "system", "content": system_text}] + kept, dropped


def clip_tool_result(
    text: str,
    context_window: int | None = None,
    label: str = "工具结果",
) -> str:
    """把单条工具结果裁到窗口的一个固定份额内，避免一次检索吃掉整轮上下文。"""
    if not text:
        return text
    if context_window is None:
        context_window = load_runtime_settings()["context_window"]
    max_chars = max(800, int(context_window * TOOL_RESULT_SHARE * CHARS_PER_TOKEN))
    if len(text) <= max_chars:
        return text
    return (
        f"{text[:max_chars]}\n"
        f"…（{label}过长已截断：原始 {len(text)} 字符，只给了前 {max_chars} 字符。"
        "把检索条件写窄一点，或在 设置中心 → 模型与 API 调大上下文窗口 context_window）"
    )


TOOL_STUB = "（较早的工具结果已因上下文窗口不足被省略；需要这些数据请重新检索一次）"


def shrink_messages_to_budget(messages: list, budget: int, keep_recent: int = 2) -> list:
    """单轮工具循环里超预算时的兜底：只把较早的 tool 结果正文换成占位符。

    绝不能像裁剪历史那样整条删消息——assistant 的 tool_calls 与 tool 结果必须成对，
    删一条就是 400。所以这里保结构、丢正文，且最近 keep_recent 条工具结果原样留着
    （模型下一步通常正在用它们）。

    如果连「只留最近几条」都还超预算，就继续收紧到 1 条、0 条：宁可让模型重新检索，
    也不要把注定 400 的请求发出去。落到 0 条时结果里只剩占位符，模型会自己再查一次。
    """
    used = estimate_messages_tokens(messages)
    if not messages or used <= budget:
        return messages
    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    for keep in (keep_recent, 1, 0):
        for i in (tool_indexes[:-keep] if keep else tool_indexes):
            if used <= budget:
                return messages
            old = estimate_messages_tokens([messages[i]])
            replacement = {**messages[i], "content": TOOL_STUB}
            saving = old - estimate_messages_tokens([replacement])
            if saving > 0:
                messages[i] = replacement
                used -= saving
        if used <= budget:
            break
    return messages


ENV_PATH = ROOT / ".env"


# ---------------------------------------------------------------------------
# 1. 配置加载
# ---------------------------------------------------------------------------
def load_dotenv(path: Path):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


# ---------------------------------------------------------------------------
# 2. 词缀数据库（内存加载，1.8 万条约 0.1 秒）
# ---------------------------------------------------------------------------
class ModDatabase:
    def __init__(
        self,
        jsonl_path: Path | None = None,
        uniques_path: Path | None = None,
        lang: str = "zh",
    ):
        self.lang = normalize_lang(lang)
        paths = get_data_paths(self.lang)
        mods_path = jsonl_path if jsonl_path is not None else paths["mods"]
        if not mods_path.exists():
            raise FileNotFoundError(f"未找到词缀数据：{mods_path}")
        self.mods = [
            json.loads(line)
            for line in mods_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.categories = sorted({m["category"] for m in self.mods})
        self.groups = sorted({m["category_group"] for m in self.mods})
        self.sources = sorted({m["source"] for m in self.mods})

        u_path = uniques_path if uniques_path is not None else paths["uniques"]
        if u_path.exists():
            self.uniques = [
                json.loads(line)
                for line in u_path.read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]
        else:
            self.uniques = []
        self.unique_classes = sorted({u["item_class"] for u in self.uniques if u.get("item_class")})
        self.unique_tabs = sorted({u["tab"] for u in self.uniques if u.get("tab")})
        self.unique_tags_path = paths["unique_tags"]
        self.unique_tags: dict[str, list[str]] = self._load_unique_tags()

        self.skills = self._load_jsonl(paths["skills"])
        self.skills_by_slug = {s["slug"]: s for s in self.skills if s.get("slug")}
        # 标签条词表与每颗宝石的标签集合：启动时算一次，之后每次筛选都只是集合比对
        self.skill_tag_sets, self.skill_facets = self._build_skill_tag_index()
        self.keywords = self._load_jsonl(paths["keywords"])
        self.keywords_by_alias: dict[str, dict] = {}
        for kw in self.keywords:
            for a in kw.get("aliases") or [kw.get("name", "")]:
                if a:
                    self.keywords_by_alias[a] = kw

        # 天赋树图结构
        pg_path = paths["passive_graph"]
        if pg_path.exists():
            pg = json.loads(pg_path.read_text(encoding="utf-8"))
            self.passive_nodes: dict[str, dict] = pg.get("nodes", {})
            self.passive_class_starts: dict[str, str] = pg.get("class_starts", {})
            self.passive_valid_list: list[dict] = [
                n for n in self.passive_nodes.values()
                if not n.get("is_dnt") and (n.get("name") or n.get("stats"))
            ]
            # 前端规划器需要的图元信息：职业组/升华起点/点数/轨道常量/分组圆心
            self.passive_meta: dict = pg.get("meta", {})
            self.passive_class_groups: list[dict] = pg.get("class_groups", [])
            self.passive_ascendancy_starts: dict[str, str] = pg.get("ascendancy_starts", {})
            self.passive_points: dict = pg.get("points", {})
            self.passive_constants: dict = pg.get("constants", {})
            self.passive_group_centers: dict = pg.get("group_centers", {})
        else:
            self.passive_nodes = {}
            self.passive_class_starts = {}
            self.passive_valid_list = []
            self.passive_meta = {}
            self.passive_class_groups = []
            self.passive_ascendancy_starts = {}
            self.passive_points = {}
            self.passive_constants = {}
            self.passive_group_centers = {}

        self.ascendancies = self._load_jsonl(paths["ascendancies"])
        self.emotions = self._load_jsonl(paths["emotions"])
        self.anoints = self._load_jsonl(paths["anoints"])
        self.anoints_by_name = {a["name"]: a for a in self.anoints if a.get("name")}
        self.bases = self._load_jsonl(paths["bases"])
        for b in self.bases:
            b["_metrics"] = self._parse_base_metrics(b)
        self.base_groups = list(dict.fromkeys(b["group"] for b in self.bases if b.get("group")))
        self.base_categories = list(dict.fromkeys(b["category"] for b in self.bases if b.get("category")))
        self.vaal_enchants = self._load_jsonl(paths["vaal_enchants"])
        self.vaal_categories = list(dict.fromkeys(v["category"] for v in self.vaal_enchants if v.get("category")))
        self.crafting = self._load_jsonl(paths["crafting"])
        self.crafting_categories = list(dict.fromkeys(c["category"] for c in self.crafting if c.get("category")))

    @staticmethod
    def _load_jsonl(path: Path) -> list[dict]:
        if not path.exists():
            return []
        return [
            json.loads(line)
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def _load_unique_tags(self) -> dict[str, list[str]]:
        if not self.unique_tags_path.exists():
            return {}
        try:
            data = json.loads(self.unique_tags_path.read_text(encoding="utf-8"))
            return {k: list(v) for k, v in data.items() if isinstance(v, list)}
        except Exception:
            return {}

    def set_unique_tags(self, slug: str, tags: list[str]) -> list[str]:
        cleaned = []
        for t in tags:
            t = str(t).strip()
            if t and t not in cleaned:
                cleaned.append(t)
        if cleaned:
            self.unique_tags[slug] = cleaned
        else:
            self.unique_tags.pop(slug, None)
        self.unique_tags_path.parent.mkdir(parents=True, exist_ok=True)
        self.unique_tags_path.write_text(
            json.dumps(self.unique_tags, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return cleaned

    def all_custom_unique_tags(self) -> list[str]:
        return sorted({t for tags in self.unique_tags.values() for t in tags})

    @staticmethod
    def _max_number(text: str) -> float:
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", text)]
        return max(nums) if nums else 0.0

    def list_metadata(self) -> dict:
        by_group = defaultdict(set)
        for m in self.mods:
            by_group[m["category_group"]].add(m["category"])
        return {
            "total_records": len(self.mods),
            "categories_by_group": {g: sorted(v) for g, v in sorted(by_group.items())},
            "sources": self.sources,
            "total_uniques": len(self.uniques),
            "unique_tabs": self.unique_tabs,
            "unique_classes": self.unique_classes,
            "unique_custom_tags": self.all_custom_unique_tags(),
            "total_skills": len(self.skills),
            "total_keywords": len(self.keywords),
            "total_passives": len(self.passive_valid_list),
            "total_ascendancies": len(self.ascendancies),
            "total_anoints": len(self.anoints),
            "total_bases": len(self.bases),
            "base_groups": self.base_groups,
            "base_categories": self.base_categories,
            "total_vaal_enchants": len(self.vaal_enchants),
            "vaal_categories": self.vaal_categories,
            "total_crafting": len(self.crafting),
            "crafting_categories": self.crafting_categories,
        }

    @staticmethod
    def _parse_base_metrics(b: dict) -> dict[str, float]:
        stats = b.get("stats") or {}
        def _num(val: str) -> float:
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", str(val))]
            if not nums:
                return 0.0
            return sum(nums) / len(nums) if "-" in str(val) or "—" in str(val) else nums[0]

        phys = _num(stats.get("物理伤害") or stats.get("Physical Damage") or "")
        aps = _num(stats.get("每秒攻击次数") or stats.get("Attacks per Second") or "")
        crit = _num(stats.get("暴击率") or stats.get("Critical Hit Chance") or "")
        armour = _num(stats.get("护甲") or stats.get("Armour") or "")
        evasion = _num(stats.get("闪避值") or stats.get("Evasion Rating") or stats.get("Evasion") or "")
        es = _num(stats.get("能量护盾") or stats.get("Energy Shield") or "")
        ward = _num(stats.get("符文结界") or stats.get("Ward") or "")
        block = _num(stats.get("格挡几率") or stats.get("Chance to Block") or "")
        spirit = _num(stats.get("精魂") or stats.get("Spirit") or "")
        phys_dps = round(phys * aps, 1) if phys and aps else 0.0
        return {
            "phys_dps": phys_dps,
            "aps": aps,
            "crit": crit,
            "armour": armour,
            "evasion": evasion,
            "es": es,
            "ward": ward,
            "block": block,
            "spirit": spirit,
        }

    def search_bases(
        self,
        keywords: list[str] | None = None,
        group: str | None = None,
        category: str | None = None,
        min_req_level: int | None = None,
        max_req_level: int | None = None,
        has_implicit: bool = False,
        sort_by: str = "req_level",
        limit: int = 35,
    ) -> dict:
        """检索 1,827 件 PoE2 装备底材，支持按大类/部位/等级/固有词缀筛选，并按物理 DPS/护甲/闪避/护盾/暴击/攻速/需求等级排序。"""
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        g_filter = (group or "").strip()
        c_filter = (category or "").strip()
        matched = []
        for b in self.bases:
            if g_filter and b.get("group") != g_filter:
                continue
            if c_filter and b.get("category") != c_filter and c_filter.lower() not in (b.get("category_slug") or "").lower():
                continue
            lv = b.get("req_level")
            if min_req_level is not None and (lv is None or lv < min_req_level):
                continue
            if max_req_level is not None and (lv is not None and lv > max_req_level):
                continue
            if has_implicit and not (b.get("implicits") or b.get("granted_skills")):
                continue
            if kws:
                hay = " ".join([
                    b.get("name", ""),
                    b.get("name_en", ""),
                    b.get("group", ""),
                    b.get("category", ""),
                    b.get("requirements", ""),
                    " ".join(b.get("properties") or []),
                    " ".join(b.get("implicits") or []),
                    " ".join(b.get("explicits") or []),
                    " ".join(b.get("descriptions") or []),
                    " ".join(b.get("granted_skills") or []),
                ]).lower()
                if not all(k in hay for k in kws):
                    continue
            matched.append(b)

        sb = (sort_by or "req_level").strip().lower()
        if sb in ("phys_dps", "armour", "evasion", "es", "ward", "crit", "aps", "block", "spirit"):
            matched.sort(key=lambda x: ((x.get("_metrics") or {}).get(sb, 0.0), x.get("req_level") or 0), reverse=True)
        elif sb == "req_level_asc":
            matched.sort(key=lambda x: (x.get("req_level") if x.get("req_level") is not None else 999, x.get("name", "")))
        else:
            matched.sort(key=lambda x: (x.get("req_level") or 0, (x.get("_metrics") or {}).get("phys_dps", 0.0)), reverse=True)

        total = len(matched)
        out_items = []
        for b in matched[:limit]:
            row = {k: v for k, v in b.items() if k != "_metrics"}
            row["phys_dps"] = (b.get("_metrics") or {}).get("phys_dps", 0.0)
            out_items.append(row)
        return {
            "matched_count": total,
            "truncated": total > limit,
            "items": out_items,
        }

    def search_vaal_enchants(
        self,
        category: str | None = None,
        group: str | None = None,
        keywords: list[str] | None = None,
        limit: int = 60,
    ) -> dict:
        """检索全量 337 条瓦尔宝珠被腐化附魔（31 个装备与珠宝部位，普通/魔法/稀有/暗金通用）。"""
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        c_filter = (category or "").strip()
        g_filter = (group or "").strip()
        matched = []
        for v in self.vaal_enchants:
            if g_filter and v.get("group") != g_filter:
                continue
            if c_filter:
                c_low = c_filter.lower()
                if (
                    c_low != (v.get("category") or "").lower()
                    and c_low not in (v.get("category") or "").lower()
                    and c_low not in (v.get("category_slug") or "").lower()
                ):
                    continue
            if kws:
                hay = " ".join([
                    v.get("group", ""),
                    v.get("category", ""),
                    v.get("text", ""),
                    " ".join(v.get("tags") or []),
                ]).lower()
                if not all(k in hay for k in kws):
                    continue
            matched.append(v)
        total = len(matched)
        return {
            "matched_count": total,
            "truncated": total > limit,
            "note": "同部位底子无论普通/魔法/稀有/暗金品质，瓦尔宝珠腐化出附魔时均从对应部位池抽取。",
            "items": matched[:limit],
        }

    def search_crafting(
        self,
        keywords: list[str] | None = None,
        category: str | None = None,
        limit: int = 40,
    ) -> dict:
        """检索 PoE2 常规工艺物品（蜕变/点金/富豪/增幅/崇高/剥离/混沌/亵渎骨头及 27 种做装预兆）。"""
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        c_filter = (category or "").strip()
        matched = []
        for c in self.crafting:
            if c_filter and c.get("category") != c_filter:
                continue
            if kws:
                hay = " ".join([
                    c.get("name", ""),
                    c.get("name_en", ""),
                    c.get("category", ""),
                    c.get("restriction", ""),
                    c.get("summary_effect", ""),
                    " ".join(c.get("explicit_mods") or []),
                    c.get("description", ""),
                ]).lower()
                if not all(k in hay for k in kws):
                    continue
            matched.append(c)
        total = len(matched)
        return {
            "matched_count": total,
            "truncated": total > limit,
            "items": matched[:limit],
        }

    def search_anoints(
        self,
        keywords: list[str] | None = None,
        emotions: list[str] | None = None,
        anoint_only: bool = False,
        include_emotion_items: bool = False,
        limit: int = 30,
    ) -> dict:
        """检索液化情感涂油配方（957 条核心天赋，含 18 条涂油专属天赋），支持按天赋名/效果或按情感材料反查。"""
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        emos = [e.lower() for e in (emotions or []) if e]
        matched = []
        for a in self.anoints:
            if anoint_only and not a.get("anoint_only"):
                continue
            if emos:
                # 检查配方里是否包含指定的所有情感关键词（支持多瓶同名匹配计数）
                full_list = [x.lower() for x in (a.get("emotions_full") or [])]
                short_list = [x.lower() for x in (a.get("emotions_short") or [])]
                used = [False] * len(full_list)
                ok = True
                for want in emos:
                    found_idx = -1
                    for idx in range(len(full_list)):
                        if not used[idx] and (want in full_list[idx] or want in short_list[idx]):
                            found_idx = idx
                            break
                    if found_idx < 0:
                        ok = False
                        break
                    used[found_idx] = True
                if not ok:
                    continue
            blob = " ".join([
                a.get("name", ""),
                a.get("english_name", ""),
                a.get("recipe_str", ""),
                " ".join(a.get("stats") or []),
            ]).lower()
            if kws and not all(k in blob for k in kws):
                continue
            matched.append(a)
        out = {
            "matched_count": len(matched),
            "truncated": len(matched) > limit,
            "items": matched[:limit],
        }
        if include_emotion_items:
            out["emotion_items"] = self.emotions
        return out

    def get_ascendancy(self, name: str | None = None) -> dict:
        """获取指定升华（或基础职业下所有升华）的完整大小点、前置依赖链与效果；不传 name 时返回全部 27 个升华目录。"""
        if not name:
            return {
                "total": len(self.ascendancies),
                "items": [
                    {
                        "name": a["name"],
                        "slug": a["slug"],
                        "base_class": a["base_class"],
                        "english_name": a["english_name"],
                        "node_count": a["node_count"],
                    }
                    for a in self.ascendancies
                ],
            }
        q = name.strip().lower()
        hits = [
            a for a in self.ascendancies
            if q in a["name"].lower()
            or q in a["english_name"].lower()
            or q in a["base_class"].lower()
            or q == a["slug"].lower()
        ]
        if not hits:
            return {"error": f"未找到升华或职业 '{name}'", "available": [a["name"] for a in self.ascendancies]}
        return {"matched_count": len(hits), "items": hits}

    def search_passives(
        self,
        keywords: list[str] | None = None,
        node_type: str | None = None,
        ascendancy: str | None = None,
        limit: int = 30,
    ) -> dict:
        """检索天赋树节点（基石/核心/小天赋/升华/珠宝插槽），重要大点优先排前。"""
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        type_rank = {"基石天赋": 5, "核心天赋": 4, "升华天赋": 3, "珠宝插槽": 2, "专精": 1, "小天赋": 0}
        hits = []
        for n in self.passive_valid_list:
            if node_type and node_type != n.get("node_type"):
                continue
            if ascendancy and ascendancy not in (n.get("ascendancy") or ""):
                continue
            lines = [n.get("name", ""), n.get("ascendancy", ""), n.get("node_type", "")] + (n.get("stats") or [])
            blob = " ".join(lines).lower()
            if kws and not all(k in blob for k in kws):
                continue
            same_line = sum(1 for ln in lines if kws and all(k in ln.lower() for k in kws))
            score = (10 if same_line > 0 else 0) + type_rank.get(n.get("node_type", ""), 0)
            anoint = self.anoints_by_name.get(n["name"])
            row = {
                "id": n["id"],
                "name": n["name"],
                "node_type": n["node_type"],
                "ascendancy": n.get("ascendancy", ""),
                "stats": n.get("stats") or [],
                "x": n.get("x"),
                "y": n.get("y"),
            }
            if anoint:
                row["anoint_recipe"] = anoint["recipe_str"]
                row["anoint_only"] = anoint.get("anoint_only", False)
            hits.append((score, row))
        hits.sort(key=lambda x: (-x[0], x[1]["name"]))
        return {
            "matched_count": len(hits),
            "truncated": len(hits) > limit,
            "items": [x[1] for x in hits[:limit]],
        }

    def _resolve_passive_node(self, ref: str) -> str | None:
        ref = (ref or "").strip()
        if not ref:
            return None
        if ref in self.passive_nodes:
            return ref
        if ref in self.passive_class_starts:
            return self.passive_class_starts[ref]
        # 精确中文名匹配（优先主树节点：576 个天赋名重名，其中 64 个名字同时出现在
        # 升华与主树。若优先升华节点，算点会因升华孤岛无法连通而直接报错）
        priority = {"基石天赋": 5, "核心天赋": 4, "职业起点": 3, "珠宝插槽": 2, "小天赋": 2, "专精": 1, "升华天赋": 0, "升华起点": 0}
        exact = [n for n in self.passive_valid_list if n.get("name") == ref]
        if exact:
            exact.sort(key=lambda n: -priority.get(n.get("node_type", ""), 0))
            return exact[0]["id"]
        # 模糊包含匹配
        fuzzy = [n for n in self.passive_valid_list if ref in (n.get("name") or "")]
        if fuzzy:
            fuzzy.sort(key=lambda n: (-priority.get(n.get("node_type", ""), 0), len(n.get("name", ""))))
            return fuzzy[0]["id"]
        return None

    def shortest_passive_path(self, start: str, targets: list[str]) -> dict:
        """
        使用无向图 BFS 计算从起点（职业名/升华名/任意天赋节点）经过 1 个或多个目标天赋的最短路径与所需点数。
        多目标时采用多源 BFS 贪心连通（Steiner 树近似），自动复用已点路径以节省天赋点。
        """
        if not self.passive_nodes:
            return {"error": "未加载天赋树图结构数据"}

        start_id = self._resolve_passive_node(start)
        if not start_id:
            return {
                "error": f"未找到起点 '{start}'",
                "available_classes": sorted(self.passive_class_starts.keys())[:20],
            }

        target_ids = []
        unresolved = []
        for t in (targets or []):
            tid = self._resolve_passive_node(t)
            if tid:
                if tid not in target_ids:
                    target_ids.append(tid)
            else:
                unresolved.append(t)
        if unresolved:
            return {"error": f"以下目标天赋未找到：{unresolved}，请先用 search_passives 查准确名称或 ID"}
        if not target_ids:
            return {"error": "请至少提供一个目标天赋"}

        def bfs_from_set(sources: set[str], goal_set: set[str]) -> list[str] | None:
            q = deque(sources)
            parent: dict[str, str | None] = {s: None for s in sources}
            while q:
                cur = q.popleft()
                if cur in goal_set:
                    path = []
                    node = cur
                    while node is not None:
                        path.append(node)
                        node = parent[node]
                    path.reverse()
                    return path
                cur_node = self.passive_nodes.get(cur)
                if not cur_node:
                    continue
                for nb in cur_node.get("neighbors") or []:
                    if nb in parent:
                        continue
                    nb_node = self.passive_nodes.get(nb)
                    if not nb_node:
                        continue
                    # 寻路不穿行升华孤岛、专精节点以及其他职业的出生点
                    nt = nb_node.get("node_type", "")
                    if nb not in goal_set and nt in ("升华天赋", "升华起点", "专精", "职业起点"):
                        continue
                    parent[nb] = cur
                    q.append(nb)
            return None

        allocated: set[str] = {start_id}
        remaining: set[str] = set(target_ids) - allocated
        legs = []

        while remaining:
            path = bfs_from_set(allocated, remaining)
            if not path:
                return {
                    "error": f"无法在主天赋树上连通以下目标：{[self.passive_nodes[x]['name'] for x in remaining]}（可能是升华专属节点或未连通节点）"
                }
            reached = path[-1]
            remaining.remove(reached)
            new_nodes = [nid for nid in path if nid not in allocated]
            allocated.update(new_nodes)
            legs.append({
                "from": self.passive_nodes[path[0]]["name"] or path[0],
                "to": self.passive_nodes[reached]["name"] or reached,
                "to_id": reached,
                "added_points": len(new_nodes),
                "path": [
                    {
                        "id": nid,
                        "name": self.passive_nodes[nid].get("name", ""),
                        "node_type": self.passive_nodes[nid].get("node_type", ""),
                        "stats": self.passive_nodes[nid].get("stats") or [],
                    }
                    for nid in path
                ],
            })

        start_is_class = self.passive_nodes[start_id].get("node_type") == "职业起点"
        total_points = len(allocated) - (1 if start_is_class else 0)
        notables_on_path = [
            {"id": nid, "name": self.passive_nodes[nid]["name"], "node_type": self.passive_nodes[nid]["node_type"]}
            for nid in allocated
            if self.passive_nodes[nid].get("node_type") in ("基石天赋", "核心天赋", "珠宝插槽")
        ]

        return {
            "start": start,
            "start_node_id": start_id,
            "start_node_name": self.passive_nodes[start_id].get("name", ""),
            "targets": [self.passive_nodes[tid]["name"] for tid in target_ids],
            "total_points_required": total_points,
            "allocated_node_count": len(allocated),
            "notables_and_keystones_passed": notables_on_path,
            "legs": legs,
        }

    def format_unique_item(self, u: dict) -> dict:
        slug = u.get("slug", "")
        img_file = u.get("image_file") or ""
        img_web = f"/unique-images/{Path(img_file).name}" if img_file else ""
        granted = []
        for sk in (u.get("granted_skills") or []):
            s_icon = sk.get("icon_file") or ""
            granted.append({
                "slug": sk.get("slug", ""),
                "name": sk.get("name", ""),
                "icon_web_path": f"/skill-icons/{Path(s_icon).name}" if s_icon else "",
            })
        return {
            "slug": slug,
            "tab": u.get("tab"),
            "name": u.get("name"),
            "english_name": u.get("english_name", ""),
            "base_type": u.get("base_type"),
            "item_class": u.get("item_class"),
            "requirements": u.get("requirements"),
            "properties": u.get("properties") or [],
            "detailed_properties": u.get("detailed_properties") or [],
            "implicit_mods": u.get("implicit_mods") or [],
            "explicit_mods": u.get("explicit_mods") or [],
            "cultivated_mods": u.get("cultivated_mods") or [],
            "affinity_mods": u.get("affinity_mods") or [],
            "flavour_text": u.get("flavour_text", ""),
            "granted_skills": granted,
            "keywords_used": u.get("keywords_used") or [],
            "custom_tags": self.unique_tags.get(slug, []),
            "corrupted": u.get("corrupted", False),
            "url": u.get("url"),
            "image_web_path": img_web,
        }

    def get_unique_by_slug(self, slug: str) -> dict | None:
        for u in self.uniques:
            if u.get("slug") == slug:
                return self.format_unique_item(u)
        return None

    def get_skill_detail(self, slug: str) -> dict | None:
        s = self.skills_by_slug.get(slug)
        if not s and slug:
            s = next((r for r in self.skills if r.get("ascendancy_grant") and
                      slug in (r["name"], r["english_name"], *r.get("aliases", []))), None)
        if not s:
            return None
        item = dict(s)
        icon_f = s.get("icon_file") or ""
        item["icon_web_path"] = f"/skill-icons/{Path(icon_f).name}" if icon_f else ""

        def resolve_list(slugs: list[str]) -> list[dict]:
            out = []
            for sl in slugs:
                ref = self.skills_by_slug.get(sl)
                if ref:
                    ic = ref.get("icon_file") or ""
                    out.append({
                        "slug": sl,
                        "name": ref.get("name", sl),
                        "gem_color": ref.get("gem_color", ""),
                        "category": ref.get("category", ""),
                        "description": (ref.get("description") or "").split("\n")[0][:90],
                        "icon_web_path": f"/skill-icons/{Path(ic).name}" if ic else "",
                    })
                else:
                    out.append({"slug": sl, "name": sl, "gem_color": "", "category": "", "description": "", "icon_web_path": ""})
            return out

        if s.get("ascendancy_grant"):
            from p2f_granted_skills import guidance
            item["support_guidance"] = guidance(self, s)
        item["supported_by_items"] = resolve_list(s.get("supported_by") or [])
        item["supported_gems_items"] = resolve_list(s.get("supported_gems") or [])
        return item

    def search_skills(
        self,
        keywords: list[str] | None = None,
        category: str | None = None,
        gem_color: str | None = None,
        tags: list[str] | str | None = None,
        limit: int = 30,
        compact: bool = False,
    ) -> dict:
        """检索技能/宝石。

        tags：标签筛选项（AND 逻辑），对应前端 poe2db 式关键词条；
        limit<=0 表示返回全部命中（技能页一次铺完整个库）；
        compact=True 时只回列表卡片需要的字段（等级表/Supported By 交给详情接口）。
        """
        kws = [k.lower() for k in normalize_keywords(keywords, lang=self.lang)]
        if isinstance(tags, str):
            tag_list = [t for t in re.split(r"[,，\s]+", tags) if t]
        else:
            tag_list = [t for t in (tags or []) if t]
        matched = []
        for s in self.skills:
            if category and category != s.get("category"):
                continue
            if gem_color and gem_color not in (s.get("gem_color") or ""):
                continue
            if tag_list:
                have = self.skill_tag_sets.get(s.get("slug", ""), set())
                if not all(t in have for t in tag_list):
                    continue
            blob = " ".join([
                s.get("name", ""),
                s.get("english_name", ""),
                " ".join(s.get("aliases", [])),
                s.get("category", ""),
                s.get("gem_color", ""),
                s.get("type_line", ""),
                s.get("tags", ""),
                s.get("description", ""),
                " ".join(s.get("properties") or []),
                " ".join(s.get("explicit_mods") or []),
                " ".join(s.get("quality_mods") or []),
            ]).lower()
            if kws and not all(k in blob for k in kws):
                continue
            matched.append(self._skill_list_item(s) if compact else self._skill_full_item(s))
        items = matched[:limit] if limit and limit > 0 else matched
        return {
            "matched_count": len(matched),
            "total": len(self.skills),
            "truncated": bool(limit and limit > 0 and len(matched) > limit),
            "items": items,
        }

    def _build_skill_tag_index(self) -> tuple[dict[str, set[str]], list[dict]]:
        """预生成「slug → 标签集合」和筛选条词表（含出现次数）。

        词表按出现次数降序（常见标签先露脸），同次数用 poe2db 的展示顺序兜底。
        """
        counts: dict[str, int] = defaultdict(int)
        by_slug: dict[str, set[str]] = {}
        for s in self.skills:
            tags = skill_tags_of(s)
            if s.get("slug"):
                by_slug[s["slug"]] = tags
            for t in tags:
                counts[t] += 1
        order = {t: i for i, t in enumerate(SKILL_TAG_ORDER)}
        facets = [
            {"tag": t, "count": c}
            for t, c in sorted(counts.items(), key=lambda kv: (-kv[1], order.get(kv[0], len(SKILL_TAG_ORDER)), kv[0]))
        ]
        return by_slug, facets

    @staticmethod
    def _skill_icon_web_path(s: dict) -> str:
        icon_f = s.get("icon_file") or ""
        return f"/skill-icons/{Path(icon_f).name}" if icon_f else ""

    def _skill_full_item(self, s: dict) -> dict:
        item = dict(s)
        item["icon_web_path"] = self._skill_icon_web_path(s)
        return item

    def _skill_list_item(self, s: dict) -> dict:
        """列表卡片用的精简技能条目：去掉 1—40 级表和整份 Supported By，响应体积能小一个量级。"""
        desc = (s.get("description") or "").split("\n")[0].strip()
        if len(desc) > 96:
            desc = desc[:94] + "…"
        return {
            "slug": s.get("slug", ""),
            "name": s.get("name", ""),
            "english_name": s.get("english_name", ""),
            "category": s.get("category", ""),
            "gem_color": s.get("gem_color", ""),
            "type_line": s.get("type_line", ""),
            "tags": s.get("tags", ""),
            "description": desc,
            "explicit_mods": (s.get("explicit_mods") or [])[:3],
            "icon_web_path": self._skill_icon_web_path(s),
        }


    def rank_skills_by_level(
        self,
        level: int = 20,
        metric: str = "attack_multiplier",
        tag_filter: str | None = None,
        top_n: int = 20,
    ) -> dict:
        """
        全量扫描所有 1119 个宝石的 Level Effect 等级数值表，按指定等级和指标精确排序（防止大模型靠猜漏掉高倍率/高点伤技能）。
        metric:
          - 'attack_multiplier': 按指定等级的伤害倍率(%)降序排列（攻击技能核心指标）
          - 'spell_damage': 按指定等级的基础伤害数值（如 '造成 X - Y 伤害' 的均值）降序排列（法术技能核心指标）
          - 'mana': 按指定等级的魔力消耗降序排列
        """
        lv_str = str(level)
        ranked = []
        skip_cols = {
            "等级", "Requires 等级", "力量", "敏捷", "智慧", "魔力",
            "Level", "Requires Level", "Str", "Dex", "Int", "Mana", "Cost",
        }
        tf_low = (tag_filter or "").strip().lower()

        for g in self.skills:
            if tf_low:
                blob = f"{g.get('type_line', '')} {g.get('tags', '')} {g.get('active_types', '')} {g.get('category', '')}".lower()
                if tf_low not in blob:
                    continue
            lv = g.get("level_effect") or {}
            headers = lv.get("headers") or []
            rows = lv.get("rows") or []
            target_row = None
            for r in rows:
                if r and r[0].strip() == lv_str:
                    target_row = r
                    break
            if not target_row:
                continue

            best_score = 0.0
            best_col = ""
            best_val = ""
            all_cols = {}

            for h, val in zip(headers[1:], target_row[1:]):
                if not val:
                    continue
                all_cols[h] = val
                if metric == "mana":
                    if h in ("魔力", "Mana", "Cost"):
                        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", val)]
                        if nums:
                            best_score, best_col, best_val = max(nums), h, val
                elif metric == "attack_multiplier":
                    if h in skip_cols or "%" not in val:
                        continue
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", val)]
                    if nums and max(nums) > best_score:
                        best_score, best_col, best_val = max(nums), h, val
                elif metric == "spell_damage":
                    if h in skip_cols or "%" in val:
                        continue
                    # 优先匹配带「伤害」或「Damage」的列
                    if "伤害" not in h and "damage" not in h.lower():
                        continue
                    nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", val.replace(",", " "))]
                    if nums:
                        avg = sum(nums) / len(nums)
                        if avg > best_score:
                            best_score, best_col, best_val = avg, h, val

            if best_score > 0:
                ranked.append((best_score, {
                    "name": g.get("name"),
                    "slug": g.get("slug"),
                    "category": g.get("category"),
                    "type_line": g.get("type_line"),
                    "tags": g.get("tags"),
                    "level": level,
                    "metric_column": best_col,
                    "metric_value": best_val,
                    "score": round(best_score, 2),
                    "level_row": all_cols,
                }))

        ranked.sort(key=lambda x: -x[0])
        return {
            "level": level,
            "metric": metric,
            "tag_filter": tag_filter,
            "scanned_gems": len(self.skills),
            "matched_count": len(ranked),
            "top_items": [x[1] for x in ranked[:top_n]],
        }

    def search_keywords(self, query: str, limit: int = 15) -> dict:
        q = normalize_query_text(query, lang=self.lang).lower()
        exact, partial = [], []
        for kw in self.keywords:
            aliases = [a.lower() for a in (kw.get("aliases") or [kw.get("name", "")])]
            if q in aliases or q == (kw.get("name") or "").lower():
                exact.append(kw)
            elif q in " ".join(aliases) or q in (kw.get("description") or "").lower():
                partial.append(kw)
        items = (exact + partial)[:limit]
        return {
            "matched_count": len(exact) + len(partial),
            "items": items,
        }

    # 内置 PoE2 同义词映射，避免模型临场忘换近义词
    SYNONYM_MAP = {
        "生命": ["生命上限", "生命"],
        "生命值": ["生命上限", "生命"],
        "血量": ["生命上限", "生命"],
        "魔力": ["魔力上限", "魔力"],
        "蓝量": ["魔力上限", "魔力"],
        "护盾": ["能量护盾"],
        "ES": ["能量护盾"],
        "暴击": ["暴击率", "暴击几率", "暴击伤害"],
        "暴击率": ["暴击率", "暴击几率"],
        "输出": ["伤害", "暴击", "荆棘", "点燃", "流血", "中毒", "腐化之血", "异常"],
        "伤害": ["伤害", "荆棘", "点燃", "流血", "中毒", "腐化之血"],
        "吸血": ["生命偷取"],
        "反伤": ["荆棘"],
        "攻速": ["攻击速度", "技能速度"],
        "施法速度": ["施法速度", "技能速度"],
    }

    SYNONYM_MAP_EN = {
        "life": ["maximum life", "life"],
        "hp": ["maximum life", "life"],
        "mana": ["maximum mana", "mana"],
        "es": ["energy shield"],
        "energy shield": ["energy shield"],
        "crit": ["critical hit chance", "critical damage", "critical"],
        "damage": ["damage", "thorns", "ignite", "bleed", "poison"],
        "dps": ["damage", "critical", "attack speed", "cast speed"],
        "leech": ["life leech", "leech"],
        "thorns": ["thorns"],
        "attack speed": ["attack speed", "skill speed"],
        "cast speed": ["cast speed", "skill speed"],
    }

    def search_mechanism(
        self,
        core_stat: str,
        goal: str | None = None,
        scope: str = "all",
        limit_uniques: int | None = None,
        limit_mods: int | None = None,
        limit_skills: int | None = None,
    ) -> dict:
        rs = load_runtime_settings()
        limit_uniques = limit_uniques if limit_uniques is not None else rs["limit_mech_uniques"]
        limit_mods = limit_mods if limit_mods is not None else rs["limit_mech_mods"]
        limit_skills = limit_skills if limit_skills is not None else rs["limit_mech_skills"]
        if goal is None:
            goal = "damage" if self.lang == "en" else "伤害"
        stat_key = normalize_query_text(core_stat, lang=self.lang)
        goal_key = normalize_query_text(goal, lang=self.lang) if goal else ""
        if self.lang == "en":
            stat_terms = self.SYNONYM_MAP_EN.get(stat_key.lower(), [stat_key.lower()])
            goal_terms = self.SYNONYM_MAP_EN.get(goal_key.lower(), [goal_key.lower()]) if goal_key else []
            mech_patterns = [
                ("Scaling", ["per "]),
                ("Conversion/Extra", ["as extra", "converted", "added", "gain "]),
                ("Cost/Sacrifice", ["cost", "sacrifice"]),
            ]
            noise_phrases = (
                "life leech", "mana leech", "regenerated per second", "regenerate ",
                "life on kill", "life on hit", "recouped as life", "lose ",
            )
        else:
            stat_terms = self.SYNONYM_MAP.get(stat_key, [stat_key])
            goal_terms = self.SYNONYM_MAP.get(goal_key, [goal_key]) if goal_key else []
            mech_patterns = [
                ("缩放型", ["每"]),
                ("转化/附加型", ["相当于", "等同", "转化为", "附加", "造成"]),
                ("消耗/献祭型", ["消耗", "献祭"]),
            ]
            noise_phrases = (
                "生命偷取", "魔力偷取", "每秒再生", "每秒回复",
                "每击败", "每击中一名敌人获得", "吸纳为生命", "每秒失去",
            )

        out = {
            "core_stat": core_stat,
            "expanded_stat_terms": stat_terms,
            "goal": goal,
            "scope": scope,
        }

        # 1. 扫描暗金
        if scope in ("all", "equipment"):
            unique_hits = []
            for u in self.uniques:
                mod_lines = (
                    (u.get("implicit_mods") or [])
                    + (u.get("explicit_mods") or [])
                    + (u.get("cultivated_mods") or [])
                    + (u.get("affinity_mods") or [])
                )
                matched_types = []
                matched_lines = []
                has_goal = False
                for ln in mod_lines:
                    ln_cmp = ln.lower() if self.lang == "en" else ln
                    if not any(st in ln_cmp for st in stat_terms):
                        continue
                    if any(np in ln_cmp for np in noise_phrases):
                        continue
                    for mtype, mwords in mech_patterns:
                        if any(mw in ln_cmp for mw in mwords):
                            if mtype not in matched_types:
                                matched_types.append(mtype)
                            if ln not in matched_lines:
                                matched_lines.append(ln)
                            if not goal_terms or any(gt in ln_cmp for gt in goal_terms):
                                has_goal = True
                if matched_lines:
                    score = (10 if has_goal else 0) + (3 if any(stat_terms[0] in (l.lower() if self.lang == "en" else l) for l in matched_lines) else 0) + len(matched_lines)
                    fmt = self.format_unique_item(u)
                    unique_hits.append((score, {
                        "name": fmt["name"],
                        "base_type": fmt["base_type"],
                        "item_class": fmt["item_class"],
                        "requirements": fmt["requirements"],
                        "mechanism_types": matched_types,
                        "matched_lines": matched_lines,
                        "explicit_mods": fmt["explicit_mods"],
                        "cultivated_mods": fmt["cultivated_mods"],
                    }))
            unique_hits.sort(key=lambda x: (-x[0], x[1]["name"]))
            out["unique_matched_count"] = len(unique_hits)
            out["uniques"] = [x[1] for x in unique_hits[:limit_uniques]]

        # 2. 扫描普通/稀有/渎灵/增幅器词缀
        if scope in ("all", "equipment"):
            mod_grouped = defaultdict(list)
            for m in self.mods:
                txt = m["text"]
                txt_cmp = txt.lower() if self.lang == "en" else txt
                if not any(st in txt_cmp for st in stat_terms):
                    continue
                if any(np in txt_cmp for np in noise_phrases):
                    continue
                hit_type = None
                for mtype, mwords in mech_patterns:
                    if any(mw in txt_cmp for mw in mwords):
                        hit_type = mtype
                        break
                if not hit_type:
                    continue
                if goal_terms and not any(gt in txt_cmp for gt in goal_terms) and hit_type not in ("消耗/献祭型", "Cost/Sacrifice"):
                    continue
                key = (
                    hit_type,
                    m["source"],
                    m["affix_type"],
                    m["name"] or "-",
                    m["level"],
                    txt,
                    m["weight"],
                    "/".join(m["mod_family"]),
                )
                mod_grouped[key].append(m["category"])

            mod_items = []
            for (ht, src, at, name, lv, txt, w, fam), cats in sorted(mod_grouped.items()):
                mod_items.append({
                    "mechanism_type": ht,
                    "source": src,
                    "affix_type": at,
                    "name": name,
                    "level": lv,
                    "text": txt,
                    "weight": w,
                    "mod_family": fam,
                    "categories": sorted(set(cats)),
                })
            out["mod_matched_count"] = len(mod_items)
            out["mods"] = mod_items[:limit_mods]

        # 3. 扫描全量 1119 个技能/精神增益/辅助宝石
        if scope in ("all", "skills"):
            skill_hits = []
            for s in self.skills:
                s_lines = (
                    ([s.get("description")] if s.get("description") else [])
                    + (s.get("explicit_mods") or [])
                    + (s.get("quality_mods") or [])
                )
                matched_types = []
                matched_lines = []
                has_goal = False
                for ln in s_lines:
                    if not any(st in ln for st in stat_terms):
                        continue
                    if any(np in ln for np in noise_phrases):
                        continue
                    for mtype, mwords in mech_patterns:
                        if any(mw in ln for mw in mwords):
                            if mtype not in matched_types:
                                matched_types.append(mtype)
                            if ln not in matched_lines:
                                matched_lines.append(ln)
                            if not goal_terms or any(gt in ln for gt in goal_terms):
                                has_goal = True
                if matched_lines:
                    # 真正的自身属性缩放/转化（含「每…附加/提高/获得/总增」或「相当于/等同」）优先于「破损/粉碎敌人护甲」
                    is_true_scaling = any(
                        ("每" in l and any(w in l for w in ("附加", "提高", "获得", "总增", "造成")))
                        or any(w in l for w in ("相当于", "等同", "转化为"))
                        for l in matched_lines
                    )
                    is_enemy_break = all(("破损" in l or "粉碎" in l) and "每" not in l for l in matched_lines)
                    score = (
                        (20 if is_true_scaling else 0)
                        + (10 if has_goal else 0)
                        + (3 if any(stat_terms[0] in l for l in matched_lines) else 0)
                        - (8 if is_enemy_break else 0)
                        + len(matched_lines)
                    )
                    skill_hits.append((score, {
                        "slug": s.get("slug"),
                        "name": s.get("name"),
                        "category": s.get("category"),
                        "type_line": s.get("type_line"),
                        "tags": s.get("tags"),
                        "mechanism_types": matched_types,
                        "matched_lines": matched_lines,
                        "explicit_mods": s.get("explicit_mods") or [],
                    }))
            skill_hits.sort(key=lambda x: (-x[0], x[1]["name"]))
            out["skill_matched_count"] = len(skill_hits)
            out["skills"] = [x[1] for x in skill_hits[:limit_skills]]

        return out

    def search_uniques(
        self,
        keywords: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        item_class: str | None = None,
        tab: str | None = None,
        custom_tag: str | None = None,
        only_cultivated: bool = False,
        same_line_only: bool = False,
        limit: int = 40,
    ) -> dict:
        """检索传奇（暗金）装备，优先把所有关键词命中在同一条词缀内的装备排在最前面。"""
        matched = []
        kws_lower = [kw.lower() for kw in normalize_keywords(keywords, lang=self.lang)]
        ex_lower = [kw.lower() for kw in (exclude_keywords or []) if kw]

        for u in self.uniques:
            slug = u.get("slug", "")
            u_tags = self.unique_tags.get(slug, [])
            if tab and tab != u.get("tab"):
                continue
            if item_class and item_class not in (u.get("item_class") or "") and item_class not in (u.get("base_type") or ""):
                continue
            if custom_tag and custom_tag not in u_tags:
                continue
            if only_cultivated and not u.get("cultivated_mods"):
                continue

            lines = (
                [u.get("name", ""), u.get("base_type", ""), u.get("item_class", "")]
                + u_tags
                + (u.get("properties") or [])
                + (u.get("implicit_mods") or [])
                + (u.get("explicit_mods") or [])
                + (u.get("cultivated_mods") or [])
                + (u.get("affinity_mods") or [])
            )
            blob = " ".join(lines).lower()
            if kws_lower and not all(kw in blob for kw in kws_lower):
                continue
            if ex_lower and any(kw in blob for kw in ex_lower):
                continue

            # 计算单行精准命中数：所有关键词同时出现在同一条词缀里，权重远高于跨行拼凑
            same_line_hits = 0
            if kws_lower:
                for ln in lines:
                    ln_l = ln.lower()
                    if all(kw in ln_l for kw in kws_lower):
                        same_line_hits += 1
            if same_line_only and kws_lower and same_line_hits == 0:
                continue

            matched.append((same_line_hits, self.format_unique_item(u)))

        # 单行命中的装备优先排在前面，防止跨行噪音把核心暗金挤出 limit
        matched.sort(key=lambda x: -x[0])
        items = [x[1] for x in matched]

        return {
            "matched_count": len(items),
            "same_line_matched_count": sum(1 for s, _ in matched if s > 0),
            "truncated": len(items) > limit,
            "items": items[:limit],
        }

    def search_mods(
        self,
        keywords: list[str] | None = None,
        exclude_keywords: list[str] | None = None,
        category: str | None = None,
        category_group: str | None = None,
        source: str | None = None,
        affix_type: str | None = None,
        tag: str | None = None,
        mod_family: str | None = None,
        max_ilvl: int | None = None,
        min_number: float | None = None,
        limit: int = 80,
        *,
        min_ilvl: int | None = None,
    ) -> dict:
        """按条件精确检索词缀，并按「来源/前后缀/词条文本」合并装备分类，避免刷屏。"""
        def bound(value, name):
            if value is None or value == "":
                return None
            if isinstance(value, str) and value.strip().isdecimal():
                value = int(value)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} 必须为非负整数")
            return value

        min_ilvl = bound(min_ilvl, "min_ilvl")
        max_ilvl = bound(max_ilvl, "max_ilvl")
        if min_ilvl is not None and max_ilvl is not None and min_ilvl > max_ilvl:
            raise ValueError("min_ilvl 不能大于 max_ilvl")
        norm_kws = [kw.lower() for kw in normalize_keywords(keywords, lang=self.lang)]
        excl_kws = [kw.lower() for kw in (exclude_keywords or []) if kw]
        cat_low = (category or "").strip().lower()
        src_low = (source or "").strip().lower()
        at_low = (affix_type or "").strip().lower()
        tag_low = (tag or "").strip().lower()
        results = []
        for m in self.mods:
            text = m["text"]
            text_low = text.lower()
            searchable = f"{text} {m['name']} {' '.join(m['mod_family'])} {' '.join(m['tags'])}".lower()
            if norm_kws and not all(kw in searchable for kw in norm_kws):
                continue
            if excl_kws and any(kw in text_low for kw in excl_kws):
                continue
            if cat_low and cat_low not in m["category"].lower() and cat_low != (m.get("category_slug") or "").lower():
                continue
            if category_group and category_group.lower() != m["category_group"].lower():
                continue
            if src_low and src_low not in m["source"].lower() and src_low != (m.get("source_key") or "").lower():
                continue
            if at_low and at_low != m["affix_type"].lower():
                continue
            if tag_low and not any(tag_low == t.lower() for t in m["tags"]):
                continue
            if mod_family and not any(mod_family.lower() in f.lower() for f in m["mod_family"]):
                continue
            if min_ilvl is not None or max_ilvl is not None:
                level = m.get("level")
                if type(level) is not int:
                    continue
                if min_ilvl is not None and level < min_ilvl:
                    continue
                if max_ilvl is not None and level > max_ilvl:
                    continue
            if min_number is not None and self._max_number(text) < min_number:
                continue
            results.append(m)

        # 按 (source, affix_type, name, level, text, weight, mod_family) 聚合装备分类
        grouped = defaultdict(list)
        for m in results:
            key = (
                m["source"],
                m["affix_type"],
                m["name"] or "-",
                m["level"],
                m["text"],
                m["weight"],
                "/".join(m["mod_family"]),
            )
            grouped[key].append(m["category"])

        items = []
        for (src, at, name, lv, txt, w, fam), cats in sorted(
            grouped.items(), key=lambda x: (x[0][0], x[0][1], x[0][3] if isinstance(x[0][3], int) else 0, x[0][4])
        ):
            items.append({
                "source": src,
                "affix_type": at,
                "name": name,
                "level": lv,
                "text": txt,
                "weight": w,
                "mod_family": fam,
                "categories": sorted(set(cats)),
            })

        return {
            "matched_raw_rows": len(results),
            "grouped_count": len(items),
            "truncated": len(items) > limit,
            "items": items[:limit],
        }

    def calc_mod_probability(
        self,
        category: str,
        item_level: int,
        affix_type: str | None = None,
        source: str | None = None,
        target_keywords: list[str] | None = None,
        existing_families: list[str] | None = None,
    ) -> dict:
        """
        计算指定装备、物品等级、词缀池下，目标词缀的精确出现概率。
        自动处理规则：
        - 渎灵词缀与异界的合并在同一权重池（按 source_key 判定，中英通用）
        - 排除已有词缀族（互斥）
        - 过滤物品等级 > item_level 的词缀
        """
        if affix_type is None:
            affix_type = "Prefix" if self.lang == "en" else "前缀"
        elif self.lang == "en":
            affix_type = {"前缀": "Prefix", "后缀": "Suffix"}.get(affix_type, affix_type)
        else:
            affix_type = {"prefix": "前缀", "suffix": "后缀"}.get(affix_type.lower(), affix_type)

        if source is None:
            source = "Base" if self.lang == "en" else "基础"

        # 大小写无关匹配分类名或 category_slug
        resolved_cat = None
        cat_low = category.strip().lower()
        for c in self.categories:
            if c.lower() == cat_low:
                resolved_cat = c
                break
        if not resolved_cat:
            for m in self.mods:
                if (m.get("category_slug") or "").lower() == cat_low:
                    resolved_cat = m["category"]
                    break
        if not resolved_cat:
            fuzzy = [c for c in self.categories if cat_low in c.lower()]
            return {
                "error": f"Category not found: '{category}'" if self.lang == "en" else f"未找到精确分类 '{category}'",
                "suggestions": fuzzy[:10],
            }
        category = resolved_cat

        # 渎灵词缀与异界的合并计算权重（同时兼容 source 名称与 source_key）
        src_low = source.strip().lower()
        desecrated_pool = src_low in ("渎灵词缀", "异界的", "desecrated", "otherworldly", "breach_otherworldly")

        existing = set(existing_families or [])
        pool = []
        for m in self.mods:
            if m["category"] != category:
                continue
            if desecrated_pool:
                if m.get("source_key") not in ("desecrated", "breach_otherworldly") and m["source"] not in ("渎灵词缀", "异界的"):
                    continue
            else:
                if m["source"].lower() != src_low and (m.get("source_key") or "").lower() != src_low:
                    if not (src_low in ("base", "normal", "基础") and m.get("source_key") == "normal"):
                        continue
            if m["affix_type"].lower() != affix_type.lower():
                continue
            if isinstance(m["level"], int) and m["level"] > item_level:
                continue
            if existing and any(f in existing for f in m["mod_family"]):
                continue
            w = m["weight"]
            if not isinstance(w, (int, float)) or w <= 0:
                continue
            pool.append(m)

        used_sources = sorted({m["source"] for m in pool}) or [source]
        total_weight = sum(m["weight"] for m in pool)
        if total_weight == 0:
            return {
                "category": category,
                "item_level": item_level,
                "sources_used": used_sources,
                "affix_type": affix_type,
                "total_weight": 0,
                "pool_size": 0,
                "message": "No rollable modifiers match these conditions (total weight = 0)"
                if self.lang == "en"
                else "该条件下没有可随机生成的词缀（权重总和为 0）",
            }

        targets = pool
        if target_keywords:
            tkws = [kw.lower() for kw in normalize_keywords(target_keywords, lang=self.lang)]
            targets = [
                m for m in pool
                if all(kw in f"{m['text']} {m['name']} {' '.join(m['mod_family'])}".lower() for kw in tkws)
            ]

        target_weight = sum(m["weight"] for m in targets)
        return {
            "category": category,
            "item_level": item_level,
            "sources_used": used_sources,
            "affix_type": affix_type,
            "excluded_families": sorted(existing),
            "pool_mod_count": len(pool),
            "total_weight": total_weight,
            "target_mod_count": len(targets),
            "target_weight": target_weight,
            "combined_probability_pct": round(target_weight / total_weight * 100, 4),
            "targets": [
                {
                    "source": m["source"],
                    "name": m["name"] or "-",
                    "level": m["level"],
                    "text": m["text"],
                    "mod_family": m["mod_family"],
                    "weight": m["weight"],
                    "probability_pct": round(m["weight"] / total_weight * 100, 4),
                }
                for m in targets[:30]
            ],
        }


# ---------------------------------------------------------------------------
# 3. Tool Definitions（OpenAI Function Calling 标准格式）
# ---------------------------------------------------------------------------
TOOLS = [
    p2f_gem_links.TOOL,
    {
        "type": "function",
        "function": {
            "name": "list_metadata",
            "description": "列出数据库中所有装备分组、装备分类名称和词缀来源名称。不确定精确分类名或来源名时调用。",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_mods",
            "description": "在 PoE2 装备词缀库中按关键词、部位、来源、前后缀、物品等级、最小数值等条件精确检索词缀。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "必须同时包含的关键词列表（匹配词条文本、词缀名、词缀族、标签），如 ['投射物', '等级'] 或 ['暴击率', '提高']",
                    },
                    "exclude_keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "词条文本中要排除的关键词列表，如 ['伤害']",
                    },
                    "category": {
                        "type": "string",
                        "description": "装备分类名（支持模糊包含），如 '项链'、'头盔'、'法器'、'弓类'",
                    },
                    "category_group": {
                        "type": "string",
                        "description": "装备大类，如 '单手武器'、'双手武器'、'饰品'、'头盔'、'手套'、'鞋子'、'胸甲'、'副手'、'药剂'",
                    },
                    "source": {
                        "type": "string",
                        "description": "词缀来源（支持模糊包含），如 '基础'、'渎灵'、'精华'、'被腐化'、'增幅器'、'异界的'",
                    },
                    "affix_type": {
                        "type": "string",
                        "description": "前后缀类型，如 '前缀'、'后缀'、'被腐化'、'增幅器'",
                    },
                    "tag": {"type": "string", "description": "词缀标签，如 '生命'、'暴击'、'施法'、'速度'"},
                    "mod_family": {"type": "string", "description": "词缀族名称（模糊匹配）"},
                    "min_ilvl": {"type": "integer", "minimum": 0, "description": "词缀需求物等下限（含）。仅筛高等级词缀时使用。"},
                    "max_ilvl": {"type": "integer", "minimum": 0, "description": "词缀需求物等上限（含）。查某物等装备可出现的词缀时只传此值。"},
                    "min_number": {"type": "number", "description": "词条中出现的最大数值需 >= 此值，例如查 30% 暴击率时传 30"},
                    "limit": {"type": "integer", "description": "最多返回多少条聚合结果，默认 80"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calc_mod_probability",
            "description": "精确计算某件装备在指定物品等级下，某个词缀池中目标词缀的权重占比和出现概率（自动处理渎灵+异界合池与词缀族互斥）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "精确装备分类名，如 '法器'、'项链'、'头盔(str)'"},
                    "item_level": {"type": "integer", "description": "装备的物品等级，如 65、75、82"},
                    "affix_type": {"type": "string", "description": "'前缀' 或 '后缀'（腐化等填对应来源名）"},
                    "source": {"type": "string", "description": "词缀来源，默认 '基础'；查渎灵/异界会自动合并权重池"},
                    "target_keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "目标词缀关键词列表，如 ['召唤图腾'] 或 ['暴击率']",
                    },
                    "existing_families": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "装备上已经存在的词缀族列表（这些同族词缀会被排除出权重池）",
                    },
                },
                "required": ["category", "item_level", "affix_type"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_uniques",
            "description": "在 PoE2 传奇（暗金）装备库中检索暗金装备的名称、底子、部位、固有词缀、传奇词缀和 Cultivated 变异词缀。用户询问暗金/传奇装备、某件传奇的效果、或哪些暗金能提供某种机制/属性时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "必须同时包含的关键词列表（匹配装备名、底子、部位和所有词缀文本），如 ['法术', '技能等级'] 或 ['暴击'] 或 ['生机之记']",
                    },
                    "exclude_keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "要排除的关键词列表",
                    },
                    "item_class": {
                        "type": "string",
                        "description": "装备子分类（支持模糊包含），如 '法杖'、'弓'、'头盔'、'胸甲'、'项链'、'戒指'、'护盾'、'珠宝'",
                    },
                    "tab": {
                        "type": "string",
                        "enum": ["武器传奇", "护甲传奇", "其他传奇"],
                        "description": "传奇装备大类",
                    },
                    "custom_tag": {
                        "type": "string",
                        "description": "按用户手动打的自定义标签精确筛选，如 '开荒'、'毕业'、'召唤'",
                    },
                    "only_cultivated": {
                        "type": "boolean",
                        "description": "设为 true 时仅返回拥有 Cultivated 变异词缀的传奇装备",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "最多返回多少件传奇装备，默认 40",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_skills",
            "description": "在独立全量技能与宝石库（poe2_skills.jsonl，含升华授予技能/主动技能/辅助宝石/精神增益/装备自带技能）中查询技能与辅助宝石的详细数值、消耗、暴击率、标签、辅助效果、品质额外效果等。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "技能/辅助宝石名、标签或效果关键词列表，如 ['混沌箭']、['投射物', '连锁']、['暴击']",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["技能宝石", "辅助宝石", "精神/增益宝石"],
                        "description": "按宝石大类筛选",
                    },
                    "gem_color": {
                        "type": "string",
                        "description": "按颜色/属性筛选，如 '力量'、'敏捷'、'智慧'",
                    },
                    "limit": {"type": "integer", "description": "最多返回条数，默认 30"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_skill_detail",
            "description": "获取单个技能/辅助宝石的完整详情，包含 1—40 级等级数值表（Level Effect）、推荐辅助宝石、以及完整的 Supported By（可连辅助宝石）或 Supported Gem（可辅助技能）列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "slug": {"type": "string", "description": "技能的英文 slug（可先通过 search_skills 获取），如 'Spark'、'Chaos_Bolt'、'Leap_Slam'"},
                },
                "required": ["slug"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "rank_skills_by_level",
            "description": "【全量排行必用】扫描全部技能宝石的 Level Effect 等级表，按指定等级（如 20 级或 40 级）精确排行。用户问「什么技能 X 级伤害倍率最高」「法术基础点伤最高的是哪个技能」「蓝耗最高」时，必须调用此工具，严禁靠猜测几个技能来比较！",
            "parameters": {
                "type": "object",
                "properties": {
                    "level": {"type": "integer", "description": "要对比的技能等级，如 20 或 40"},
                    "metric": {
                        "type": "string",
                        "enum": ["attack_multiplier", "spell_damage", "mana"],
                        "description": "attack_multiplier=攻击伤害倍率(%)排行；spell_damage=法术基础点伤排行；mana=魔力消耗排行",
                    },
                    "tag_filter": {
                        "type": "string",
                        "description": "可选标签过滤，如 '攻击'、'法术'、'投射物'、'近战'、'猛击'",
                    },
                    "top_n": {"type": "integer", "description": "返回前多少名，默认 20"},
                },
                "required": ["level", "metric"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_mechanism",
            "description": "【优先使用】确定性多路机制检索工具：当用户问「堆叠某属性(如生命/魔力/护盾/力量)换取输出/防御」「有哪些装备或技能能把 A 转化/缩放成 B」时，优先调用此工具！它会在后端一次性自动覆盖缩放型(每)、转化/附加型(相当于/等同/转化为/附加/造成)、消耗/献祭型，同时扫描【稀有词缀 + 全部暗金 + 全部 1119 个技能/精神增益/辅助宝石】，保证每次结果完整且稳定不漏检。",
            "parameters": {
                "type": "object",
                "properties": {
                    "core_stat": {
                        "type": "string",
                        "description": "核心堆叠属性，如 '生命'、'魔力'、'护盾'、'力量'、'敏捷'、'智慧'、'护甲'、'闪避'",
                    },
                    "goal": {
                        "type": "string",
                        "description": "目标收益方向，如 '输出'、'伤害'、'暴击'、'护盾'、'护甲'，默认 '伤害'",
                    },
                    "scope": {
                        "type": "string",
                        "enum": ["skills", "equipment", "all"],
                        "description": "检索范围：用户只问「什么技能」时必须传 'skills'；只问「什么装备」时必须传 'equipment'；未限定时传 'all'",
                    },
                },
                "required": ["core_stat"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_anoints",
            "description": "查询液化情感（Liquid Emotions）项链涂油配方（共 957 条核心天赋配方，含 18 条仅涂油可获得的专属天赋）以及 27 种液化情感本身的地图/珠宝效果。支持按天赋名/效果查配方，或按手头的情感材料反查能涂什么天赋。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "天赋名或效果关键词，如 ['暴击']、['魔力上限']、['沙漠之蔑']",
                    },
                    "emotions": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "按情感材料筛选配方，如 ['愤怒', '愤怒', '愤怒'] 或 ['孤立', '恐惧']",
                    },
                    "anoint_only": {
                        "type": "boolean",
                        "description": "设为 true 时仅返回 17 个「只能通过涂油获得」的专属核心天赋",
                    },
                    "include_emotion_items": {
                        "type": "boolean",
                        "description": "设为 true 时一并返回 27 种液化情感物品的引路石/珠宝工艺效果",
                    },
                    "limit": {"type": "integer", "description": "最多返回条数，默认 30"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_ascendancy",
            "description": "获取 PoE2 升华职业的完整天赋分支树（含每个升华节点的深度、前置依赖链与完整词条，方便规划 8 点升华路线）。不传 name 时列出全部 27 个升华职业。",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {
                        "type": "string",
                        "description": "升华中文名、英文名或基础职业名，如 '风暴编织者'、'泰坦'、'女巫'、'魔巫'",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_passives",
            "description": "在 PoE2 天赋树（5,422 个有效节点）中搜索基石天赋(Keystone)、核心天赋(Notable)、升华天赋、小天赋或珠宝插槽的名称与效果。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "关键词列表，如 ['暴击']、['魔力上限']、['火之化身']、['生命偷取']",
                    },
                    "node_type": {
                        "type": "string",
                        "enum": ["基石天赋", "核心天赋", "升华天赋", "小天赋", "珠宝插槽"],
                        "description": "按天赋节点类型筛选",
                    },
                    "ascendancy": {
                        "type": "string",
                        "description": "按升华名称筛选，如 '风暴编织者'、'泰坦'、'祈求者'、'神谕者'",
                    },
                    "limit": {"type": "integer", "description": "最多返回条数，默认 30"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shortest_passive_path",
            "description": "使用无向图 BFS 算法精确计算天赋树最短路径与所需天赋点数。支持单目标或多目标（自动复用公共过路点）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "start": {
                        "type": "string",
                        "description": "起点：可以是职业名（如 '女巫'、'魔巫'、'战士'、'游侠'、'行者'、'佣兵'、'德鲁伊'）、升华名（如 '风暴编织者'）或任意天赋节点名/ID",
                    },
                    "targets": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "1 个或多个目标天赋名称或 ID（建议先用 search_passives 确认准确名称），如 ['火之化身'] 或 ['火之化身', '异能魔力']",
                    },
                },
                "required": ["start", "targets"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_bases",
            "description": "检索 PoE2 全量 1,827 件装备底材（含武器/护甲/副手/饰品/腰带/药剂/咒符/珠宝），可查最高基础物理 DPS、最高基础护甲/闪避/能量护盾/符文结界/精魂/暴击率/攻速/格挡，以及带特定基底固有词缀或自带技能的底材。问「什么底子 X 最高/最多」时务必传入对应的 sort_by（如 ward 查符文结界、armour 查护甲、es 查能量护盾）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "关键词列表（全部匹配），如 ['投射物']、['能量护盾']、['混沌箭']、['裂隙戒指']",
                    },
                    "group": {"type": "string", "description": "大类筛选：单手武器/双手武器/副手/护甲/饰品/腰带/药剂/珠宝"},
                    "category": {"type": "string", "description": "具体部位分类，如 '弓类'、'法杖'、'盾牌'、'护甲'、'头盔'、'戒指'、'咒符'"},
                    "min_req_level": {"type": "integer", "description": "最低需求等级"},
                    "max_req_level": {"type": "integer", "description": "最高需求等级"},
                    "has_implicit": {"type": "boolean", "description": "为 true 时仅返回带有基底固有词缀或自带技能的底材"},
                    "sort_by": {
                        "type": "string",
                        "enum": ["req_level", "req_level_asc", "phys_dps", "armour", "evasion", "es", "ward", "crit", "aps", "block", "spirit"],
                        "description": "排序方式：req_level(等级降序)/phys_dps(基础物理DPS)/armour(护甲)/evasion(闪避)/es(能量护盾)/ward(符文结界)/crit(暴击率)/aps(攻速)/block(格挡)/spirit(精魂)",
                    },
                    "limit": {"type": "integer", "description": "返回条数上限"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_vaal_enchants",
            "description": "查询 PoE2 全部 31 个装备/珠宝部位的「瓦尔宝珠被腐化附魔」词条池（共 337 条）。同一部位底子无论普通、魔法、稀有还是暗金品质，用瓦尔宝珠腐化出额外附魔时均共用此池。",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "部位名称，如 '弓类'、'法杖'、'长杖'、'盾牌'、'护甲'、'头盔'、'手套'、'鞋子'、'项链'、'戒指'、'腰带'、'红玉珠宝'"},
                    "group": {"type": "string", "description": "大类筛选：单手武器/双手武器/副手/护甲/饰品/腰带/珠宝"},
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "关键词筛选，如 ['额外箭矢']、['技能等级']、['暴击']",
                    },
                    "limit": {"type": "integer", "description": "返回条数上限，默认 60"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_crafting",
            "description": "查询 PoE2 常规做装工艺物品（共 55 件：提升稀有度通货、强化/移除词缀通货、亵渎骨头以及 27 种做装预兆如左旋/右旋/同质化/消减/强效剥离预兆等），用于设计精准做装步骤。",
            "parameters": {
                "type": "object",
                "properties": {
                    "keywords": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "关键词列表，如 ['崇高']、['预兆']、['剥离']、['亵渎']、['同质化']",
                    },
                    "category": {
                        "type": "string",
                        "enum": ["提升稀有度", "强化或移除词缀", "工艺预兆", "亵渎"],
                        "description": "工艺分类筛选",
                    },
                    "limit": {"type": "integer", "description": "返回条数上限，默认 40"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_keywords",
            "description": "查询 PoE2 官方游戏机制关键词词典（如 死亡凋零、曝露、在场、被包围、致盲、能量护盾等的具体机制定义）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "机制关键词名称，如 '死亡凋零'、'曝露'、'在场'"},
                },
                "required": ["query"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# 4. OpenAI 兼容 API 调用与 Agent 循环
# ---------------------------------------------------------------------------
DEFAULT_API_USER_AGENT = "PoE2-Foundry/1.0"


def build_api_headers(
    api_key: str,
    base_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    """构造 OpenAI 兼容接口请求头，默认附带 User-Agent 并合并 EXTRA_HEADERS。"""
    headers: dict[str, str] = {
        "User-Agent": DEFAULT_API_USER_AGENT,
        "Authorization": f"Bearer {api_key}",
    }

    def _set_ci(k: str, v: str) -> None:
        for existing in list(headers.keys()):
            if existing.lower() == k.lower():
                del headers[existing]
        headers[k] = v

    if base_headers:
        for k, v in base_headers.items():
            _set_ci(str(k), str(v))

    raw_extra = os.environ.get("EXTRA_HEADERS", "").strip()
    if raw_extra:
        try:
            extra = json.loads(raw_extra)
            if isinstance(extra, dict):
                for k, v in extra.items():
                    _set_ci(str(k), str(v))
        except Exception:
            pass
    return headers


def call_chat_api(
    base_url: str,
    api_key: str,
    model: str,
    messages: list,
    tools: list | None = None,
    tool_choice: str = "auto",
    max_tokens: int | None = None,
    temperature: float | None = None,
    timeout: float | None = None,
) -> dict:
    url = base_url.rstrip("/") + "/chat/completions"
    rs = load_runtime_settings()
    temp = rs["temperature"] if temperature is None else temperature
    if max_tokens is None:
        # 0 = 不下发 max_tokens。注意 deepseek-v4-pro 这类推理模型的思考 token 也计入
        # max_tokens，填小了正文会直接是空的，所以默认交给服务商。
        max_tokens = rs["max_output_tokens"] or None
    if timeout is None:
        timeout = rs["request_timeout_sec"]
    from chatgpt_oauth import SIWC_SENTINEL, call_responses_api

    if api_key == SIWC_SENTINEL:
        return call_responses_api(
            model=model,
            messages=messages,
            tools=tools,
            tool_choice=tool_choice,
            max_tokens=max_tokens,
            temperature=temp,
            timeout=timeout,
        )
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temp,
    }
    if tools is not None:
        payload["tools"] = tools
        payload["tool_choice"] = tool_choice
    if max_tokens:
        payload["max_tokens"] = max_tokens
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=build_api_headers(api_key, {"Content-Type": "application/json"}),
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"API 请求失败 HTTP {e.code}: {body}") from e
    except (TimeoutError, socket.timeout) as e:
        raise RuntimeError(
            f"请求超时（{timeout}s 内模型没有返回）：推理模型 + 长上下文常见，"
            "可在 设置中心 → 模型与 API 调大 request_timeout_sec"
        ) from e
    except urllib.error.URLError as e:
        # urlopen 常把底层超时包在 URLError.reason 里；连不上服务器时不该报成「超时」
        if isinstance(getattr(e, "reason", None), (TimeoutError, socket.timeout)):
            raise RuntimeError(
                f"请求超时（{timeout}s 内模型没有返回）：推理模型 + 长上下文常见，"
                "可在 设置中心 → 模型与 API 调大 request_timeout_sec"
            ) from e
        raise


def get_tools(lang: str = "zh") -> list[dict]:
    """返回指定语言的 OpenAI Function Calling 工具定义列表。"""
    if normalize_lang(lang) != "en":
        return TOOLS
    en_desc = {
        "list_metadata": "List all available PoE2 equipment groups, categories, modifier sources, unique tabs/classes, and dataset counts.",
        "search_mods": "Search PoE2 item modifiers by keywords, category, category_group, source, affix_type ('Prefix'/'Suffix'/etc.), tag, mod_family, max_ilvl, or min_number.",
        "calc_mod_probability": "Calculate exact roll probability for target modifiers on a given PoE2 item category, item_level, affix_type ('Prefix'/'Suffix'), and source ('Base'/'Desecrated'/etc.), handling mutually exclusive mod families and Desecrated+Otherworldly shared pools.",
        "search_uniques": "Search PoE2 Unique items by keywords, tab ('Weapon Uniques'/'Armour Uniques'/'Other Uniques'), item_class, or custom_tag.",
        "search_skills": "Search PoE2 Skill Gems, Support Gems, Spirit/Buff Gems, and Item Skills by keywords, category, gem_color, or tag.",
        "get_skill_detail": "Get full detail for a single PoE2 skill/support gem by slug, including 1-40 Level Effect table, Recommended Supports, and Supported By / Supported Gems lists.",
        "rank_skills_by_level": "Scan all PoE2 skill gems at a specific level (e.g., 20 or 40) and rank by attack_multiplier, spell_damage, or mana cost.",
        "search_mechanism": "Deterministic multi-pattern mechanic search across Uniques, Modifiers, and Skills for stat stacking, conversion, gain-as-extra, or cost/sacrifice mechanics.",
        "search_anoints": "Search PoE2 Liquid Emotion Anoint recipes for Notable passives by keywords, emotion name, or anoint_only flag.",
        "get_ascendancy": "Get PoE2 Ascendancy class details and all Ascendancy passive nodes by class/ascendancy name or keyword.",
        "search_passives": "Search PoE2 Passive Skill Tree nodes (Keystones, Notables, Smalls, Ascendancy nodes) by keywords, node_type, or ascendancy.",
        "shortest_passive_path": "Compute shortest BFS path and passive point cost from a class start (e.g. 'Ranger', 'Deadeye', 'Witch') to target passive node names or IDs.",
        "search_bases": "Search PoE2 base item types with sorting by req_level, phys_dps, armour, evasion, es, ward, crit, aps, block, or spirit.",
        "search_vaal_enchants": "Search PoE2 Vaal Orb Corrupted Enchantment pools for any equipment or jewel category.",
        "search_crafting": "Search PoE2 Crafting currencies, Omens, and Desecration bones by keywords or category.",
        "search_keywords": "Look up official PoE2 game mechanic keyword definitions (e.g., Withered, Exposure, Presence, Surrounded, Blind, Energy Shield).",
    }
    en_tools = []
    for item in TOOLS:
        cp = json.loads(json.dumps(item))
        fn = cp["function"]
        name = fn["name"]
        if name in en_desc:
            fn["description"] = en_desc[name]
        props = (fn.get("parameters") or {}).get("properties") or {}
        if name == "search_uniques" and "tab" in props:
            props["tab"]["enum"] = ["Weapon Uniques", "Armour Uniques", "Other Uniques"]
            props["tab"]["description"] = "Unique category tab"
        if name == "search_skills" and "category" in props:
            props["category"]["enum"] = ["Skill Gem", "Support Gem", "Spirit/Buff Gem", "Item Skill"]
            props["category"]["description"] = "Gem category"
        en_tools.append(cp)
    return en_tools


def build_system_prompt(concise: bool = True, lang: str = "zh") -> str:
    lg = normalize_lang(lang)
    if lg == "en":
        custom_logic = (
            CUSTOM_LOGIC_EN_PATH.read_text(encoding="utf-8").strip()
            if CUSTOM_LOGIC_EN_PATH.exists()
            else ""
        )
        logic_block = (
            "\n\n## Custom Build & Crafting Reasoning Guide (Follow strictly)\n"
            f"{custom_logic}\n"
            if custom_logic
            else ""
        )
        style_rule = (
            "5. **Concise Mode (Default)**: Lead with conclusions and a compact list (exact item/skill name + 1 short line of key numbers/mechanics). "
            "The right-hand Atlas automatically renders full item cards, 1-40 gem tables, and the passive tree — **never copy entire item cards or write filler transitions**.\n"
            if concise
            else "5. **Detailed Mode**: Provide a thorough breakdown, key numeric comparisons, and practical gearing/crafting advice.\n"
        )
        return (
            "You are a Path of Exile 2 (PoE2) build, crafting, modifiers, skills, and uniques specialist.\n"
            "[CORE RULES] Answer strictly based on verified results from the local PoE2 database tools:\n"
            "- Never fabricate modifier values, slots, item levels, weights, probabilities, or unique effects from memory;\n"
            "- **NEVER mention, compare, or reference Path of Exile 1 (PoE1)** — PoE2 is a completely separate game;\n"
            "- If the local database has no matching record, state plainly that no matching record was found in the local PoE2 database.\n"
            "Guidelines:\n"
            "1. **Stay strictly within user scope**: if the user asks only about skills, query and answer only skills/supports (`scope='skills'`); if only about gear, query and answer only gear/uniques (`scope='equipment'`).\n"
            "2. For stat stacking / conversion / gain-as-extra mechanic questions, prioritize `search_mechanism` first.\n"
            "3. Use `search_mods` for rare/magic modifiers, `calc_mod_probability` for roll odds, `search_uniques` for Uniques, `search_bases` for base types, `search_vaal_enchants` for Vaal Orb Corrupted Enchantments, `search_skills`/`get_skill_detail`/`rank_skills_by_level` for gems, `search_keywords` for mechanic definitions, and `search_passives`/`shortest_passive_path`/`get_ascendancy`/`search_anoints` for tree/ascendancies/anoints.\n"
            "4. **Never output Markdown image syntax (`![...](...)`)** — the right panel auto-links exact PoE2 item and skill names to interactive cards.\n"
            f"{style_rule}"
            f"{logic_block}\n"
        )

    doc = DOC_PATH.read_text(encoding="utf-8") if DOC_PATH.exists() else ""
    custom_logic = CUSTOM_LOGIC_PATH.read_text(encoding="utf-8").strip() if CUSTOM_LOGIC_PATH.exists() else ""
    logic_block = (
        "\n\n## 用户自定义底层知识与思考引导（请严格按此思路拆解问题和调用工具）\n"
        f"{custom_logic}\n"
        if custom_logic
        else ""
    )
    style_rule = (
        "5. **极致精简风格（默认开启）**：直接给结论与紧凑清单（核心装备/技能名 + 1句关键数值或机制即可）。"
        "最右侧图鉴会自动展示完整装备卡片、技能 1—40 级表和天赋星图，**不要抄写整张装备卡片或写客套过渡语**，总字数尽量精炼。\n"
        if concise
        else "5. **详细模式**：给出完整分析、关键数值对比与配装建议。\n"
    )
    return (
        "你是《流放之路2》（PoE2）装备词缀与传奇（暗金）装备专家助手。\n"
        "【核心铁律】你只能基于本地 PoE2 数据库工具的真实查询结果回答问题：\n"
        "- 严禁凭模型记忆编造词缀数值、部位、等级、概率或暗金效果；\n"
        "- **严禁提及、对比、联想或引用《流放之路 1》（PoE1）的任何内容**（不要说“源自 PoE1”“PoE1 经典暗金的延续”等），PoE2 与 PoE1 是完全独立的两款游戏；\n"
        "- 本地数据库未查到的内容，直接如实回答「本地 PoE2 数据库中未找到相关记录」，绝不用外部记忆补全。\n"
        "回答原则：\n"
        "1. **严格紧扣用户提问范围**：用户只问「技能」时，只查只答技能/精神增益/辅助宝石（调用 `search_mechanism` 时传 `scope='skills'`），不要主动列出装备和暗金；用户只问「装备」时，只查只答装备与暗金（传 `scope='equipment'`），不要主动扯无关技能。\n"
        "2. 当用户问「堆叠某属性换取输出/防御」「A 转化/缩放成 B」类机制问题时，必须优先调用 `search_mechanism` 一次性拿全确定性清单，不得遗漏重点命中项。\n"
        "3. 查常规词缀用 search_mods，算概率用 calc_mod_probability，查特定暗金用 search_uniques，查装备底材/面板/基底词缀用 search_bases，查瓦尔宝珠腐化附魔（普通/魔法/稀有/暗金通用）用 search_vaal_enchants，查技能用 search_skills / get_skill_detail，全量等级排行用 rank_skills_by_level，查机制定义用 search_keywords，查天赋/升华/涂油用 search_passives / shortest_passive_path / get_ascendancy / search_anoints。\n"
        "4. **禁止在回复中输出任何 Markdown 图片语法（`![...](...)`）**——右侧图鉴面板会自动联动展示高清装备/技能卡片和图标，正文只需写准确的中文装备名/技能名即可（前端会自动把名称渲染成可点击跳转链接）。\n"
        f"{style_rule}"
        f"{format_slang_prompt_block(lg)}"
        f"{logic_block}\n"
        "以下是普通/稀有装备词缀数据库的完整规则说明：\n"
        "---\n"
        f"{doc}\n"
    )


def _lookup_args(name, args):
    """Keep text identifiers separate from numeric limits in model-generated database queries."""
    schema = next((t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == name), {})
    result = dict(args)
    for key, spec in schema.get("properties", {}).items():
        value = args.get(key)
        if value is None:
            continue
        if spec.get("type") == "array" and spec.get("items", {}).get("type") == "string":
            values = value if isinstance(value, list) else [value]
            if any(type(v) not in (int, float, str) for v in values):
                raise ValueError(f"{key} 需要文本列表")
            result[key] = [str(v) for v in values]
        elif spec.get("type") == "string" and not isinstance(value, str):
            if key in ("start", "query", "slug") and type(value) is int:
                result[key] = str(value)
            else:
                raise ValueError(f"{key} 需要文本，请按工具说明填写名称")
    return result


def dispatch_tool(db: ModDatabase, name: str, args: dict) -> str:
    rs = load_runtime_settings()
    if not isinstance(args, dict):
        return json.dumps({"error": "工具参数必须为对象，请修正后重试"}, ensure_ascii=False)
    if name.startswith(("search_", "get_", "rank_")) or name in ("shortest_passive_path", "calc_mod_probability"):
        try:
            args = _lookup_args(name, args)
        except ValueError as exc:
            return json.dumps({"error": f"{name} 参数错误，{exc}，请修正后重试"}, ensure_ascii=False)
    else:
        args = dict(args)
    if name == "list_metadata":
        res = db.list_metadata()
    elif name == "search_mods":
        args.setdefault("limit", rs["limit_mods"])
        schema = next(t["function"]["parameters"] for t in TOOLS if t["function"]["name"] == name)
        allowed = schema["properties"]
        unknown = sorted(args.keys() - allowed.keys())
        if unknown:
            res = {"error": "search_mods 参数不支持，请修正后重试", "unknown": unknown, "allowed": list(allowed)}
        else:
            try:
                res = db.search_mods(**args)
            except ValueError as exc:
                res = {"error": str(exc)}
    elif name == "search_bases":
        args.setdefault("limit", rs["limit_bases"])
        res = db.search_bases(**args)
        compact_bases = []
        for it in res.get("items", []):
            row = {
                "name": it["name"],
                "name_en": it["name_en"],
                "category": it["category"],
                "req_level": it.get("req_level"),
                "requirements": it.get("requirements", ""),
                "properties": it.get("properties", []),
                "implicits": it.get("implicits", []),
            }
            if it.get("phys_dps"):
                row["phys_dps"] = it["phys_dps"]
            if it.get("granted_skills"):
                row["granted_skills"] = it["granted_skills"]
            compact_bases.append(row)
        res = {
            "matched_count": res["matched_count"],
            "truncated": res["truncated"],
            "items": compact_bases,
        }
    elif name == "search_vaal_enchants":
        res = db.search_vaal_enchants(**args)
    elif name == "search_crafting":
        res = db.search_crafting(**args)
        compact_c = []
        for it in res.get("items", []):
            compact_c.append({
                "name": it["name"],
                "category": it["category"],
                "restriction": it.get("restriction", ""),
                "summary_effect": it.get("summary_effect", ""),
                "explicit_mods": it.get("explicit_mods", []),
                "description": it.get("description", ""),
            })
        res = {"matched_count": res["matched_count"], "truncated": res["truncated"], "items": compact_c}
    elif name == "calc_mod_probability":
        res = db.calc_mod_probability(**args)
    elif name == "search_uniques":
        args.setdefault("limit", rs["limit_uniques"])
        res = db.search_uniques(**args)
        # 精简返回给 LLM 的字段，减少 token 噪音，避免模型在长列表里漏看装备（如腐朽迸发）
        compact_items = []
        for it in res.get("items", []):
            row = {
                "name": it["name"],
                "base_type": it["base_type"],
                "item_class": it["item_class"],
                "requirements": it["requirements"],
                "implicit_mods": it["implicit_mods"],
                "explicit_mods": it["explicit_mods"],
                "image_web_path": it["image_web_path"],
            }
            if it.get("cultivated_mods"):
                row["cultivated_mods"] = it["cultivated_mods"]
            if it.get("affinity_mods"):
                row["affinity_mods"] = it["affinity_mods"]
            if it.get("custom_tags"):
                row["custom_tags"] = it["custom_tags"]
            compact_items.append(row)
        res = {
            "matched_count": res["matched_count"],
            "same_line_matched_count": res.get("same_line_matched_count", 0),
            "truncated": res["truncated"],
            "items": compact_items,
        }
    elif name == "check_support_compatibility":
        res = p2f_gem_links.check(db, args.get("skill",""), args.get("support",""))
    elif name == "search_skills":
        args.setdefault("limit", rs["limit_skills"])
        res = db.search_skills(**args)
        # 精简返回给 LLM，去掉超长的等级表和 SupportedBy，需查详情时调 get_skill_detail
        compact = []
        for it in res.get("items", []):
            compact.append({
                "slug": it.get("slug"),
                "name": it.get("name"),
                "category": it.get("category"),
                "gem_color": it.get("gem_color"),
                "type_line": it.get("type_line"),
                "tags": it.get("tags"),
                "properties": it.get("properties"),
                "requirements": it.get("requirements"),
                "description": it.get("description"),
                "explicit_mods": it.get("explicit_mods"),
                "quality_mods": it.get("quality_mods"),
                "supported_by_count": len(it.get("supported_by") or []),
                "supported_gems_count": len(it.get("supported_gems") or []),
            })
        res = {"matched_count": res["matched_count"], "truncated": res["truncated"], "items": compact}
    elif name == "get_skill_detail":
        det = db.get_skill_detail(args.get("slug", ""))
        if not det:
            res = {"error": f"未找到技能: {args.get('slug')}"}
        else:
            res = {
                "slug": det.get("slug"),
                "name": det.get("name"),
                "category": det.get("category"),
                "type_line": det.get("type_line"),
                "tags": det.get("tags"),
                "active_types": det.get("active_types"),
                "properties": det.get("properties"),
                "requirements": det.get("requirements"),
                "description": det.get("description"),
                "explicit_mods": det.get("explicit_mods"),
                "quality_mods": det.get("quality_mods"),
                "from_sources": det.get("from_sources"),
                "recommended_supports": det.get("recommended_supports"),
                "level_effect": det.get("level_effect"),
                **({"support_guidance": det["support_guidance"], "ascendancy_grant": det["ascendancy_grant"]} if det.get("ascendancy_grant") else {}),
                "supported_by_names": [x["name"] for x in det.get("supported_by_items", [])],
                "supported_gems_names": [x["name"] for x in det.get("supported_gems_items", [])],
            }
    elif name == "rank_skills_by_level":
        args.setdefault("top_n", rs["limit_rank_top_n"])
        res = db.rank_skills_by_level(**args)
    elif name == "search_keywords":
        args.setdefault("limit", rs["limit_keywords"])
        res = db.search_keywords(**args)
    elif name == "search_passives":
        args.setdefault("limit", rs["limit_passives"])
        res = db.search_passives(**args)
    elif name == "shortest_passive_path":
        res = db.shortest_passive_path(**args)
    elif name == "get_ascendancy":
        res = db.get_ascendancy(**args)
    elif name == "search_anoints":
        args.setdefault("limit", rs["limit_anoints"])
        res = db.search_anoints(**args)
    elif name == "search_mechanism":
        res = db.search_mechanism(**args)
    else:
        res = {"error": f"未知工具: {name}"}
    return json.dumps(res, ensure_ascii=False)


def run_agent_turn(
    db: ModDatabase,
    messages: list,
    base_url: str,
    api_key: str,
    model: str,
    max_steps: int | None = None,
) -> str:
    rs = load_runtime_settings()
    if max_steps is None:
        max_steps = rs["single_max_steps"]
    import p2f_model_context as model_context
    context_window = model_context.window(rs, base_url, model, api_key)
    active_tools = get_tools(getattr(db, "lang", "zh"))
    turn_budget = model_context.budget(context_window, rs["max_output_tokens"], active_tools)
    for _ in range(max_steps):
        # 真实窗口只有 context_window 时，历史必须每步重新裁一次：工具结果一步就能涨几万 token
        system_text = messages[0].get("content", "") if messages else ""
        trimmed, _dropped = prepare_messages(
            system_text, messages[1:], context_window=context_window,
            reserve_tokens=rs["max_output_tokens"],
        )
        trimmed = shrink_messages_to_budget(trimmed, turn_budget)
        data = model_context.request(call_chat_api, base_url, api_key, model, trimmed, active_tools,
                                     "auto", context_window, rs["max_output_tokens"])
        msg = data["choices"][0]["message"]
        messages.append(msg)
        tool_calls = msg.get("tool_calls")
        if not tool_calls:
            return msg.get("content", "")
        for tc in tool_calls:
            fn_name = tc["function"]["name"]
            fn_args = json.loads(tc["function"].get("arguments") or "{}")
            print(f"  [调用工具] {fn_name}({json.dumps(fn_args, ensure_ascii=False)})")
            tool_result = dispatch_tool(db, fn_name, fn_args)
            messages.append({
                "role": "tool",
                "tool_call_id": tc["id"],
                "content": clip_tool_result(tool_result, context_window, f"工具 {fn_name} 的结果"),
            })
    return (
        f"（已达单 Agent 最大轮次 {max_steps}：模型连续 {max_steps} 步都在调工具，"
        "这是本地轮次上限，不是 API 报错。可在 设置中心 → 检索与返回上限 调大 single_max_steps，"
        "或把问题拆小一点再问。）"
    )


# ---------------------------------------------------------------------------
# 5. CLI 入口与本地自测
# ---------------------------------------------------------------------------
def test_tools_locally(db: ModDatabase):
    print("=== 自测 1：查询 >= 30% 暴击率提高 ===")
    r1 = db.search_mods(keywords=["暴击率", "提高"], exclude_keywords=["伤害"], min_number=30)
    print(f"命中原始记录 {r1['matched_raw_rows']} 条，聚合后 {r1['grouped_count']} 条，前 5 条：")
    for item in r1["items"][:5]:
        print(" ", item)

    print("\n=== 自测 2：查询 投射物技能等级 +2 ===")
    r2 = db.search_mods(keywords=["投射物", "等级"], min_number=2)
    for item in r2["items"]:
        print(f"  [{item['source']}|{item['affix_type']}] ilvl {item['level']} | {item['text']} | w:{item['weight']} | {item['categories']}")

    print("\n=== 自测 3：计算 65 级法器 渎灵前缀 出『召唤图腾』的概率 ===")
    r3 = db.calc_mod_probability(
        category="法器", item_level=65, affix_type="前缀", source="渎灵词缀", target_keywords=["召唤图腾"]
    )
    print(json.dumps(r3, ensure_ascii=False, indent=2))


def main():
    load_dotenv(ENV_PATH)
    db = ModDatabase(DATA_PATH)
    print(f"已加载词缀库：{len(db.mods)} 条记录，{len(db.categories)} 个装备分类。")

    if "--test-tools" in sys.argv:
        test_tools_locally(db)
        return

    api_key = os.environ.get("API_KEY") or os.environ.get("OPENAI_API_KEY", "")
    base_url = os.environ.get("BASE_URL") or os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1")
    model = os.environ.get("MODEL", "gpt-4o-mini")

    if not api_key:
        print("\n未检测到 API_KEY！请先复制 config.example.env 为 .env 并填写你的 API 信息，或设置环境变量：")
        print("  export API_KEY='sk-xxx'")
        print("  export BASE_URL='https://api.deepseek.com/v1'")
        print("  export MODEL='deepseek-chat'")
        print("\n想先无 Key 测试本地查询工具，请运行：python3 agent_demo.py --test-tools")
        sys.exit(1)

    print(f"当前模型：{model} ({base_url})")
    print("输入你的问题开始对话（输入 exit 退出，输入 reset 清空上下文）：\n")

    messages = [{"role": "system", "content": build_system_prompt()}]
    while True:
        try:
            user_input = input("你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n已退出。")
            break
        if not user_input:
            continue
        if user_input.lower() in ("exit", "quit", "q"):
            break
        if user_input.lower() == "reset":
            messages = [{"role": "system", "content": build_system_prompt()}]
            print("已清空对话上下文。\n")
            continue

        messages.append({"role": "user", "content": user_input})
        try:
            answer = run_agent_turn(db, messages, base_url, api_key, model)
            print(f"\nAgent:\n{answer}\n")
        except Exception as e:
            print(f"\n[错误] {e}\n")
            messages.pop()


if __name__ == "__main__":
    main()
