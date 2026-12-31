import unittest

from interview_copilot.questions import classify_utterance, is_acknowledgement


class SharedMicrophoneTests(unittest.TestCase):
    def test_consecutive_prompts_keep_lead_in_order_and_context(self):
        for text in (
            "我想问你两个问题。第一，项目的难点是什么？第二，你是怎么解决的？",
            "还有，讲讲你如何做压测。再一个，结果怎么样？",
            "第二个问题是，你们怎么保证幂等？",
            "我有两个问题：第一，假设服务挂了，你如何排查？第二，怎么恢复？",
            "首先介绍一下你的主要工作。然后说说你遇到的挑战。",
            "一、介绍你的项目。二、讲讲你承担的角色。三、分享一个比较难的案例。",
            "第一问是如何限流 第二问是如何降级 第三问是怎么恢复服务",
            "我有两个问题 第一你的优势是什么 第二你做过什么项目",
            "I have two questions. First, walk me through your project. Second, tell me about a challenge.",
            "I have a couple of questions: first describe your role. Next explain the trade-offs.",
            "First describe the architecture. Second discuss the failure modes.",
            "I have two questions first describe the architecture then explain the data flow",
            "What was your role? And tell me about the risks.",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("interviewer", text))

    def test_question_count_alone_waits_for_the_actual_prompt(self):
        for text in ("我想问你两个问题。", "我还有几个问题。", "我的第一个问题是", "第二个问题，",
                     "I have two questions.", "I've got a few questions for you.", "First question:"):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("unknown", ""))

    def test_consecutive_prompts_skip_replies_and_acknowledgements(self):
        for text, expected in (
            ("第一，项目的难点是什么？我主要负责后端。嗯，第二，你怎么解决的？",
             "第一，项目的难点是什么？第二，你怎么解决的？"),
            ("一、介绍你的项目。二、讲讲团队分工。好的。第一，我负责服务端。第二，我们还做了监控。",
             "一、介绍你的项目。二、讲讲团队分工。"),
            ("你做过什么 我做过商城项目 你是用什么技术栈 我用了Java", "你做过什么 你是用什么技术栈"),
            ("第一你们如何做监控 然后我主要负责监控", "第一你们如何做监控"),
            ("First describe your role. I managed a team. OK. Next explain the outcome.",
             "First describe your role. Next explain the outcome."),
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("interviewer", expected))

    def test_enumerated_answers_and_questions_for_employer_are_not_prompts(self):
        for text in (
            "第一，我负责架构设计。第二，我也参与了如何落地的讨论。",
            "我主要考虑两点。第一，如何识别风险。第二，如何监控。",
            "我有两个问题。第一，贵司有培训吗？第二，晋升制度是什么？",
            "我想问两个问题，贵司怎么调薪？还有你们公司有班车吗？",
            "First I investigated why it failed. Second I worked on how to fix it.",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("candidate", ""))

    def test_requests_and_scenario_preambles(self):
        for text in (
            "请结合一个具体的项目谈谈你的贡献", "能分享一下失败的经历", "请写一段代码反转链表",
            "我想请你简单介绍一下自己", "我想听听你对这个方案的看法", "我们来聊聊你的毕业设计",
            "我看你简历上写了 Redis。假设缓存失效了，你会怎么做？",
            "我想问一下，遇到过哪些困难？", "请问，你如何看待加班？",
            "我给你一个场景，如果用户量激增，怎么保证服务可用？",
            "我们来看下一道题，给你两个链表，如何判断它们相交？",
            "主要负责什么工作？", "举一个你解决复杂技术难题的例子", "请简单的介绍一下你自己",
            "I'd like you to explain the design.", "Talk me through the implementation",
            "I'd like to know how you debug performance issues.", "Let's talk about your thesis.",
            "Share an example of a difficult decision", "I noticed you used Kafka. How did you scale it?",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("interviewer", text))

    def test_candidate_clarifications_and_questions_for_the_employer(self):
        for text in (
            "我想问一下，贵公司的晋升机制是怎样的？", "请问你们公司有培训吗？",
            "想了解一下咱们团队的工作节奏", "贵司这个岗位的主要职责是什么？",
            "您的意思是问我怎么做压测吗？", "不好意思，可以再重复一下问题吗？",
            "我想知道你们公司的招聘流程是什么？", "能再说一遍吗？",
            "我想先确认一下，是否允许使用额外空间？", "我想问一下你们这边还有几轮面试？",
            "Could you repeat the question?", "Can you tell me about your hiring process?",
            "What are the next steps in the interview process?",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("candidate", ""))

    def test_connection_checks_and_incomplete_prefaces_do_not_trigger(self):
        for text in ("你好，能听到我说话吗？", "可以听见吗", "Can you hear me?", "请问", "我想问一下",
                     "下面我来问你几个问题。", "没有什么问题了。"):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("unknown", ""))

    def test_prompts_and_short_followups_even_without_punctuation(self):
        for text in (
            "请你做一个简短的自我介绍", "讲讲你遇到过的最大挑战", "说一下你的优缺点",
            "请先做个简单的自我介绍", "自我介绍一下", "谈一谈项目的难点",
            "能具体讲讲这段实习吗", "能说一下你的项目", "为什么", "那风险呢？", "还有吗", "举个例子",
            "你是怎么做性能优化的", "Redis 缓存失效后如何处理", "项目中负责的模块有哪些",
            "你刚才提到了分布式锁，可以展开讲讲吗？", "假设流量翻倍，你会如何设计限流？",
            "设计一个短链接服务，包括接口和表结构。", "请分别介绍项目。难点是什么？怎么解决的？",
            "Tell me about yourself.", "What was your role", "Why?", "Could you elaborate",
            "Walk us through your last project", "Describe the trade-offs", "How about retries?",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("interviewer", text))

    def test_self_narration_is_not_a_question(self):
        for text in (
            "我叫小张，之前在上海做后端开发。", "我的理解是要先分析问题。", "我当时想的是如何保障一致性",
            "首先我们先分析，为什么会超时，然后再去优化。", "这个问题我的考虑是先加缓存。",
            "我认为这个问题要考虑如何扩容", "我先说说我是怎么做的", "我知道你们怎么解决的",
            "我们聊过这个话题。", "How I did it was by caching the results.",
            "我能举一个例子吗？", "请问贵公司的培养机制是什么？", "我想了解一下贵公司的发展规划",
            "I would first check how much memory we have.", "We considered what to cache.",
            "When I worked in sales, we increased revenue.", "What we did was add a queue.",
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("candidate", ""))

    def test_brief_acknowledgements_and_unfinished_statements(self):
        for text in ("", "  ", "？", "嗯嗯，好的。", "谢谢", "明白了", "这个项目", "好的，没问题。",
                     "你说得对", "请稍等一下", "然后", "Sounds good.", "Right, OK.", "The server is down."):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("unknown", ""))

    def test_filler_only_check_preserves_manual_short_topics(self):
        for text in ("嗯", "好的没问题", "好的，谢谢您。", "谢谢", "对对对", "OK, thanks!", "嗯嗯 好的"):
            with self.subTest(text=text):
                self.assertTrue(is_acknowledgement(text))
        for text in ("锁", "Redis", "为什么", "好的，那问题呢？", "谢谢，下一题", "项目"):
            with self.subTest(text=text):
                self.assertFalse(is_acknowledgement(text))

    def test_mixed_turns_extract_the_prompt(self):
        for text, question in (
            ("我负责的是支付。主要用了 Java。你遇到过哪些难点？", "你遇到过哪些难点？"),
            ("你怎么定位问题的我一般先看日志", "你怎么定位问题的"),
            ("请介绍自己的项目，我主要做后端开发。", "请介绍自己的项目"),
            ("我想问一下，你们公司有什么培训？你如何规划职业发展？", "你如何规划职业发展？"),
            ("Could you repeat the question? Describe a difficult decision.", "Describe a difficult decision."),
            ("我主要做搜索。你们怎么做排序的？嗯，主要是我们自己训练的。", "你们怎么做排序的？"),
            ("嗯，介绍一下你自己。好的，我叫小林。", "介绍一下你自己。"),
            ("我之前负责后端，你当时做了什么？", "你当时做了什么？"),
            ("我主要负责前端那你们怎么优化的", "那你们怎么优化的"),
            ("你是怎么做的我当时主要负责后端", "你是怎么做的"),
            ("你做过哪些项目 我做过订单系统", "你做过哪些项目"),
            ("我做过订单系统 你如何保障一致性", "你如何保障一致性"),
            ("假设服务宕机了。你怎么处理？我会先查看告警。", "假设服务宕机了。你怎么处理？"),
            ("I ran a team. How did you delegate? I used a rota.", "How did you delegate?"),
        ):
            with self.subTest(text=text):
                self.assertEqual(classify_utterance(text), ("interviewer", question))
