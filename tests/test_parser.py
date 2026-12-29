import unittest

from homevoice.parser import parse


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.aliases = {
            "客厅灯": ["fake_living"],
            "书房空调": ["fake_ac"],
            "玄关灯": ["fake_entry"],
            "台灯": ["fake_a", "fake_b"],
        }

    def test_controls(self):
        for text, device, action in [
            ("打开客厅灯", "fake_living", "on"),
            ("把客厅灯关掉", "fake_living", "off"),
            ("关闭书房空调", "fake_ac", "off"),
            (" 请帮我把书房空调打开。 ", "fake_ac", "on"),
            ("关玄关灯！", "fake_entry", "off"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse(text, self.aliases), ("control", device, action))

    def test_generic_light_requires_exact_configuration(self):
        for text, action in [("开灯", "on"), ("关灯", "off")]:
            with self.subTest(text=text):
                self.assertEqual(parse(text, self.aliases), ("clarify", None, None))
                self.assertEqual(parse(text, {"灯": ["fake"]}), ("control", "fake", action))

    def test_ambiguous_or_missing(self):
        for text in ["打开台灯", "打开卧室灯", "开客厅", "打开", "关"]:
            with self.subTest(text=text):
                self.assertEqual(parse(text, self.aliases), ("clarify", None, None))
        for ids in [[], [""], ["  "], ["a", "a"]]:
            self.assertEqual(parse("开灯", {"灯": ids}), ("clarify", None, None))
        aliases = {"闭窗帘": ["fake_a"], "窗帘": ["fake_b"]}
        self.assertEqual(parse("关闭窗帘", aliases), ("clarify", None, None))

    def test_negation(self):
        for text in ["别打开客厅灯", "不要关灯", "请勿关闭书房空调", "把客厅灯不要关掉"]:
            with self.subTest(text=text):
                self.assertEqual(parse(text, self.aliases), ("reject", None, None))

    def test_no_execution_outside_grammar(self):
        for text in [
            "打开客厅灯和书房空调", "开灯再关灯", "打开客厅灯，关闭书房空调",
            "如果天黑就打开客厅灯", "打开客厅灯的话", "十分钟后开灯",
            "打开客厅灯？", "能打开客厅灯吗", "把客厅灯关掉好吗",
            "他说打开客厅灯", "打开客厅灯。谢谢", "打开客厅灯关闭书房空调",
            "开关灯", "开灯或关灯", "打开客厅灯\n关灯",
        ]:
            with self.subTest(text=text):
                self.assertIn(parse(text, self.aliases), [
                    ("reject", None, None), ("clarify", None, None), ("chat", None, None)
                ])

    def test_alias_cannot_swallow_extra_commands(self):
        for name in ["客厅灯和书房空调", "客厅灯关灯", "客厅灯吗", "客厅灯，台灯"]:
            with self.subTest(name=name):
                self.assertNotEqual(parse("打开" + name, {name: ["fake"]})[0], "control")

    def test_chat(self):
        for text in ["", "你好", "今天天气怎么样？", "我不开心", "开个玩笑", "今天开会吗",
                     "讲个笑话", "客厅灯"]:
            with self.subTest(text=text):
                self.assertEqual(parse(text, self.aliases), ("chat", None, None))


if __name__ == "__main__":
    unittest.main()
