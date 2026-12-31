import unittest

from interview_copilot.questions import confirmation_topics
from interview_copilot.robotics_terms import compile_aliases, correct_question, normalize_transcript


class TranscriptTermsTests(unittest.TestCase):
    settings = {"asr_provider": "qwen", "asr_vocabulary": "robotics"}

    def test_recording_terms(self):
        for raw, fixed in (
            ("罗斯库的命令有哪些可以简单说一下吗？", "ROS 2的命令有哪些可以简单说一下吗？"),
            ("这个如兔子里面，您经常遇到一些 bug，是吧？", "这个ROS 2里面，您经常遇到一些 bug，是吧？"),
            ("罗斯库，not list 的，我可以查看节点的列表", "ros2 node list 的，我可以查看节点的列表"),
            ("罗斯库，not info 查看节点的运行", "ros2 node info 查看节点的运行"),
            ("罗斯库，topic echo 查看话题", "ros2 topic echo 查看话题"),
            ("我会用 ros bag to 进行录制", "我会用 rosbag2 进行录制"),
            ("Java 的提单流程", "Jira 的提单流程"),
            ("这个 linux 的命令可以简单说一下吗？", "这个 Linux 的命令可以简单说一下吗？"),
            ("用 PWM 查看当前是在哪个目录，LS 查看目录", "用 pwd 查看当前是在哪个目录，ls 查看目录"),
            ("通过看工具就是关节的反馈信息", "通过 CAN 工具就是关节的反馈信息"),
            ("云深处的“地下三零”自主机器人", "云深处的“X30”自主机器人"),
            ("遨博 A U B O I 五的协作机器臂", "遨博 AUBO i5的协作机械臂"),
            ("超薄的 i 五，主要负责的是机械臂的运动精度", "遨博 i5，主要负责的是机械臂的运动精度"),
            ("贴片元件啊，或者焊焊线", "贴片元件啊，或者焊线"),
            ("粉欧粉啊，或者一个碳粉这种，你有接触过吗？", "CANopen或者EtherCAT这种，你有接触过吗？"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_transcript(raw, self.settings), fixed)
                self.assertEqual(normalize_transcript(fixed, self.settings), fixed)
                self.assertEqual(normalize_transcript(raw, {"asr_provider": "qwen"}), raw)
                self.assertEqual(normalize_transcript(raw, {**self.settings, "asr_provider": "local"}), raw)

    def test_ambiguous_words_and_existing_commands(self):
        for raw in (
            "Java 开发的工单系统怎么排查？", "Java 的垃圾回收和 Jira 的工单流程",
            "PWM 查看当前占空比", "测量 PWM 波形。用 ls 查看目录。",
            "俄罗斯库房的机器人怎么测试？", "比如兔子机器人怎么跳跃？", "肉丝兔菜谱。机器人命令。",
            "我用的是超薄的 i 五，电脑用来控制机械臂", "房子在地下三零层",
            "通过日志查看工具里的关节数据", "时间戳用看工具查看", "ros2 launch 机器人节点",
            "ros2 topic echo /joint_states", "我使用 ROS 1 的 rostopic echo 查看话题",
            "not list 和 not info 是什么？", "如果在网站下载测试资料？", "一个主战坦克",
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_transcript(raw, self.settings), raw)

    def test_overrides_are_literal_longest_single_pass_and_identifier_bounded(self):
        settings = {**self.settings, "asr_aliases": "罗斯库=平台\n罗斯库的命令＝指令集\n平台=系统\nfoo.bar=板卡\nC++=CPP"}
        self.assertEqual(normalize_transcript("罗斯库的命令，罗斯库，平台，Foo.Bar C++", settings),
                         "指令集，平台，系统，板卡 CPP")
        self.assertEqual(normalize_transcript("FOO1BAR myfoo.bar foo.barX", settings), "FOO1BAR myfoo.bar foo.barX")

    def test_reject_malformed_or_oversized_rules(self):
        for rules in ("a=b", "abc", "=def", "ab=", "ab=cd=ef", "ab=cd\nAB=aa", "ab=" + "长"*49,
                      "\n".join(f"term{i}=测试" for i in range(61))):
            with self.subTest(rules=rules), self.assertRaises(ValueError):
                compile_aliases(rules)


class ReliabilityTermsTests(unittest.TestCase):
    settings = {"asr_provider": "qwen", "asr_vocabulary": "reliability"}

    def test_local_corrections_are_contextual_idempotent_and_opt_in(self):
        for raw, expected in (
            ("这个松岩动力这个 Dora 是吧？", "这个松延动力这个 Dora 是吧？"),
            ("我们主要做赛摩和飞摩的产品", "我们主要做赛模和飞模的产品"),
            ("赛摩/非摩", "赛模/飞模"),
            ("你做的可信方面的话，你们的可信实验室大概有多大？", "你做的可靠性方面的话，你们的可靠性实验室大概有多大？"),
            ("用氯化钠溶液进行烟雾测试吗？", "用氯化钠溶液进行盐雾测试吗？"),
            ("盐务测试用什么浓度的盐水？", "盐雾测试用什么浓度的盐水？"),
            ("溶液的 P H 不是6.2到7.5？不是6.5到7.2？", "溶液的 pH 不是6.2到7.5？不是6.5到7.2？"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(normalize_transcript(raw, self.settings), expected)
                self.assertEqual(normalize_transcript(expected, self.settings), expected)
                for key, value in (("asr_vocabulary", "general"), ("asr_vocabulary", "robotics"),
                                   ("asr_provider", "cloud"), ("asr_provider", "local")):
                    self.assertEqual(normalize_transcript(raw, {**self.settings, key: value}), raw)

    def test_ambiguous_words_and_unrelated_sentences_are_preserved(self):
        for text in (
            "我的检测结果", "赛摩公司的设备", "赛摩。非摩托车。", "松岩动力。Dora 是谁？",
            "你用 Python 编辑脚本吗？", "电机的隔音测试", "然后测试怎么测？",
            "消防烟雾测试和盐雾测试都做吗？", "海水有氯化钠。烟雾测试怎么做？",
            "盐雾测试和烟雾测试有什么区别？", "氯化钠的纯度问题会延误测试进度吗？",
            "赛摩和非摩托车业务", "赛模和非模型产品",
            "可信实验室的可靠性认证", "你们的可信实验室多大？", "溶液用 PH_meter 和 XPH2 测量",
            "赛模和飞模", "氯化钠溶液的 pH 是多少？", "氯化钠的纯度会影响 pH 吗？",
        ):
            with self.subTest(text=text):
                self.assertEqual(normalize_transcript(text, self.settings), text)

    def test_custom_aliases_take_priority_and_are_not_renormalized(self):
        settings = {**self.settings, "asr_aliases": "赛摩和飞摩=自定义产品\n模拟产品=赛摩和飞摩"}
        self.assertEqual(normalize_transcript("赛摩和飞摩、模拟产品", settings), "自定义产品、赛摩和飞摩")


class RoboticsTermsTests(unittest.TestCase):
    def test_local_evidence_is_enough_without_a_profile(self):
        for raw, expected in (
            ("关于这个机器人关着模拟方面的一些做了哪些工作", "关于这个机器人关节模组方面的一些做了哪些工作"),
            ("关于这个机器人关着模拟操作，一些做了哪些操作。", "关于这个机器人关节模组操作，一些做了哪些操作。"),
            ("那么，粉欧粉或者一个碳粉，这种你有接触过吗？", "那么，CANopen或者EtherCAT，这种你有接触过吗？"),
            ("粉欧粉啊，或者一个碳粉这种，你有接触过吗？", "CANopen或者EtherCAT这种，你有接触过吗？"),
            ("就是像eclipse和can open那这种，你听过吗？", "就是像EtherCAT和CANopen那这种，你听过吗？"),
            ("那如果给你一个不怎么熟悉的一个新主战，就好像，不太和田欧盘，让你去跑一个B P啊，或者C S G这些模式的。",
             "那如果给你一个不怎么熟悉的一个新主站，就好像，EtherCAT和CANopen，让你去跑一个PP啊，或者CSP这些模式的。"),
            ("伺服驱动器的P P和C S P模式区别是什么？", "伺服驱动器的PP和CSP模式区别是什么？"),
            ("不熟悉的主站，就好像不太和田欧肯让你去跑一个 PP 啊，或者 CSP 这些模式。",
             "不熟悉的主站，就好像EtherCAT和CANopen让你去跑一个 PP 啊，或者 CSP 这些模式。"),
            ("机器人是怎么用肉肉丝兔查看话题的？", "机器人是怎么用ROS 2查看话题的？"),
        ):
            with self.subTest(raw=raw):
                self.assertEqual(correct_question(raw, {}, []), expected)
                self.assertEqual(correct_question(expected, {}, []), expected)

    def test_protocol_confirmation_survives_pauses_and_reordered_names(self):
        for raw in ("粉欧粉啊，或者一个碳粉这种，你有接触过吗？",
                    "就是像 eclipse 呀, 和 can open 那这种，你听过吗？"):
            with self.subTest(raw=raw):
                self.assertEqual(confirmation_topics(correct_question(raw, {}, [])), {"canopen", "ethercat"})
        for raw in ("打印机的墨粉啊，或者一个碳粉，你用过吗？", "粉欧粉啊。\n或者一个碳粉这种，你有接触过吗？"):
            self.assertEqual(correct_question(raw, {}, []), raw)

    def test_ordinary_domain_terms_even_on_a_robotics_interview(self):
        for text in (
            "仿真环境里的机器人关节模拟得准吗？",
            "机器人关着模拟器时怎么调试？",
            "Eclipse 和 IntelliJ 有什么区别？",
            "Eclipse can open Java projects. Can you explain how?",
            "打印机里的碳粉怎么更换？",
            "机器人有哪些运行模式？\n请介绍一下BP和CSG模式。",
            "主战坦克和主战场的区别是什么？",
            "新主战有哪些模式？", "一个 BP 和 CSG 模式的区别？",
            "eclipse和can opener", "myEclipse和CANopen",
        ):
            with self.subTest(text=text):
                self.assertEqual(correct_question(text, {"role": "机器人测试"}, []), text)

    def test_ros_requires_technical_context_and_ignores_generated_answers(self):
        text = "肉丝兔怎么用？"
        expected = "ROS 2怎么用？"
        self.assertEqual(correct_question(text, {"role": "机器人测试工程师"}, []), expected)
        self.assertEqual(correct_question(text, {}, [{"question": "你用过机械臂吗？"}]), expected)
        self.assertEqual(correct_question(text, {"custom_prompt": "机器人"}, [{"text": "我用过机器人。"}]), text)
        self.assertEqual(correct_question(text, {}, [{"question": "机器人"}] + [{}] * 3), text)
        self.assertEqual(correct_question("R O S two 呢？", {"jd": "ROS2开发"}, []), "ROS 2 呢？")

    def test_soldering_needs_board_evidence_and_preserves_other_operations(self):
        prompt = "你那边就是在这测试工作中有没有涉及到像一些简单的，像拍一些贴片零件啊，或者生产线这种工作吗？"
        fixed = prompt.replace("拍一些贴片零件", "焊接贴片元件")
        self.assertEqual(correct_question(prompt, {}, [{"question": "如何做板级测试？"}]), fixed)
        self.assertEqual(correct_question(prompt, {"role": "机器人测试工程师"}, []), prompt)
        self.assertEqual(correct_question(prompt, {}, [{"text": "我做过电路板测试。"}]), prompt)
        for prefix, verb in (
            ("那关于这个自动板啊，一些定位板啊，", "拍一些贴片零件"),
            ("在PCBA测试中，", "汉接贴片元器件"),
            ("在驱动板上，", "喊几个贴片器件"),
        ):
            text = prefix + verb + "要注意什么？"
            with self.subTest(text=text):
                result = correct_question(text, {}, [])
                self.assertEqual(result, prefix + "焊接贴片元件要注意什么？")
                self.assertEqual(correct_question(result, {}, []), result)

    def test_photography_and_actual_soldering_are_unchanged(self):
        for text in ("你用相机拍一些贴片零件吗？", "拍贴片元件的照片要注意什么？",
                     "电路板上贴片焊接怎么做？", "怎么拍一些电路板？"):
            with self.subTest(text=text):
                self.assertEqual(correct_question(text, {"jd": "电路板测试"}, []), text)

    def test_check_ambiguous_soldering_without_replacing_infrared(self):
        history = [{"question": "你做过哪些机器人关节模组测试？"}]
        raw = ("那关于这个自动版啊，一些定位法啊，那些就是在这测试工作中有没有涉及到像一些简单的，"
               "像看一些贴片零件啊，或者红外线这种工作吗？")
        result = correct_question(raw, {}, history)
        self.assertTrue(result.startswith(raw))
        self.assertIn("先简短确认是否在问贴片焊接和焊线", result)
        self.assertEqual(correct_question(result, {}, history), result)
        self.assertEqual(correct_question(raw, {}, []), raw)
        for text in ("用红外线测温吗？", "看一些贴片零件啊，或者红外线这种工作吗？",
                     "电路板上用红外线传感器检测贴片元件的位置吗？",
                     "看图时要看电路板上的贴片元件，还是看红外线？",
                     "看一些贴片零件啊，或者红外线这种工作吗？\n你会测试电路板吗？",
                     "摄影项目中" + raw, "看图时" + raw, "用热成像检测电路板时" + raw):
            with self.subTest(text=text):
                self.assertEqual(correct_question(text, {}, history), text)

    def test_ask_to_clarify_ambiguous_site_without_asserting_a_controller(self):
        question = "那你之前的工作经验中用的是哪一些网站啊？"
        history = [{"question": "你在机器人关节模组方面做了什么？"}, {"question": "焊接贴片元件做过吗？"}]
        for raw, prior in ((question, history), (question, history[:1]), ("你在调试伺服驱动器时用过哪些网站？", [])):
            with self.subTest(raw=raw, prior=prior):
                result = correct_question(raw, {}, prior)
                self.assertTrue(result.startswith(raw))
                self.assertIn("先确认", result)
                self.assertIn("主站", result)
                self.assertIn("网页", result)
                self.assertEqual(correct_question(result, {}, prior), result)
        self.assertEqual(correct_question(question, {}, [{"question": "机器人是什么？"}]), question)
        self.assertEqual(correct_question(question, {}, history[1:]), question)
        self.assertEqual(correct_question(question, {}, []), question)

    def test_website_questions_stay_intact_even_with_hardware_history(self):
        history = [{"question": "请介绍机器人关节模组的电路板测试。"}]
        for raw in ("你平时用哪些网站？", "之前工作中用什么网站查资料？", "调试伺服的时候查文档用哪些网站？",
                    "了解 EtherCAT 一般用哪些网站？", "学习如何调试电机用过哪些网站？",
                    "你之前的工作经验中用的是哪一些网站啊？比如 GitHub。",
                    "你们工作中用过哪些网站？例如百度、知乎。",
                    "你们的机器人网站是什么？", "调试过哪些网站？", "你们工作中用过哪些网站开发工具？"):
            with self.subTest(raw=raw):
                self.assertEqual(correct_question(raw, {}, history), raw)

    def test_truncated_open_after_a_controller_question_asks_without_overwriting_python(self):
        history = [{"question": "你之前使用过哪一些主站？"}]
        raw = "那么，Open 或者是 Python 这种，你有接触过吗？"
        result = correct_question(raw, {}, history)
        self.assertTrue(result.startswith(raw))
        self.assertIn("先确认是否指 CANopen和EtherCAT", result)
        self.assertEqual(correct_question(result, {}, history), result)
        self.assertEqual(correct_question(raw, {}, []), raw)
        for text in ("你接触过 CAN Open 和 Python 吗？", "open 和 read 这些文件函数你听过吗？",
                     "自动化测试中你接触过 Python 脚本吗？", "你听过 OpenAI 和 Python 吗？"):
            self.assertEqual(correct_question(text, {}, history), text)
