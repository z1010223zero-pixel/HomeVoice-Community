"""Conservative, exact-match parsing for Chinese device commands."""

import re

_ACTIONS = {
    "开": "on", "打开": "on", "开启": "on",
    "关": "off", "关闭": "off", "关掉": "off", "关上": "off",
}
_PREFIXES = ("", "请", "帮我", "请帮我", "麻烦", "麻烦帮我")
_NEGATIVE = re.compile(r"不|别|勿|莫|没|禁止|取消|无需|甭")
_UNCERTAIN = re.compile(
    r"如果|要是|假如|当|等到|以后|之后|再|然后|同时|并且|以及|"
    r"或者|还是|和|或|也|都|先|顺便|吗|么|呢|能否|是否|可以|"
    r"能不能|可不可以|怎么|何时|为什么|几时|哪|谁|啥|[?？]"
)
_DEVICE = re.compile(r"[\u3400-\u9fffA-Za-z0-9]+")


def parse(
    text: str, aliases: dict[str, list[str]]
) -> tuple[str, str | None, str | None]:
    """Allow one explicit action on one uniquely configured device."""
    text = text.strip()
    intent = re.sub(r"开心|开个?玩笑|开始|开会|开车|关于|关系|关心|玄关", "", text)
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
