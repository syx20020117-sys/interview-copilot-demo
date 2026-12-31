"""Conservative text cues for likely interview prompts, not speaker identities."""
import re


# Without punctuation, split only at likely changes of turn. A bare “怎么”
# or “我” can also be part of an explanation or a single question.
_CLAUSES = re.compile(
    r"(?<=[，,。！？!?；;：:\n])|(?<=\.)(?=\s)"
    r"|(?=(?:那(?:么)?|(?<=\s))你们?(?:是?怎么|如何|为什么|能否|有没有|做过|是?用什么))"
    r"|(?<=[的呢吗\s])(?=(?:然后|其次)?我们?(?:当时|主要|之前|做过|负责|会先|用了|一般|通常))"
)
_ACK = re.compile(
    r"(?:[你您]?(?:能|可以)听[到见](?:我(?:说话|的声音)?)?吗|can you hear me\b|"
    r"嗯|呃|啊|哦|唔|好[的吧]?|行|是的|对的?|可以|没有?(?:什么|其他)?问题了?|没错|明白了?|了解了?|知道了?|"
    r"谢谢(?:你|您)?|你好|您好|请?稍等(?:一下)?|辛苦了|再见|（本段未识别）|"
    r"(?:ok(?:ay)?|yes|no|right|sure|thanks?|thank you|uh+|um+|hello|hi|got it|i see)\b|\s)++", re.I
)
# A polite opening may lead into a question from either side. Keep it only
# if a later clause supplies the actual prompt.
_PREFACE = re.compile(r"(?:请问|我?想(?:问|了解|请问|请教|知道))(?:一下|下)?")
# A count alone is not a prompt. A lead-in such as "I have two questions"
# shouldn't assign the entire voice to the candidate before a question arrives.
_LIST_INTRO = re.compile(
    r"(?:(?:下面|接下来|另外)?(?:我?还?有|我(?:想|要|来)?再?问(?:一下)?(?:你们?|您)?|请问以下)?"
    r"([一二两三四五六七八九十几\d]+)(?:个问题|道题)(?:想问(?:一下)?(?:你们?|您)?)?|"
    r"我的问题有([一二两三四五六七八九十几\d]+)个|"
    r"(?:i(?: have|['’]ve got|['’]d like to ask(?: you)?) )?"
    r"(a few|a couple of|one|two|three|four|five|\d+) questions?(?: for you)?\b)", re.I
)
_COUNTS = {**dict(zip("一二三四五六七八九十", range(1, 11))), "两": 2,
           "one": 1, "two": 2, "a couple of": 2, "three": 3, "four": 4, "five": 5}
# Strip list transitions for classification only, preserving the original
# wording and ordering in the prompt. This also exposes "second, I..." replies.
_LIST_MARKER = re.compile(
    r"^(?:(?:我的)?第[一二三四五六七八九十\d]+(?:个问题|个|问|题|点)?是?|"
    r"[一二三四五六七八九十\d]+[、.)）]|首先|其次|最后|然后|还有|另外|再一个|再问一下|"
    r"(?:first(?:ly)?|second(?:ly)?|third(?:ly)?|fourth|fifth|finally|next|then|also|and)"
    r"(?: question(?: is)?)?\b)\s*、?\s*", re.I
)
_REPLY_LIST = re.compile(r"[两二三四五几\d]+(?:点|步|个方面|个阶段)|\b(?:two|three|several) (?:steps|points)\b", re.I)
_EMPLOYER = re.compile(r"(?:您|贵司|贵公司|你们(?:公司|这边)|咱们)")
_REVERSE = re.compile(
    r"^(?:贵司|贵公司|您(?:的意思|是想问|指的是)|"
    r"(?:麻烦|请|可以|能|能否|能不能)[你您]?(?:再说一遍|再?重复(?:一下|一遍|下)?(?:这个)?问题)|"
    r"(?:can|could|would) you (?:please )?repeat the question\b|"
    r"(?:(?:can|could) you tell me about|what (?:is|are) the next steps? in) "
    r"(?:the|your) (?:hiring|interview) process\b)", re.I
)
# First person is also common when setting up an interview question.
_SETUP = re.compile(
    r"^(?:我(?:想(?:问|了解|请[你您问]|(?:听听|知道)[你您])|(?:看到?|注意到)[你您]|"
    r"给[你您](?:一个|个|一道|道)|的问题是)|我们(?:来[聊看谈]|聊一?[聊下])|"
    r"那我们在.{1,18}(?:的话|怎么|如何)|"
    r"i(?:['’]d like (?:you to|to know (?:how|what|why|whether) you)| (?:noticed|see|saw) you)\b)", re.I
)
_SELF = re.compile(
    r"^(?:(?:那|其实|这个问题|这个项目|当时|首先|然后|所以|之前|因为|如果是|对|好的|大家好)?"
    r"(?:我|本人|咱们)|面试官您好?|"
    r"(?:i|we|my|our|(?:when|what|how) (?:i|we)|in my|in our|for me|can i|may i|could i)\b)", re.I
)
_DIRECT = re.compile(
    r"^(?:那(?:么)?|好(?:的)?|接下来)?(?:请问|我想(?:请?问|了解|(?:听听|知道)[你您])|"
    r"我们(?:来[聊谈]|聊一?[聊下])|[你您](?:觉得|认为)|请[你您]?(?:结合|分别|用一个)|"
    r"(?:请|麻烦|我想请)?[你您]?(?:能|可以)?(?:先|再)?(?:(?:简单|具体|详细|简要)[的地]?)?"
    r"(?:介绍|描述|解释|分享|分析一下|设计一个|实现一个|写出|写一[个段]|给出|谈一?谈|聊一?聊|讲一?讲|说一?说|"
    r"[说讲谈聊]一?下|举一?个|举例|展开讲|继续|(?:做(?:一个|个|一下)?(?:简[短单]的?)?)?自我介绍)|"
    r"(?:please|describe|explain|design|implement|compare|discuss|outline|tell (?:me|us)|give (?:me|us)|"
    r"(?:walk|talk) (?:me|us) through|i['’]d like (?:you to|to know)|let['’]s talk about|(?:give|share) an example|"
    r"introduce yourself|(?:can|could|would|will|do|did|have|are|were) you)\b)", re.I
)
_ASK = re.compile(
    r"怎么|如何|怎样|什么|为何|哪一?[个些种里家]|哪方面|多少|多久|多大|多长时间|几[个年次种人](?!问题)|谁|"
    r"是否|能否|有没有|能不能|可不可以|是不是|会不会|怎么样|多长$|对吧$|是吧$|测试嘛$|寿命嘛$|[吗呢]$|"
    r"^(?:and |so )?(?:why|how|what|where|when|which|who|whose|is|are|does|do|did|can|could|would)\b", re.I
)


def _clauses(text: str):
    for part in _CLAUSES.split(text.strip()):
        phrase = part.strip().rstrip("，,。！？!?；;：:.、…").strip()
        if phrase:
            yield part, phrase


def is_acknowledgement(text: str) -> bool:
    """Ignore filler-only turns without imposing a minimum length on prompts."""
    return all(_ACK.fullmatch(phrase) for _, phrase in _clauses(text))


def announced_questions(text: str) -> int | None:
    """A stated count is only a hint to allow a longer pause between prompts."""
    heading = _LIST_INTRO.match(text.lstrip())
    if not heading:
        return None
    count = next(value for value in heading.groups() if value).lower()
    return int(count) if count.isdecimal() and len(count) <= 2 else _COUNTS.get(count, 0)


def is_list_heading(text: str) -> bool:
    """Don't send a standalone lead-in or ordinal via the manual topic fallback."""
    return all(_LIST_INTRO.fullmatch(phrase) or _LIST_MARKER.fullmatch(phrase)
               for _, phrase in _clauses(text))


# ASR may add a question mark while the speaker is still giving the task.
# Reject open endings independently of whether the text came from a final.
_OPEN_END = re.compile(
    r"(?:比如说?|包括|以及[你您]?|或者|还是|还有|然后|接下来|因为|如果|假如|假设|"
    r"怎么|如何|怎样|是否|能否|有没有(?:做过|接触过|用过)?|能不能|可不可以|是不是|会不会|"
    r"[你您]们?(?:觉得|认为|会|能|可以|想|在|是|的|负责的)|"
    r"请问|这[个种些]|那[个种]|(?<!哪)一个|一段|你的意思是|您是说|你的问题是|的话呢|也没什么|其他的没什么|"
    r"从哪一?[个些种][啊呃嗯]?(?:方|方面去)?|"
    r"涉及到?(?:像|类似)?|(?:涉及到?|接触过|做过|包括|比如说?)\s*(?:像|类似)?(?:一些|一点|这种|这类)(?:简单的?|具体的?|基础的?)?(?:[检测试焊]|的)?|"
    r"(?:像|比如|例如|或者|还有)(?:一些|一点|这类|那种)(?:简单的?|具体的?)?(?:(?![吗呢])[\u4e00-\u9fff])?|"
    r"\b(?:and|or|the|a|an|your|about|to|for|with|of|such as|for example|please|"
    r"(?:can|could|would|do|did|have|will|should) you|(?:tell|give) (?:me|us)))$", re.I
)
_BARE_REQUEST = re.compile(
    r"(?:那(?:么)?)?(?:请|麻烦|我想请)?[你您]?(?:能不能|能|可以|可不可以|能否)?(?:先|再)?(?:给我)?"
    r"(?:(?:简单|具体|详细|简要)[的地]?)?(?:(?:介绍|描述|解释|分享|分析)(?:一?下)?|讲一?讲|谈一?谈|说一?说|聊一?聊|[讲谈说聊]一?下)"
    r"|(?:(?:could|can|would) you )?(?:please )?(?:describe|explain|design|implement|compare|discuss)", re.I
)

_SPLIT_PREFIX = re.compile(
    r"(?:尤其是|特别是|而不是|具体来说是|举个例子来说|主要包括|分别是|"
    r"(?:介绍|说说|讲讲|谈谈|分享|聊聊|描述).{0,20}(?:参与|做过|负责|接触过|使用过|遇到过)的|"
    r"^[那在]*[你您]们?.{0,18}(?:项目|经历|工作|实习|测试)(?:当中|里|中))$"
)


def split_prefix(text: str) -> bool:
    """Keep a narrowly scoped incomplete topic across consecutive ASR items."""
    return bool(_SPLIT_PREFIX.search(text.rstrip("，,。！？!?；;：:.、… ")))


def unfinished_question(text: str) -> bool:
    """Block obvious fragments without excluding short follow-ups like 'Why?'."""
    phrase = text.strip().rstrip("，,。！？!?；;：:.、… ").strip()
    if (not phrase or phrase in {"吗", "呢"} or scenario_lead_in(phrase)
            or _OPEN_END.search(phrase) or split_prefix(phrase)):
        return True
    last = re.split(r"[，,。！？!?；;：:\n]", phrase)[-1].strip()
    return bool(_BARE_REQUEST.fullmatch(last) or is_list_heading(last))


# In an uninterrupted ASR item even the separator before a reply can be lost.
_REPLY_START = re.compile(
    r"我(?:会先|一般会|通常会|之前参加|(?:当时|之前|主要)(?:负责|做过|使用|用过|参与))"
    r"|\s+(?:I|we) (?:would|usually|used|worked|started)\b", re.I
)


def complete_preview(text: str, *, final=False) -> str:
    """Require a real request, with or without sentence-final punctuation."""
    if not text or len(text) > 8000:
        return ""
    if final and re.search(r"[？?]", text) and unfinished_question(text):
        # A second clause may trail off after an independently complete ask.
        first = re.split(r"(?<=[？?])", text, maxsplit=1)[0]
        if first != text and not unfinished_question(first):
            return complete_preview(first)
    _, question = classify_utterance(text)
    if not question:
        return ""
    # A dangling supplement may have been omitted by the role classifier.
    tail = text.partition(question)[2].strip(" ，,。！？!?；;：:.、…")
    if tail and unfinished_question(tail) and classify_utterance(tail)[0] != "candidate":
        return ""
    question = _REPLY_START.split(question, 1)[0].strip()
    # ASR can attach a short echo of a named tool from the candidate's
    # reply. Preserve new questions and substantive extra conditions.
    head, mark, tail = question.rpartition("？")
    echo = re.sub(r"\s+", "", tail).strip("，,。 .").lower()
    if mark and re.fullmatch(r"[a-z][a-z0-9+#.-]{1,22}", echo) and echo in re.sub(r"\s+", "", head).lower():
        question = head + mark
    if unfinished_question(question):
        return ""
    # "有没有涉及到像一些…，比如…，或者…" is often emitted across
    # several temporary sentences. Wait for a closing cue or the actual final.
    if (not final and re.search(r"(?:有没有|是否|能否|是不是).{0,32}(?:比如|例如|像一些|类似|或者)", question)
            and not re.search(r"[吗呢][。.!！?？]*$|[?？]$", question)):
        return ""
    for _, phrase in _clauses(question):
        phrase = _LIST_INTRO.sub("", phrase, count=1).lstrip()
        phrase = _LIST_MARKER.sub("", phrase, count=1)
        if _ASK.search(phrase) or _DIRECT.match(phrase):
            return question
    if final and re.search(r"你(?:所)?(?:发现|遇到)过最.{1,5}的问题", question):
        return question
    if final and question.endswith(("？", "?")) and re.search(r"你知道吧|你知道不|还是|[嘛吧]？$", question):
        return question
    return ""


def mixed_question(text: str) -> str:
    """A closed request followed by an explicit reply in the same ASR item."""
    boundary = re.search(r"[?？]", text)
    if not boundary:
        return ""
    tail = text[boundary.end():].lstrip(" ，,嗯啊呃")
    if not re.match(r"(?:是的|对的|没错|做过|没有[。！]|[^，。？！?]{0,14}[，,]?我(?:们|也|是|会|主要|之前|做|用|负责))", tail):
        return ""
    return complete_preview(text[:boundary.end()], final=True)


def confirmation_topics(text: str) -> frozenset[str]:
    """Recognize a repeated yes/no check, never a request for details."""
    if len(text) > 120 or "\n" in text:
        return frozenset()
    compact = re.sub(r"[\s，,。！？!?、]", "", text.lower())
    names = re.findall(r"[a-z][a-z0-9+#.-]{1,30}", compact)
    if not names or len(names) > 3:
        return frozenset()
    stripped = re.sub(r"[a-z][a-z0-9+#.-]{1,30}", "", compact)
    if not re.fullmatch(r"(?:那么|那|就是|像|这种|这些|啊|你|们|有|没有|和|或|者|一个|以及)*"
                        r"(?:接触过|听过|听说过|了解过)(?:吗|呢|没有)?", stripped):
        return frozenset()
    return frozenset(names)


def scenario_lead_in(text: str) -> bool:
    """An interviewer may pause between a hypothetical setup and the task."""
    if re.match(r"^(?:[嗯啊呃那，, ]|然后)*(?:你|您)对.{2,40}(?:测试|方面|技术|产品|项目|系统)[。.？?]?$", text):
        return True
    return (bool(re.match(r"^(?:那(?:么)?|好[的，,]*)?(?:如果|假如|假设|比如说?给你)", text))
            and not re.search(r"[?？]|[吗呢][。！]?$|如何|(?<!不)怎么|怎样|什么|哪些|哪一|是否|能否|请你", text))


def classify_utterance(text: str) -> tuple[str, str]:
    """Return the likely role and only the text worth answering automatically."""
    if re.match(r"^[呃啊嗯，, ]*我想问一下[，, ]*(?:这边|贵司|贵公司|咱们公司|入职)", text):
        return "candidate", ""
    if re.match(r"^(?:现在|然后现在|那现在).{0,6}(?:在职|离职)状态(?:是|啊|呀)?[。？?]?$", text):
        return "interviewer", text
    if re.match(r"^(?:OK[，, ]*)?你(?:所)?(?:发现|遇到)过最.{1,5}的问题[。？?]?$", text, re.I):
        return "interviewer", text
    if re.search(r"我(?:记不太清|记不清|不太记得)", text) and not re.search(r"[？?]|你|您", text):
        return "candidate", ""
    questions = []
    context = []
    answering = asking = saw_answer = after_preface = answer_list = False
    for part, phrase in _clauses(text):
        # ASR may omit the colon or pause after a question count.
        heading = _LIST_INTRO.match(phrase)
        if heading:
            phrase = phrase[heading.end():].lstrip()
            after_preface = True
            answering = asking = answer_list = False
            if not phrase:
                context.append(part)
                continue
        marker = _LIST_MARKER.match(phrase)
        if marker and not (marker.end() == len(phrase) and part.endswith(("?", "？"))):
            phrase = phrase[marker.end():]
            # "第一，如何..." can be part of a preceding "我考虑了两点".
            if answer_list:
                answering = True
            if not phrase:
                context.append(part)
                continue
        intro = _PREFACE.match(phrase)
        if intro and intro.end() == len(phrase):
            context.append(part)
            after_preface = True
            answering = asking = answer_list = False
            continue
        asks_employer = _REVERSE.match(phrase) or (
            (intro or after_preface or answer_list) and _EMPLOYER.match(phrase, intro.end() if intro else 0))
        after_preface = False
        if phrase.endswith("的话呢") and not part.endswith(("？", "?")):
            context.append(part)
        elif _ACK.fullmatch(phrase):
            context.clear()
        elif asks_employer or (_SELF.match(phrase) and not _SETUP.match(phrase)):
            # Don't turn “我先分析，为什么会超时” into another question.
            answering = saw_answer = True
            answer_list = bool(asks_employer or marker or _REPLY_LIST.search(phrase))
            asking = False
            context.clear()
        elif not answering or phrase.startswith(("你", "您", "请", "那你")) or (answer_list and _DIRECT.match(phrase)):
            answering = False
            if asking or _DIRECT.match(phrase) or _ASK.search(phrase) or part.endswith(("?", "？")):
                questions.extend(context)
                context.clear()
                questions.append(part)
                asking = True
                answer_list = False
            elif not (saw_answer and phrase.startswith(("主要用", "主要负责", "主要做"))):
                context.append(part)
        else:
            context.clear()
        if not part.endswith(("，", ",", "：", ":")):
            answering = asking = False
    if questions:
        return "interviewer", "".join(questions).strip().rstrip("，,")
    return ("candidate" if saw_answer else "unknown"), ""
