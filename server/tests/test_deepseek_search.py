import unittest

from backends.deepseek_search import lookup_tools, verified_summary


def search_message(text, sources, marks):
    return {
        "content": text,
        "server_tool_calls": [{"calls": [{"status": "completed", "kind": "search", "sources": sources}]}],
        "annotations": [
            {"type": "url_citation", "url_citation": {"url": url, "start_index": start, "end_index": end}}
            for url, start, end in marks
        ],
    }


class DeepSeekSearchTests(unittest.TestCase):
    def test_intent(self):
        self.assertEqual(lookup_tools("你好，讲个笑话"), [])
        self.assertEqual(lookup_tools("播报今天的新闻"), [{"type": "deepseek_web_search"}])
        self.assertIn({"type": "deepseek_read_url"}, lookup_tools("读一下 https://example.org/article"))

    def test_reports_only_statements_covered_by_two_sources(self):
        first = "消息甲经两家核实。"
        second = "消息乙只有一家提及。"
        a, b = "https://a.example.com/doc", "https://b.example.org/doc"
        msg = search_message(
            first + second, [{"url": a}, {"url": b}],
            [(a, 0, len(first)), (b + "#chapter", 0, len(first)), (a, len(first), len(first + second))],
        )
        self.assertEqual(verified_summary(msg), (first + "其余信息暂时无法交叉确认。", 1))

    def test_two_pages_on_same_domain_and_syndication_do_not_count(self):
        text = "消息需要交叉核实。"
        a = "https://news.example.com.cn/one"
        repost = "两份报道采用了完全相同的转载标题"
        for b, title in [
            ("https://m.example.com.cn/two", None),
            ("https://news.other.cn/two", repost),
        ]:
            with self.subTest(b=b):
                sources = [{"url": a, "title": repost}, {"url": b, "title": title}]
                result, count = verified_summary(search_message(text, sources, [(a, 0, len(text)), (b, 0, len(text))]))
                self.assertEqual(count, 0)
                self.assertIn("暂时没找到两处", result)

    def test_sources_without_citations_do_not_count(self):
        text = "消息需要交叉核实。"
        msg = search_message(text, [{"url": "https://example.com/a"}, {"url": "https://example.org/b"}], [])
        self.assertEqual(verified_summary(msg)[1], 0)


if __name__ == "__main__":
    unittest.main()
