import unittest

from interview_copilot.questions import complete_preview, unfinished_question


class RealtimePhraseTests(unittest.TestCase):
    def test_complete_requests_do_not_need_punctuation(self):
        for text in (
            "你怎么处理缓存穿透", "请介绍一下你负责的项目", "你有没有接触过 EtherCAT",
            "假如缓存失效，你会如何排查", "你是怎么解决的", "请做个简单的自我介绍",
            "How would you troubleshoot timeouts", "Tell me about your last project",
            "我有两个问题。第一，为什么用 Redis？",
            "I have two questions. First, describe your role.",
        ):
            with self.subTest(text=text):
                self.assertFalse(unfinished_question(text))
                self.assertEqual(complete_preview(text), text)

    def test_punctuation_does_not_complete_an_unfinished_task(self):
        for text in (
            "你会怎么？", "那你们是如何", "你能不能", "你以前有没有接触过", "比如说",
            "请介绍一下", "你能不能说一下", "如果给你一个陌生的主站……",
            "那如果给你一个不怎么熟悉的主站，让你去跑这些模式。",
            "你怎么做性能测试？比如说", "为什么用 Redis？第二，",
            "你会怎么处理这个问题，尤其是", "你为什么选这个方案而不是",
            "请介绍一下你最近参与的", "你之前做过的项目里",
            "How would you?", "Tell me about", "Could you describe your",
        ):
            with self.subTest(text=text):
                self.assertTrue(unfinished_question(text))
                self.assertEqual(complete_preview(text), "")

    def test_missing_punctuation_between_question_and_reply(self):
        for text, expected in (
            ("你有没有接触过 EtherCAT我之前参加比赛的时候", "你有没有接触过 EtherCAT"),
            ("你怎么处理缓存穿透我一般会先查日志", "你怎么处理缓存穿透"),
            ("你怎么处理超时？我会先看日志", "你怎么处理超时？"),
            ("How did you debug that I used tracing", "How did you debug that"),
        ):
            with self.subTest(text=text):
                self.assertEqual(complete_preview(text), expected)

    def test_no_prompt_from_narration_or_punctuation_alone(self):
        for text in (
            "我会先看日志", "好的", "我有两个问题。", "我之前做过板级测试。",
            "我负责的项目是怎么实现的", "这个项目挺有意思？", "Could you repeat the question?",
        ):
            with self.subTest(text=text):
                self.assertEqual(complete_preview(text), "")

    def test_short_follow_ups_are_not_dangling_clauses(self):
        for text in ("为什么？", "Why?", "怎么做？", "那个方案有什么风险？", "你选哪一个？"):
            with self.subTest(text=text):
                self.assertFalse(unfinished_question(text))

    def test_echo_after_closed_question_excludes_only_repeated_term(self):
        prompt = "你听过 EtherCAT 和 CANopen 吗？"
        self.assertEqual(complete_preview(prompt + "啊，can open。"), prompt)
        self.assertEqual(complete_preview(prompt + "你怎么验证的？"), prompt + "你怎么验证的？")
        self.assertEqual(complete_preview("用过哪一些主站？"), "用过哪一些主站？")

    def test_open_enumeration_can_be_completed_by_final_or_closing_particle(self):
        text = "你有没有做过类似电路板的测试"
        self.assertEqual(complete_preview(text), "")
        self.assertEqual(complete_preview(text, final=True), text)
        self.assertEqual(complete_preview(text + "吗？"), text + "吗？")
        self.assertEqual(complete_preview("有没有涉及到像一些检。", final=True), "")

    def test_scenario_waits_for_the_action_after_an_unfinished_selection(self):
        prefix = "根据你之前的一个测试经验啊，你打算从哪一些"
        for tail in ("", "啊。", "呃", "方面去", "呃方面去"):
            self.assertEqual(complete_preview(prefix + tail), "")
        question = prefix + "呃方面去下手呢？"
        self.assertEqual(complete_preview(question), question)
        self.assertEqual(complete_preview("你平时用的是哪一些？"), "你平时用的是哪一些？")
