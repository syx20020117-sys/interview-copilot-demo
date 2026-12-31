"""Display-only projection of the current session for the native window."""
from __future__ import annotations

import re


_FOLLOW_UP = re.compile(
    r"^(?:请|那)?再?(?:展开说说|详细一点|具体一点|展开讲讲)[吧呢。？?！!]*$|"
    r"^(?:(?:那|所以)?(?:为什么|然后呢|后来呢|具体呢|怎么做到的|效果如何|结果如何)[呢啊]?[？?。！!]*$|"
    r"(?:那|请)?(?:针对|关于|回到|接着|就)?(?:上一个问题|(?:你|您)?(?:刚才|刚刚)(?:提到|说|讲|谈))|"
    r"(?:我再)?追问(?:一下|一个|[：:，,])|(?:能否|能不能|可以|请)?再?(?:展开|详细)[说讲]一?下[吗呢]?[？?。！!]*$|"
    r"(?:why|how so|what happened next)[?!.]*$|(?:following up on that|you just mentioned)\b)",
    re.I,
)


def is_question(answer):
    # Keep compatibility with records lacking an explicit mode.
    return answer.get("mode", "answer") == "answer"


def _reply_text(answer, transcripts):
    # Only a live submission can establish this range. Re-evaluate the roles
    # on every read so correcting a speaker also fixes the history view.
    start, end = answer.get("reply_start"), answer.get("reply_end")
    if not (type(start) is int and type(end) is int and 0 <= start < end <= len(transcripts)):
        return ""
    parts = []
    for index in range(start, end):
        turn = transcripts[index]
        if (not isinstance(turn, dict) or turn.get("role") != "candidate"
                or (turn.get("speaker_uncertain") and turn.get("role_source") != "manual")):
            break
        text = turn.get("text")
        if isinstance(text, str) and text.strip():
            parts.append(text.strip())
    return "\n".join(parts)


def history_rows(session):
    """Never include profiles, feedback, raw recognition metadata or speaker IDs."""
    rows = []
    previous = None
    for answer in session.get("answers", []):
        if (not isinstance(answer, dict) or not is_question(answer) or not answer.get("id")
                or not isinstance(answer.get("question"), str)):
            previous = None
            continue
        row = {key: answer.get(key) for key in ("id", "question", "text", "status", "error", "at")}
        if answer.get("cue"):
            row["cue"] = answer["cue"]
        follow_up = _FOLLOW_UP.match(row["question"].strip())
        row.update(starred=answer.get("starred") is True,
                   user_text=_reply_text(answer, session.get("transcripts", [])),
                   parent_id=previous if follow_up else None)
        rows.append(row)
        previous = row["id"]
    return rows
