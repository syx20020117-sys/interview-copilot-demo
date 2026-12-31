"""Local, profile-scoped quick answers. No profile text is run as a pattern."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import re
import unicodedata


_CARD = re.compile(r"^[ \t]*【速答[｜|]([^】\r\n]{2,3000})】[ \t]*\r?\n(?!【速答)([^\r\n]{1,8000})\r?$", re.M)
_BREAK = re.compile(r"([？?]+|[，,；;。\n]+)")
_ORDINAL = re.compile(r"第[一二三四五六七八九\d]个?(?:问题|问)?[，、,]?")
_ASK = re.compile(r"怎么|怎样|如何|为什么|为何|什么|多少|多久|多长|多大|哪些|哪种|哪个|是否|有没有|"
                  r"请介绍|请描述|请解释|[吗呢]$|^(?:what|how|why|when|where|who|which)\b", re.I)
_CORRECTION = re.compile(r"不是(?:要|想)?问|别说|不问|不考虑|而不是|说错了|改成|换成|并非|不谈|不是.{1,80}而是")
_QUALIFIER = re.compile(r"如果|假设|条件|只用|除了|不含|之下|情况下|环境下|温下|压下|相比|和|与|以及|还是|或者|"
                        r"分别|同时|尤其|例如|比如|前提|更换|改用|高温|低温|高压|低压|水下|室外|室内")
_FILLER = re.compile(r"^(?:(?:第[一二三四五六七八九\d]个?(?:问题|问)?|另外|然后|还有|那么?|"
                     r"麻烦|我想问|请问|请|[你您]们?(?:会|是|能|要)?|能不能|能否|可以|具体|一下))+")
_SYNONYMS = (
    (r"^(?:(?:我)?有|我想问)?[一二三四五六七八九两\d]个问题", ""),
    (r"^第[一二三四五六七八九\d]个?(?:问题|问)?", ""),
    (r"^(?:简单|简要|简短)?(?:做(?:一个|个)?(?:简单|简短)?自我介绍|介绍[你您]?自己)$", "自我介绍"),
    (r"^(?:为什么|为何)(?:离职|离开上一家公司)$|^离职原因(?:是什么)?$", "为何离职"),
    (r"^(?:聊聊|说说|讲讲|谈谈|描述)(?=项目|工作|实习|团队)", "介绍"),
    (r"如何|怎样|怎么样去", "怎么"),
    (r"为什么|什么原因", "为何"),
    (r"怎么(?:去|做|进行|开展)?(?:测试|测量|验证|检测|测(?!算))|测试方法|测量方法", "怎么测"),
    (r"怎么(?:计算|算出)|计算方法", "怎么算"),
    (r"怎么(?:判定|判断)", "怎么判"),
    (r"怎么(?:定位问题|排除故障)|排查思路", "怎么排查"),
    (r"多长时间|多少个?小时|几个小时", "多久"),
    (r"有什么区别|有何区别|差异|不同之处", "区别"),
    (r"(?:抓取|抓握|夹持)力量?|抓力|握力", "抓取力"),
    (r"手指抓取力", "抓取力"),
    (r"力矩", "扭矩"),
    (r"衰减率", "衰减"),
    (r"响应耗时|响应时长", "响应时间"),
    (r"试验", "测试"),
)
_RULES = [(re.compile(pattern), replacement) for pattern, replacement in _SYNONYMS]
_INTENT = re.compile(r"怎么(?:排查|解决|测|算|判|做|设计|验证|处理|优化|实现|用)?|为何|区别|"
                     r"多长|多久|多少|多大|哪些|哪个|哪种|做过|有没有|是否|什么|介绍|解释|举例")
_GUARD = re.compile(r"[+-]?\d+(?:\.\d+)?%?|[零一二三四五六七八九十两百千万]+(?=小时|分钟|秒|天|次|年|米|度)|"
                    r"[a-z][a-z+#]*|不|没|无|非|不能|未|禁止|超过|低于|高于|至少|最多|最少|最大|最小")


def parse_cards(text: str) -> list[dict]:
    """Import the old single-line answer format, including Windows line endings."""
    result = []
    for header, body in _CARD.findall(text.lstrip("\ufeff")):
        phrases = [item.strip() for item in re.split(r"[|｜]", header) if item.strip()]
        if phrases and len(phrases[0]) <= 500 and body.strip():
            result.append(dict(question=phrases[0], aliases="\n".join(phrases[1:]),
                               answer=body.strip(), cue="", source="", legacy=True))
    return result


def _parts(text: str) -> list[str]:
    # A comma in a list, a decimal, or a scenario is not a second task.
    tokens = _BREAK.split(text)
    parts = []
    current = tokens[0]
    has_ask = _ASK.search(current.strip())
    for i in range(1, len(tokens), 2):
        mark, tail = tokens[i], tokens[i + 1]
        end = mark[0] in "?？"
        if end:
            current += mark
        next_ask = _ASK.search(tail.strip())
        split = (end or "\n" in mark or
                 (has_ask and (next_ask or _ORDINAL.match(tail.lstrip()))
                  and not tail.lstrip().startswith(("和", "与", "还是", "或者"))))
        if split and current.strip() and tail.strip():
            parts.append(current.strip())
            current = tail
            has_ask = next_ask
        else:
            current += ("" if end else mark) + tail
            has_ask = has_ask or next_ask
    if current.strip():
        parts.append(current.strip())
    return parts


def _key(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().strip().rstrip(".")
    return re.sub(r"[^\w+#.%\-]", "", text)


def _normal(key: str) -> str:
    value = _FILLER.sub("", key).rstrip("吗呢啊呀吧")
    value = value.replace("一下", "").replace("的", "").replace("你会", "")
    for pattern, replacement in _RULES:
        value = pattern.sub(replacement, value)
    return value


@dataclass(frozen=True, slots=True)
class _Phrase:
    key: str
    normal: str
    topic: str
    intents: tuple
    guards: tuple

    @classmethod
    def read(cls, text):
        key = _key(text)
        normal = _normal(key)
        return cls(key, normal, _INTENT.sub("", normal), tuple(_INTENT.findall(normal)),
                   tuple(_GUARD.findall(normal)))


def _score(query: _Phrase, example: _Phrase, terms: tuple) -> int:
    if len(example.key) < 2:
        return 0
    if query.key == example.key:
        return 100
    if not query.normal or query.guards != example.guards or _CORRECTION.search(query.key):
        return 0
    if query.normal == example.normal:
        return 98
    if query.intents == example.intents and query.topic == example.topic and len(query.topic) >= 2:
        return 96
    # Legacy cards explicitly allow unordered keywords. Never let one generic
    # keyword silently absorb additional requirements or a different intent.
    if not terms or not all(term in query.normal for term in terms):
        return 0
    if query.intents != example.intents and query.intents and example.intents:
        return 0
    rest = query.normal
    for term in terms:
        rest = rest.replace(term, "", 1)
    if _QUALIFIER.search(rest) or _INTENT.search(rest):
        return 0
    coverage = 1 - len(rest) / len(query.normal)
    if len(rest) > 5 or coverage < .45:
        return 0
    return 60 + round(30 * coverage)


@lru_cache(maxsize=4096)
def _example(text, legacy):
    # Cache only the search features. Answers, card identities and profile
    # membership always come from the current snapshot, including after edits.
    words = text.split()
    terms = ()
    if legacy or (len(words) > 1 and re.search(r"[\u3400-\u9fff]", text)):
        terms = tuple(filter(None, (_normal(_key(word)) for word in words)))
    return _Phrase.read(text), terms


def _examples(cards):
    for card in cards:
        if not card.get("question", "").strip() or not card.get("answer", "").strip():
            continue
        phrases = [card["question"], *card.get("aliases", "").splitlines()]
        for text in dict.fromkeys(phrases):
            if len(text.strip()) < 2:
                continue
            yield card, *_example(text, bool(card.get("legacy")))


def _lookup(examples, query, context=""):
    best = 0
    winner = None
    for card, phrase, terms in examples:
        score = _score(query, phrase, terms)
        if (not score and context and query.guards == phrase.guards
                and query.intents == phrase.intents and phrase.topic.endswith(query.topic)):
            subject = phrase.topic.removesuffix(query.topic)
            if len(subject) >= 2 and context.startswith(subject):
                score = 94
        if score > best:
            best, winner = score, card
        elif score and score == best and winner and card["answer"] != winner["answer"]:
            # Ties across conflicting cards are not a reliable answer.
            winner = None
    return winner, best


def plan(profile: dict, question: str) -> list[tuple[str, dict | None]]:
    """Return original subquestions in order, with None for each model fallback."""
    text = question.strip()
    if not text:
        return []
    parts = _parts(text)
    if len(parts) > 8 or _CORRECTION.search(text):
        return [(text, None)]
    # A saved whole-turn answer (e.g. added from history) can itself contain
    # multiple questions. Only a verbatim match can bypass subquestion lookup.
    if len(parts) > 1:
        for card in profile.get("quick_cards", []):
            if card.get("question") == text and card.get("answer", "").strip():
                return [(text, card)]
    primary = list(_examples(profile.get("quick_cards", [])))
    legacy = list(_examples(parse_cards(profile.get("materials", ""))))
    result = []
    previous = None
    for part in parts:
        query = _Phrase.read(part)
        # “响应时间呢？” can share the preceding “怎么测” within this turn.
        # Do not borrow numeric limits, claims, or a previous session's facts.
        follow = (previous and len(previous.intents) == 1 and not query.intents
                  and query.key.endswith("呢") and len(query.topic) >= 2)
        if follow:
            query = _Phrase.read(query.normal + previous.intents[0])
        context = previous.topic if follow and result[-1][1] is not None else ""
        card, score = _lookup(primary, query, context)
        if not score:
            card, _ = _lookup(legacy, query, context)
        result.append((part, card))
        previous = query
    return result
