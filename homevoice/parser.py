"""Conservative, exact-match parsing and global pre-brain safety guards for Chinese commands."""

import re

_ACTIONS = {
    "开": "on", "打开": "on", "开启": "on",
    "关": "off", "关闭": "off", "关掉": "off", "关上": "off",
}
_PREFIXES = ("", "请", "帮我", "请帮我", "麻烦", "麻烦帮我")
_NEGATIVE = re.compile(r"不|别|勿|莫|没|禁止|取消|无需|甭")
_ACTION_NEGATIVE = re.compile(r"别|不要|请勿|勿|莫|禁止|取消|无需|甭|不用|不准|不可|不能|没必要")
_SYMPTOM_NEGATIVE = re.compile(
    r"不亮(?:了)?|不够亮(?:了)?|不制冷(?:了)?|不制热(?:了)?|不凉快(?:了)?|不转(?:了)?|不响(?:了)?|不动(?:了)?|"
    r"不热(?:了)?|不冷(?:了)?|不工作(?:了)?|没开(?:着)?|没关(?:着)?(?!掉|闭|上)|还没灭|没灭|没亮(?:了)?|没电(?:了)?|"
    r"没反应(?:了)?|打不开(?:了)?|关不上(?:了)?"
)
_UNCERTAIN = re.compile(
    r"如果|要是|假如|当|等到|以后|之后|再|然后|同时|并且|以及|"
    r"或者|还是|和|或|也|都|先|顺便|吗|么|呢|能否|是否|可以|"
    r"能不能|可不可以|怎么|何时|为什么|几时|哪|谁|啥|[?？]"
)
_A_NOT_A_QUESTION = re.compile(r"好不好|行不行|能不能|可不可以|要不要|是不是|对不对|有没有")
_GUARD_QUESTION = re.compile(
    r"吗|么|呢|能否|是否|可以吗|行吗|好吗|行不行|好不好|能不能|可不可以|要不要|是不是|如何|好么|行么|多少度|[?？]"
)
_GUARD_MULTI_OR_COND = re.compile(
    r"如果|要是|假如|等到|以后|之后|明天|后天|今晚|明早|然后|同时|并且|以及|或者|还是|顺便|先.{0,12}再|再"
)
_CHAT_ONLY_MASK = re.compile(r"开心|开个?玩笑|开始|开会|开车|关于|关系|关心|玄关")
_CHAT_MASK = re.compile(r"开心|开个?玩笑|开始|开会|开车|关于|关系|关心|玄关|开着|关着|开了吗|关了吗")
_CONTROL_INTENT = re.compile(
    r"开|关|亮度|调亮|调暗|变亮|变暗|亮一点|暗一点|亮些|暗些|色温|暖光|冷光|白光|黄光|开尔文|kelvin|"
    r"温度|调高|调低|调到|调至|设为|设定|升高|降低|制冷|制热|除湿|送风|"
    r"\d{1,2}\s*度|[一二三四五六七八九十两]+\s*度|"
    r"红外|换台|频道|音量|静音|解锁|开锁|上锁|断电|通电|停止|暂停|启动|加热|降温|升温",
    re.IGNORECASE,
)
_CONTROL_MUTATION = re.compile(
    r"调|设|改|打开|关闭|关掉|关上|解锁|开锁|上锁|断电|通电|换台|频道|音量|静音|暂停|停止|启动|"
    r"加热|降温|升温|变亮|变暗|调亮|调暗|亮一点|暗一点|亮些|暗些|暖光|冷光|白光|黄光|"
    r"制冷|制热|除湿|送风|\d{1,3}\s*%|\d{1,2}\s*度|[一二三四五六七八九十两]+\s*度|\d{4}\s*[kK]|"
    r"亮度|色温"
)
_READ_ONLY_QUERY = re.compile(r"状态|查一下|查看|怎么样|开着吗|关着吗|多少度|几点|列表|有哪些")
_ROOMS_ORDERED = (
    "儿童房", "老人房", "卫生间", "地下室",
    "主卧", "次卧", "客厅", "卧室", "书房", "厨房", "浴室", "阳台", "玄关", "走廊", "餐厅", "客房", "车库", "阁楼",
)
_ROOM_RE = re.compile("|".join(re.escape(r) for r in _ROOMS_ORDERED))
_DEVICE = re.compile(r"[\u3400-\u9fffA-Za-z0-9]+")


def extract_mentioned_rooms(text: str) -> list[str]:
    """Return unique known room names explicitly mentioned in text (longest-first)."""
    seen: list[str] = []
    for match in _ROOM_RE.finditer(text):
        room = match.group(0)
        if room not in seen:
            seen.append(room)
    return seen


def _has_control_intent(text: str, aliases: dict[str, list[str]]) -> bool:
    neg_present = bool(_ACTION_NEGATIVE.search(text))
    masked = _CHAT_ONLY_MASK.sub("", text) if neg_present else _CHAT_MASK.sub("", text)
    if _CONTROL_INTENT.search(masked):
        return True
    if any(alias in masked for alias in aliases if len(alias) >= 2):
        return bool(re.search(r"调|设|改|按|点|切换|发射", masked.replace("空调", "")))
    return False


class RoomTargets:
    """Index room-qualified aliases and common device names once per configuration."""

    def __init__(self, devices):
        categories = {"light": "灯", "climate": "空调"}
        self.rooms = {"灯": set(), "空调": set(), "电视": set()}
        for entity_id, spec in devices.items():
            names = {alias.removeprefix(spec.room).casefold() for alias in spec.aliases}
            category = categories.get(entity_id.partition(".")[0])
            if entity_id.startswith(("remote.", "media_player.")) and any("电视" in n for n in names):
                names.add("电视")
            if category:
                names.add(category)
            for name in names:
                if name:
                    self.rooms.setdefault(name, set()).add(spec.room)
        # Prefer a specific alias such as 电视柜灯 over its component words.
        keys = sorted(self.rooms, key=len, reverse=True)
        self.pattern = re.compile("|".join(map(re.escape, keys)))

    def missing(self, text: str, room: str) -> bool:
        return any(room not in self.rooms[m.group()] for m in self.pattern.finditer(text.casefold()))


def guard_control_intent(
    text: str,
    aliases: dict[str, list[str]],
    configured_rooms: set[str] | frozenset[str] | None = None,
    room_targets: RoomTargets | None = None,
) -> tuple[str, str | None]:
    """Global pre-brain safety guard for negation, tentative questions, and unconfigured rooms.

    Returns ("pass", None), ("reject", reason), or ("clarify", reason).
    """
    cleaned = text.strip()
    if not cleaned:
        return "pass", None

    if not _has_control_intent(cleaned, aliases):
        return "pass", None

    # 1. Strip A-not-A interrogative patterns before negation check so phrases like
    #    "好不好" / "能不能" classify as clarify instead of reject.
    neg_target = _A_NOT_A_QUESTION.sub("", cleaned)
    if _ACTION_NEGATIVE.search(neg_target):
        return "reject", "negation_detected"

    # 2. Generic negation (不/没) rejects unless it is solely inside a known fault symptom
    #    followed by a positive action request (e.g. "灯不亮了帮我打开").
    symptom_stripped = _SYMPTOM_NEGATIVE.sub("", neg_target)
    if _NEGATIVE.search(symptom_stripped):
        return "reject", "negation_detected"

    # 3. Unconfigured rooms never fall back to another room's device.
    if configured_rooms is not None:
        rooms_set = set(configured_rooms)
        mentioned = extract_mentioned_rooms(cleaned)
        if room_targets is not None:
            mentioned.extend(r for r in sorted(rooms_set) if r in cleaned and r not in mentioned)
        for room in mentioned:
            if room_targets is not None and room_targets.missing(cleaned, room):
                return "clarify", f"not_configured:{room}"
            if room not in rooms_set and not any(room in alias for alias in aliases):
                return "clarify", f"not_configured:{room}"

    # 4. Only allow read-only status queries through when they carry no mutation verb/target,
    #    no negation (checked above), and no unconfigured room (checked above).
    #    Mask "空调" so bare "调" does not falsely block read-only AC status queries.
    if _READ_ONLY_QUERY.search(cleaned) and not _CONTROL_MUTATION.search(cleaned.replace("空调", "")):
        return "pass", None

    # 5. Tentative/interrogative phrasing with control intent asks for clarification.
    if _GUARD_QUESTION.search(cleaned):
        return "clarify", "question_with_control_intent"

    # 6. Multi-step, choice, or conditional phrasing with control intent asks for clarification.
    if _GUARD_MULTI_OR_COND.search(cleaned):
        return "clarify", "multi_step_or_conditional"

    return "pass", None


def is_fault_symptom_only(text: str) -> bool:
    """Return True when text contains negation only inside a fault symptom clause."""
    cleaned = text.strip()
    if not _NEGATIVE.search(cleaned):
        return False
    if _ACTION_NEGATIVE.search(cleaned):
        return False
    return _NEGATIVE.search(_SYMPTOM_NEGATIVE.sub("", cleaned)) is None


def parse(
    text: str, aliases: dict[str, list[str]]
) -> tuple[str, str | None, str | None]:
    """Allow one explicit action on one uniquely configured device."""
    text = text.strip()
    intent = _CHAT_ONLY_MASK.sub("", text) if _NEGATIVE.search(text) else _CHAT_MASK.sub("", text)
    if "开" not in intent and "关" not in intent:
        return "chat", None, None
    if _NEGATIVE.search(text):
        return "reject", None, None
    if _UNCERTAIN.search(text):
        return "clarify", None, None

    command = re.sub(r"[。！!]$", "", text).strip()
    matches = []
    for prefix in _PREFIXES:
        if not command.startswith(prefix):
            continue
        body = command[len(prefix):].strip()
        for verb, action in _ACTIONS.items():
            if body.startswith(verb):
                matches.append((body[len(verb):].strip(), action))
            if body.startswith("把") and body.endswith(verb):
                matches.append((body[1:-len(verb)].strip(), action))

    if not matches:
        return "chat", None, None

    # Short and long verbs can overlap. Never choose between two known names.
    known = [(name, action) for name, action in matches if name in aliases]
    if len(known) != 1:
        return "clarify", None, None
    name, action = known[0]
    remainder = name.replace("玄关", "")
    if not _DEVICE.fullmatch(name) or "开" in remainder or "关" in remainder:
        return "reject", None, None
    ids = aliases[name]
    if len(ids) != 1 or not ids[0].strip():
        return "clarify", None, None
    return "control", ids[0], action
