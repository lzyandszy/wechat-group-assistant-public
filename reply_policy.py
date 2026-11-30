import re


PING = "/bot-ping"
PONG = "pong"
ASSISTANT_PREFIX = "AI 助手 · "
MAX_REPLY_LENGTH = 420
TRUNCATION_NOTICE = "（模型回答被截断）"


def mentioned_text(text, nickname):
    if not nickname or not isinstance(text, str):
        return ""
    match = re.match(rf"^@{re.escape(nickname)}\s+([\s\S]+)$", text.strip())
    return match[1].strip() if match else ""


def group_prompt(text, nickname, *, allow_questions):
    prompt = mentioned_text(text, nickname)
    if prompt == PING:
        return prompt
    if allow_questions and prompt and prompt.split(maxsplit=1)[0] != PING:
        return prompt
    return ""


def plain_text(markdown):
    text = markdown.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    # Preserve literal code, including email addresses, decorators and operators.
    literals = []

    def preserve(value):
        literals.append(value)
        return f"\x00{len(literals) - 1}\x00"

    text = re.sub(r"(?m)^[ \t]{0,3}(`{3,}|~{3,})[^\n]*\n([\s\S]*?)(?:^\1[ \t]*$|\Z)",
                  lambda match: preserve(match[2].rstrip()), text)
    text = re.sub(r"`([^`\n]+)`", lambda match: preserve(match[1]), text)

    # Render each Markdown table row without alignment bars.
    def table_row(match):
        cells = [cell.strip() for cell in match[0].strip().strip("|").split("|")]
        if all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells):
            return ""
        return " · ".join(cells)

    text = re.sub(r"(?m)^[ \t]*\|[^\n]*\|[ \t]*$", table_row, text)
    text = re.sub(r"!?\[([^\]\n]+)\]\([^\n)]*\)", r"\1", text)
    text = re.sub(r"(?m)^\s{0,3}(?:#{1,6}|>)\s+", "", text)
    text = re.sub(r"(?m)^(\s{0,3})[-*+]\s+", r"\1• ", text)
    text = re.sub(r"(?m)^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", "", text)
    text = re.sub(r"(?m)^(\s*)\[([xX ])\]\s+", r"\1", text)
    text = re.sub(r"(\*\*|__|~~|(?<!\w)_)(\S[^\n]*?)(\1)", r"\2", text)
    text = re.sub(r"(?<!\w)\*(\S[^*\n]*?)\*(?!\w)", r"\1", text)
    text = re.sub(r"(?<![\w.+-])@(?=[^\W\d_][\w-]*(?:\s|[，。！？、:：,!?]|$))", "＠", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return re.sub(r"\x00(\d+)\x00", lambda match: literals[int(match[1])], text).strip()


def clipped(text, limit):
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def group_answer(question, response):
    excerpt = clipped(" ".join(plain_text(question).split()), 40)
    header = f"{ASSISTANT_PREFIX}关于「{excerpt}」\n"
    text = response.strip()
    notice = ""
    if text.endswith(TRUNCATION_NOTICE):
        text = text[:-len(TRUNCATION_NOTICE)].rstrip()
        notice = "\n" + TRUNCATION_NOTICE
    body = plain_text(text) or "模型未返回可显示的正文。"
    return header + clipped(body, MAX_REPLY_LENGTH - len(header) - len(notice)) + notice
