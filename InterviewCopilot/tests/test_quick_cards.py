"""Synthetic cards only. Matching is independent of profile files and APIs."""
import unittest

from interview_copilot.quick_cards import parse_cards, plan


def card(question, answer, aliases=""):
    return dict(question=question, answer=answer, aliases=aliases, cue="提示", source="模拟资料")


class QuickCardsTests(unittest.TestCase):
    def setUp(self):
        self.force = card("机械手的抓取力怎么测？", "甲", "机械手握力测试方法\n机械手夹力怎么测")
        self.timing = card("机械手响应时间怎么测？", "乙")
        self.profile = {"quick_cards": [self.force, self.timing]}

    def test_legacy_import_with_bom_windows_newlines_and_ordinary_notes(self):
        text = "\ufeff【速答｜浸泡 多久|浸泡 几天】\r\n 暂定两天。 \r\n普通资料\r\n\r\n【速答｜缺少正文】\r\n"
        imported, = parse_cards(text)
        self.assertEqual(imported["question"], "浸泡 多久")
        self.assertEqual(imported["aliases"], "浸泡 几天")
        self.assertTrue(imported["legacy"])
        self.assertEqual(imported["answer"], "暂定两天。")
        for profile in ({"materials": text}, {"quick_cards": [imported]}):
            for question in ("浸泡测试是测多久的？", "需要几天浸泡？"):
                self.assertEqual(plan(profile, question), [(question, imported)])
            self.assertEqual(plan(profile, "浸泡怎么测？"), [("浸泡怎么测？", None)])

    def test_question_order_aliases_and_synonyms(self):
        for q in ("请问机械手的夹持力量如何验证？", "机械手夹力怎么测", "你会如何测量机械手的握力？"):
            with self.subTest(q=q):
                self.assertEqual(plan(self.profile, q), [(q, self.force)])

    def test_two_questions_on_one_line_and_short_followup(self):
        for q in ("机械手抓取力怎么测？机械手响应时间怎么测？",
                  "机械手抓取力怎么测，响应时间呢？",
                  "我有两个问题，第一，机械手抓取力怎么测，第二，机械手响应时间怎么测？",
                  "机械手抓取力怎么测？\n机械手响应时间怎么测？"):
            with self.subTest(q=q):
                self.assertEqual([hit for _, hit in plan(self.profile, q)], [self.force, self.timing])
        self.assertEqual(plan(self.profile, "响应时间呢？"), [("响应时间呢？", None)])

    def test_incomplete_coverage_keeps_both_questions(self):
        q = "机械手抓取力怎么测？多久需要校准一次？"
        self.assertEqual(plan(self.profile, q),
                         [("机械手抓取力怎么测？", self.force), ("多久需要校准一次？", None)])
        self.assertEqual(plan({}, q), [("机械手抓取力怎么测？", None), ("多久需要校准一次？", None)])

    def test_explicit_whole_turn_saved_from_history(self):
        q = "请介绍一下自己？为什么离职？"
        whole = card(q, "完整回答")
        intro, reason = card("自我介绍", "简介"), card("离职原因是什么？", "原因")
        profile = {"quick_cards": [intro, reason, whole]}
        self.assertEqual(plan(profile, q), [(q, whole)])
        self.assertEqual(plan(profile, "请简单介绍一下你自己？为何离开上一家公司？"),
                         [("请简单介绍一下你自己？", intro), ("为何离开上一家公司？", reason)])

    def test_conditions_comparisons_corrections_and_changed_values_do_not_match(self):
        profile = {"materials": "【速答｜抓取力 怎么测】\n甲\n【速答｜1.5 秒 超时】\n乙\n【速答｜IP67】\n丙"}
        for q in ("高温下，抓取力怎么测？", "抓取力和响应时间怎么测？", "抓取力和握力有什么区别？",
                  "我不是问抓取力怎么测，我是问周期。", "不测抓取力怎么测？",
                  "抓取力低于10牛怎么测？", "11.5 秒超时？", "15 秒超时？", "IP670", "IP68和IP67呢？"):
            with self.subTest(q=q):
                self.assertEqual(plan(profile, q), [(q, None)])
        self.assertEqual(plan(profile, "1.5 秒超时？")[0][1]["answer"], "乙")

    def test_matching_uses_current_profile_including_edits_and_legacy_override(self):
        profile = {"materials": "【速答｜抓取力 怎么测】\n旧", "quick_cards": [card("抓取力怎么测？", "新")]}
        q = "抓取力怎么测？"
        self.assertEqual(plan(profile, q)[0][1]["answer"], "新")
        profile["quick_cards"][0]["answer"] = "更新"
        self.assertEqual(plan(profile, q)[0][1]["answer"], "更新")
        self.assertIsNone(plan({}, q)[0][1])
        self.assertEqual(plan({"materials": profile["materials"]}, q)[0][1]["answer"], "旧")

    def test_ambiguous_aliases_do_not_use_list_order_or_silent_legacy_fallback(self):
        first = card("电机转速", "甲", "如何测速")
        second = card("车辆速度", "乙", "如何测速")
        for cards in ([first, second], [second, first]):
            profile = {"quick_cards": cards, "materials": "【速答｜如何测速】\n旧"}
            self.assertEqual(plan(profile, "如何测速？"), [("如何测速？", None)])

    def test_bound_fanout(self):
        q = "机械手的抓取力怎么测？" * 9
        self.assertEqual(plan(self.profile, q), [(q, None)])
        self.assertEqual(plan(self.profile, "   "), [])
