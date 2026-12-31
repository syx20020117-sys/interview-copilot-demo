"""Local transcript normalization and separate, model-only clarification hints."""
from functools import lru_cache
import re


_JOINT = re.compile(r"(机器人(?:的)?[ \t]*)关着模拟(?=方面|相关|项目|测试|操作|的|[，。！？、\s]|$)")

# These sound-alikes are ordinary words in other fields. Only replace them
# when they form a pair of bus protocols, in either order.
_CAN = r"(?:粉欧粉|田欧盘|can[ \t]*open)"
_ETH = r"(?:碳粉|eclipse|ethercat)"
# Drop fillers around the conjunction so a repeated question has the same
# protocol names even when the first rendering included a spoken pause.
_LINK = r"[ \t]*(?:[啊呀嗯呃][ \t]*)?(?:[，,][ \t]*)?(和|与|或者?|以及|、)[ \t]*(?:一个[ \t]*)?"
_PROTOCOLS = re.compile(
    rf"(?<![a-z0-9_])(?:{_CAN}{_LINK}{_ETH}|{_ETH}{_LINK}{_CAN})(?![a-z0-9_])",
    re.I,
)

# Require a drive/controller AND both position modes in the same sentence.
_DRIVE = re.compile(r"主[站战](?!场|坦克)|伺服|驱动器|EtherCAT|CANopen", re.I)
_MODES = re.compile(
    r"(?<![a-z0-9_])[bp][ \t]*p([ \t]*[啊呀]?[，,]?[ \t]*(?:或者?|和|与|、)[ \t]*)"
    r"c[ \t]*s[ \t]*[gp](?=[ \t]*(?:这些|这两[种个]?|的)?模式)", re.I,
)

_ROS = re.compile(r"(?<![a-z0-9_])(?:肉肉?丝兔|r[ \t]*o[ \t]*s[ \t]*(?:two|二|2))(?![a-z0-9_])", re.I)
_ROBOTICS = re.compile(
    r"机器人|机械臂|关节模组|伺服|机械手|(?<![a-z0-9_])(?:robotics?|ros[ \t]*2|rosbag|rviz|rqt|"
    r"ethercat|canopen)(?![a-z0-9_])", re.I,
)
_BOARD = re.compile(
    r"(?:电路|线路|主控|控制|驱动|开发|定位|自动)板|板级|焊接贴片|贴片焊接|"
    r"(?<![a-z0-9_])(?:pcba?|smt)(?![a-z0-9_])", re.I,
)
_SMD_PART = r"(?:一些|一下|几个)?贴片(?:零件|元器件|元件|器件)"
_SOLDER = re.compile(rf"[拍汉汗喊](?:接)?{_SMD_PART}")
_PHOTO = re.compile(r"拍照|拍摄|摄影|相机|摄像|镜头|图像|照片|视频|图片|视觉|拍卖|看图|图纸")
_AMBIGUOUS_ASSEMBLY = re.compile(
    rf"看{_SMD_PART}[啊呀]?[，,]?(?:或者?|和|、)红外线(?:这种|这类|这些)(?:工作|操作|活)"
)
_OPTICS = re.compile(r"光学|成像|传感|探测|波长|波段|感应|测温|遥控|光源|发射|接收|红外检测")
_ASK_ASSEMBLY = "（请先简短确认是否在问贴片焊接和焊线。）"
_SITE = re.compile(r"用[过了]?的?是?(?:哪一?[些个种]|什么)网站[啊呀吗呢]?(?=[，,。！？!?]|$)")
_WORK = re.compile(r"工作经验|工作中|项目中|测试(?:过程)?[时中]|调试")
_MOTION = re.compile(r"关节模组|运动控制|伺服驱动|工业总线")
_WEB = re.compile(
    r"网页|网络|互联网|网址|官网|前端|浏览|搜索|查[询找阅]|资料|文档|学习|教程|参考|下载|"
    r"论坛|社区|采购|购物|招聘|投递|域名|链接|登陆|登录|电商|网店|百度|知乎|web|https?|github|csdn", re.I,
)
_CLARIFY = "（请先确认“网站”指的是机器人主站、调试工具，还是网页。）"
_BUS_CONTEXT = re.compile(r"主站|从站|工业总线|伺服驱动")
_LONE_OPEN = re.compile(r"(?<![a-z0-9_])open(?=[ ，,、啊]*(?:或者?|和|与|以及|、))", re.I)
_ASK_BUS = "（请先确认是否指 CANopen和EtherCAT，再用假设语气简述两者用途。）"


def _has_context(profile, history, pattern=_ROBOTICS):
    # Avoid both unbounded profile scans and propagating guesses in AI answers.
    for item in history[-3:]:
        if isinstance(item, dict) and pattern.search(str(item.get("question", ""))[:900]):
            return True
    return any(pattern.search(str(profile.get(field, ""))[:6000]) for field in ("role", "jd", "resume"))


def _correct_hardware(text, profile, history):
    if "贴片" in text and not _PHOTO.search(text):
        if _SOLDER.search(text) and (_BOARD.search(text) or _has_context(profile, history, _BOARD)):
            text = _SOLDER.sub("焊接贴片元件", text)
        # "红外线" can be literal. Never replace it with an inferred operation.
        elif (_AMBIGUOUS_ASSEMBLY.search(text) and _ASK_ASSEMBLY not in text
              and not _OPTICS.search(text)
              and (_BOARD.search(text) or re.search(r"自动版|定位法", text))
              and (_ROBOTICS.search(text) or _has_context(profile, history))):
            text += _ASK_ASSEMBLY
    # A website remains a plausible answer even for robotics engineers.
    # Ask for clarification only when the question and topic both point to tools.
    if _SITE.search(text) and _WORK.search(text) and not _WEB.search(text):
        if _DRIVE.search(text) or _MOTION.search(text) or _has_context(profile, history, _MOTION) or (
            (_ROBOTICS.search(text) or _has_context(profile, history))
            and (_BOARD.search(text) or _has_context(profile, history, _BOARD))
        ):
            text += _CLARIFY
    return text


def _correct_drive(match):
    sentence = match.group()
    if not _DRIVE.search(sentence) or not _MODES.search(sentence):
        return sentence
    sentence = _MODES.sub(r"PP\g<1>CSP", sentence)
    sentence = re.sub(r"主战(?!场|坦克)", "主站", sentence)
    return re.sub(r"不太和田欧[盘肯]", "EtherCAT和CANopen", sentence)


def _drive_terms(text):
    text = _JOINT.sub(r"\g<1>关节模组", text)
    text = _PROTOCOLS.sub(
        lambda m: "CANopen" + m[1] + "EtherCAT" if m[1] else "EtherCAT" + m[2] + "CANopen",
        text,
    )
    if "模式" in text:
        text = re.sub(r"[^。！？!?；;\n]+", _correct_drive, text)
    return text


# These rules apply to spoken text only. Do not manufacture a complete
# command from its explanation, or infer the particular robot from its type.
_ROS_SPOKEN = re.compile(
    r"(?<![a-z0-9_俄比])(?:罗斯[库兔图]|罗丝兔|如兔子(?=里|中)|肉肉?丝兔|"
    r"r[ \t]*o[ \t]*s[ \t]*(?:two|二|2))(?![a-z0-9_])", re.I)
_ROS_CONTEXT = re.compile(
    r"命令|节点|话题|机器人|发布者|订阅|日志分析|中间件|机械臂|(?<![a-z])(?:bug|topic|node|not +(?:list|info)|rosbag)(?![a-z])", re.I)
_ROS_CMD = re.compile(
    r"ROS 2[ \t]*[，,]?[ \t]*(not|node|topic)[ \t]+(list|info|echo|hz|bw)(?![a-z0-9_])", re.I)
_BAG = re.compile(r"(?<![a-z0-9_])ros[ \t]*bag[ \t]*(?:to|two|2|二)(?![a-z0-9_])", re.I)
_JIRA = re.compile(r"(?<![a-z0-9_])(?:java|jira|吉拉|基拉)(?![a-z0-9_])"
                   r"(?=[ \t]*(?:的)?(?:提单流程|提单步骤|缺陷跟踪平台))", re.I)
_PWD = re.compile(r"(?<![a-z0-9_])p[ \t]*w[ \t]*[md](?![a-z0-9_])"
                  r"(?=[ \t]*(?:命令)?(?:来)?(?:查看|显示|打印)(?:当前|现在)[^，,。！？]{0,12}(?:目录|路径))", re.I)
_CAN_TOOL = re.compile(r"(通过|用(?:那个)?)[看抗康](?=工具[^，,。！？]{0,14}(?:关节|报文|总线|帧数据))")
_AUBO = re.compile(r"(?<![a-z0-9_])a[ \t]*u[ \t]*b[ \t]*o[ \t-]*i[ \t]*[五5](?![a-z0-9_])", re.I)
_X30 = re.compile(r"(?:地下三零|[叉差]三零|x[ \t]*(?:三零|30))(?![a-z0-9_])", re.I)


def _ros_command(match):
    group, action = (part.lower() for part in match.groups())
    if group != "topic" and action not in {"list", "info"}:
        return match.group()
    return "ros2 " + ("node" if group == "not" else group) + " " + action


def _spoken_sentence(match):
    # Keep context within one utterance even when the recognizer merged turns.
    text = match.group()
    if _ROS_CONTEXT.search(text) and not re.search(r"兔肉|菜谱|养殖|餐厅|火锅", text):
        text = _ROS_SPOKEN.sub(lambda m: m[0] if m[0] == "ros2" else "ROS 2", text)
        text = _ROS_CMD.sub(_ros_command, text)
    if re.search(r"录制|回放|记录话题|录包", text):
        text = _BAG.sub("rosbag2", text)
    text = _CAN_TOOL.sub(r"\g<1> CAN ", text)
    if "云深处" in text or "绝影" in text:
        text = _X30.sub("X30", text)
    if "机械臂" in text and not re.search(r"处理器|电脑|笔记本|英特尔|CPU", text, re.I):
        text = re.sub(r"超薄的[ \t]*i[ \t]*[五5](?=[，,、 ]|$)", "遨博 i5", text, flags=re.I)
    if "焊" in text and "贴片" in text:
        text = text.replace("焊焊线", "焊线")
    text = _AUBO.sub("AUBO i5", text)
    text = _JIRA.sub("Jira", text)
    text = _PWD.sub("pwd", text)
    if re.search(r"命令|操作系统|登录|终端|目录", text):
        text = re.sub(r"(?<![a-z0-9_])linux(?![a-z0-9_])", "Linux", text, flags=re.I)
        text = re.sub(r"(?<![a-z0-9_])(?:ls|cp|mv|rm|cd|cat|top)(?=[ \t]*(?:命令|查看|是复制|是移动|是删除))",
                      lambda m: m[0].lower(), text, flags=re.I)
    return text.replace("协作机器臂", "协作机械臂")


# Only the reliability preset uses these rules. Keep evidence within a sentence:
# e.g. 赛摩 can be a company name and 烟雾测试 is a real test in its own right.
_SIMULATORS = re.compile(r"赛[模摩姆]([ \t]*(?:和|与|或|以及|[、，,/])[ \t]*)[飞非][模摩](?!托|型)")
_SALT_TEST = re.compile(r"(?:盐务|烟雾)(?=试验|测试)")
_PH = re.compile(r"(?<![a-z0-9_])p[ \t]*h(?![a-z0-9_])", re.I)


def _reliability_sentence(match):
    text = match.group()
    text = _SIMULATORS.sub(r"赛模\1飞模", text)
    if re.search(r"机器人|双足|人形|(?<![a-z0-9_])dora(?![a-z0-9_])", text, re.I):
        text = text.replace("松岩动力", "松延动力")
    if (re.search(r"氯化钠|盐水|盐溶液", text)
            and not re.search(r"消防|烟感|报警|火灾|烟气|盐雾|区别|差异|对比", text)):
        text = _SALT_TEST.sub("盐雾", text)
    if re.search(r"溶液|氯化钠|浓度|酸|碱|盐雾|海水", text):
        text = _PH.sub("pH", text)
    if ("可信实验室" in text and re.search(r"做的可信方面|可靠性|老化测试|寿命测试|盐雾测试", text)
            and not re.search(r"网络|信息安全|可信计算|认证|资质", text)):
        text = text.replace("做的可信方面", "做的可靠性方面").replace("可信实验室", "可靠性实验室")
    return text


@lru_cache(maxsize=8)
def compile_aliases(value: str):
    """Bounded literal aliases. Longest wins, with no recursive replacements."""
    pairs = {}
    for number, line in enumerate(value.splitlines(), 1):
        if not line.strip():
            continue
        left, _, right = line.replace("＝", "=").partition("=")
        left, right = left.strip(), right.strip()
        if not (2 <= len(left) <= 48 and 1 <= len(right) <= 48
                and all(re.fullmatch(r"[\w .+#/-]+", part) and re.search(r"\w", part)
                        for part in (left, right))):
            raise ValueError(f"术语纠错第 {number} 行格式有误，请用“错词=正确写法”。错词至少 2 个字符，两边各限 48 个字符。")
        if left.lower() in pairs:
            raise ValueError(f"术语纠错第 {number} 行的错词重复，请合并后再保存。")
        if len(pairs) >= 60:
            raise ValueError("术语纠错最多支持 60 条。")
        pairs[left.lower()] = right
    if not pairs:
        return None, {}
    def literal(word):
        # Allow Chinese next to ASCII words, but not matches inside identifiers.
        before = r"(?<![a-z0-9_])" if word[0].isascii() else ""
        after = r"(?![a-z0-9_])" if word[-1].isascii() else ""
        return before + re.escape(word) + after
    return re.compile("|".join(literal(w) for w in sorted(pairs, key=len, reverse=True)), re.I | re.ASCII), pairs


def normalize_transcript(text: str, settings: dict) -> str:
    """Correct incoming Qwen text before role detection, preview stability and F2."""
    if settings.get("asr_provider") != "qwen" or not text:
        return text
    vocabulary = settings.get("asr_vocabulary")
    def builtin(part):
        if vocabulary == "robotics":
            return re.sub(r"[^。！？!?；;\n]+", _spoken_sentence, _drive_terms(part))
        if vocabulary == "reliability":
            return re.sub(r"[^。！？!?；;\n]+", _reliability_sentence, part)
        return part
    try:
        pattern, aliases = compile_aliases(settings.get("asr_aliases") or "")
    except ValueError:
        # An invalid hand-edited settings file must not interrupt listening.
        pattern = None
    if pattern is None:
        return builtin(text)
    parts, start = [], 0
    for m in pattern.finditer(text):
        parts.extend((builtin(text[start:m.start()]), aliases[m.group().lower()]))
        start = m.end()
    return "".join(parts) + builtin(text[start:])


def correct_question(text: str, profile: dict, history: list[dict]) -> str:
    """Add context-sensitive hints only to the copy for the answer model."""
    text = _drive_terms(text)
    if _ROS_SPOKEN.search(text) and (_ROBOTICS.search(text) or _has_context(profile, history)):
        text = _ROS.sub(lambda m: m[0] if m[0] == "ros2" else "ROS 2", text)
        text = re.sub(r"[^。！？!?；;\n]+", _spoken_sentence, text)
    # A standalone "Open" after a fieldbus question may have lost its
    # prefix. Keep both original names, even if the second one is Python.
    if (_LONE_OPEN.search(text) and _ASK_BUS not in text
            and re.search(r"接触过|听过|了解过", text)
            and not re.search(r"can\s*open|文件|函数|编程|脚本|代码|开源|接口", text, re.I)
            and (_BUS_CONTEXT.search(text) or _has_context({}, history[-1:], _BUS_CONTEXT))):
        text += _ASK_BUS
    if "贴片" in text or "网站" in text:
        text = "\n".join(_correct_hardware(line, profile, history) for line in text.split("\n"))
    return text
