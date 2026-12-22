"""Offline multi-topic coverage, continuation, isolation and payload tests."""

import json
from unittest import TestCase, main
from unittest.mock import Mock, patch

import cc98_read_many as many
from cc98_auth import CC98Error


def row(n, **kw):
    return {"id": n + 1000, "floor": n, "content": f"正文{n}", **kw}


def fake_api(path, params):
    if path.startswith("/topic/"):
        return {"id": int(path.split("/")[-1]), "replyCount": 23,
                "title": "工高准备", "time": "2026-01-02", "lastPostTime": "2026-03-01"}
    if path.endswith("/hot-post"):
        return [row(13), row(4), row(24)]
    start = params["from"]
    return [row(i + 1) for i in range(start, min(start + params["size"], 24))]


class ReadMany(TestCase):
    def test_schema_and_preflight(self):
        self.assertEqual(many.TOOL["name"], "cc98_read_many")
        self.assertTrue(many.TOOL["annotations"]["readOnlyHint"])
        request = Mock()
        invalid = [None, {}, {"topic_ids": [0]}, {"topic_ids": []}, {"topic_ids": [1, True]},
                   {"topic_ids": ["1"]}, {"topic_ids": [1] * 7}, {"topic_ids": [2**31]}]
        for key, value in [("hot", 1), ("latest", "yes"), ("from", -1), ("pages", 4),
                           ("pages", True), ("max_chars", 100), ("write", True)]:
            invalid.append({"topic_ids": [1], key: value})
        for args in invalid:
            with self.subTest(args=args), self.assertRaises(ValueError):
                many.run(args, request)
        request.assert_not_called()

    def test_first_pass_and_dedup(self):
        request = Mock(side_effect=fake_api)
        result = many.run({"topic_ids": [7, 5, 7]}, request)
        self.assertFalse(result["partial"])
        self.assertEqual([t["id"] for t in result["topics"]], [7, 5])
        calls = request.call_args_list
        self.assertEqual([c.args[0] for c in calls[:2]], ["/Topic/7/post", "/Topic/5/post"])
        self.assertEqual(len(calls), 8)
        t = result["topics"][0]
        self.assertEqual(t["title"], "工高准备")
        self.assertEqual(t["url"], "https://www.cc98.org/topic/7")
        self.assertEqual(t["pages"][0]["sources"], ["main", "normal"])
        self.assertEqual(t["pages"][0]["floors"], list(range(1, 11)))
        self.assertEqual(t["pages"][2]["from"], 20)
        self.assertEqual([p["floor"] for p in t["posts"][:3]], [1, 13, 24])
        posts = {p["floor"]: p for p in t["posts"]}
        self.assertEqual(len(posts), len(t["posts"]))
        self.assertEqual(len(posts), 15)
        self.assertEqual(posts[13]["offset"], 0)
        self.assertTrue(posts[13]["hot"])
        self.assertFalse(posts[24]["hot"])
        self.assertEqual(posts[24]["offset"], 23)
        self.assertEqual(set(posts[24]["sources"]), {"latest", "hot"})
        self.assertEqual(set(posts[4]["sources"]), {"normal", "hot"})

    def test_offset_and_source_controls(self):
        request = Mock(side_effect=fake_api)
        args = {"topic_ids": [4], "from": 10, "pages": 2, "hot": False, "latest": False}
        t, = many.run(args, request)["topics"]
        self.assertEqual([p["from"] for p in t["pages"]], [0, 10, 20])
        self.assertEqual(t["pages"][0]["unrequested"], 9)
        self.assertEqual([p["offset"] for p in t["posts"]], [0, *range(10, 24)])
        self.assertEqual(request.call_count, 4)
        args["pages"] = 0
        t, = many.run(args, request)["topics"]
        self.assertEqual([p["floor"] for p in t["posts"]], [1])

    def test_short_topic_one_page_and_duplicate_by_id(self):
        def api(path, params):
            if path == "/topic/4":
                return {"title": "测试", "replyCount": 2}
            if path.endswith("/hot-post"):
                return [{"id": 1003, "content": "内容"}]
            return [row(1), row(2), row(3)]

        request = Mock(side_effect=api)
        t, = many.run({"topic_ids": [4]}, request)["topics"]
        self.assertEqual(request.call_count, 3)
        self.assertEqual(len(t["posts"]), 3)
        self.assertEqual(set(t["posts"][1]["sources"]), {"normal", "hot", "latest"})
        self.assertEqual(t["posts"][1]["offset"], 2)

    def test_unreadable_and_invalid_rows_not_returned_or_reindexed(self):
        def api(path, params):
            if path.endswith("/post"):
                return [row(1, isDeleted=True), None, row(3, isPrivate=True),
                        row(4, content="[quote]引文[/quote]新消息 https://www.cc98.org/topic/35")]
            return fake_api(path, params)

        result = many.run({"topic_ids": [1], "hot": False, "latest": False}, api)
        self.assertTrue(result["partial"])
        t, = result["topics"]
        post, = t["posts"]
        self.assertEqual(t["pages"][0]["unreadable"], 3)
        self.assertEqual(post["offset"], 3)
        self.assertEqual(post["sources"], ["normal"])
        self.assertEqual(post["quotes"], ["引文"])
        self.assertNotIn("引文", post["content"])
        self.assertEqual(post["links"], ["https://www.cc98.org/topic/35"])

    def test_partial_failures_do_not_leak_or_hide_other_topics(self):
        def api(path, params):
            if path in ("/topic/2", "/Topic/2/hot-post"):
                raise RuntimeError("PRIVATE")
            if path == "/Topic/1/post":
                return {"body": "PRIVATE"}
            return fake_api(path, params)

        result = many.run({"topic_ids": [1, 2, 3]}, api)
        self.assertTrue(result["partial"])
        self.assertNotIn("PRIVATE", str(result))
        one, two, three = result["topics"]
        self.assertIn("error", one["pages"][0])
        self.assertIn("metadataError", two)
        self.assertIn("error", two["pages"][-1])
        self.assertTrue(two["posts"])
        self.assertEqual(three["posts"][0]["floor"], 1)

    def test_deadline_stops_optional_requests(self):
        request = Mock(side_effect=fake_api)
        with patch.object(many, "time") as clock:
            clock.monotonic.side_effect = [0, 1, 2] + [50] * 12
            result = many.run({"topic_ids": [11, 12]}, request)
        self.assertTrue(result["timedOut"])
        self.assertTrue(result["partial"])
        self.assertEqual(request.call_count, 2)
        for t in result["topics"]:
            self.assertEqual(t["posts"][0]["floor"], 1)
            self.assertIn("metadataError", t)

    def test_authentication_failure_retains_safe_tip_and_stops_batch(self):
        request = Mock(side_effect=CC98Error("HTTP 401，请重新授权"))
        result = many.run({"topic_ids": [7, 8, 9]}, request)
        self.assertEqual(request.call_count, 1)
        self.assertTrue(result["partial"])
        self.assertEqual(result["topics"][0]["pages"][0]["error"], "HTTP 401，请重新授权")
        self.assertIn("已停止", result["topics"][1]["pages"][0]["error"])

    def test_board_specific_denial_does_not_abort_whole_batch(self):
        def api(path, params):
            if path.endswith("/1/post"):
                raise CC98Error("此版面不可见（HTTP 403）")
            return fake_api(path, params)

        one, two = many.run({"topic_ids": [1, 2]}, api)["topics"]
        self.assertIn("403", one["pages"][0]["error"])
        self.assertEqual(two["posts"][0]["floor"], 1)

    def test_restricted_metadata_suppresses_all_posts(self):
        request = Mock(side_effect=[[row(1, content="PRIVATE")], {"id": 1, "isDeleted": True}])
        result = many.run({"topic_ids": [1]}, request)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(result["partial"])
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["topics"][0]["posts"], [])

    def test_empty_main_is_flagged(self):
        request = Mock(side_effect=[[], {"title": "主题", "replyCount": 0}, []])
        result = many.run({"topic_ids": [1]}, request)
        self.assertTrue(result["partial"])
        self.assertIn("主楼", result["topics"][0]["pages"][0]["error"])

    def test_budget_includes_escaped_content_links_and_coverage(self):
        body = '[quote]说明[/quote]' + '"\\模拟' * 1700 + " https://www.cc98.org/topic/99"

        def api(path, params):
            if path.startswith("/topic/"):
                return {"title": "长帖" * 100, "replyCount": 179}
            start = 100 if path.endswith("/hot-post") else params["from"]
            return [row(i + 1, content=body) for i in range(start, start + 10)]

        for cap in (12000, 24000, 48000):
            result = many.run({"topic_ids": list(range(1, 7)), "pages": 3,
                               "from": 20, "max_chars": cap}, api)
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            self.assertLessEqual(len(encoded), cap)
            self.assertTrue(result["partial"])
            for t in result["topics"]:
                self.assertGreater(t["omittedPosts"], 0)
                self.assertEqual(t["posts"][0]["floor"], 1)
                self.assertTrue(t["posts"][0]["truncated"])
                self.assertIn("https://www.cc98.org/topic/99", t["posts"][0]["links"])


if __name__ == "__main__":
    main()
