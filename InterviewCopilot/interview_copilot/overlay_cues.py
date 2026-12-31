"""Local, extractive cue lines for the overlay. Never change the stored answer."""
from __future__ import annotations

import re


# A decimal point, version string or module name is not a sentence break.
_BREAK = re.compile(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+|\n+")
_PARAGRAPH = re.compile(r"\n[ \t]*\n+")
_CAVEAT = re.compile(r"但|不能|不通过|注意|仅限|待核|需要核|除非|\b(?:but|except|unless)\b", re.I)
METRIC = re.compile(
    r"(?:[<>≤≥≈±+−-]=?[ \t]*)?\d+(?:[.,]\d+)*(?:[–~～-]\d+(?:\.\d+)?)?"
    r"(?:[ \t]*(?:[°º]C|[%％℃°]|(?:N[·.]?m|m?s|[kM]?Hz|mm|cm|kg|[kM]?Pa)(?![a-zA-Z])|"
    r"毫秒|秒|分钟|小时|天|个月|年|台时|毫安|安培|牛米|毫米|公斤|摄氏度|万次|次|倍))?"
)


def _key_lines(paragraph):
    lines = [part.strip() for part in _BREAK.split(paragraph) if part.strip()]
    if not lines:
        return []
    # Keep the lead, favour figures and qualifications, then restore spoken order.
    details = sorted(range(1, len(lines)),
                     key=lambda i: (not _CAVEAT.search(lines[i]), not METRIC.search(lines[i]), i))
    return [lines[0], *(lines[i] for i in sorted(details[:2]))]


def cue_text(text: str, cue: str | None = None) -> str:
    if cue and cue.strip():
        return cue.strip()
    text = re.sub(r"^额[，,]\s*", "", text.strip()) or text.strip()
    # A blank line separates the answers to independent questions.
    return "\n".join(line for block in _PARAGRAPH.split(text) for line in _key_lines(block))
