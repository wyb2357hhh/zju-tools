"""Offline contract tests for the read-only CC98 tools."""
import json
import unittest
from unittest.mock import Mock

from cc98_tools import TOOLS, call_tool


class ReadOnlyTools(unittest.TestCase):
    def test_descriptors(self):
        self.assertEqual({t["name"] for t in TOOLS}, {"cc98_search", "cc98_topic"})
        for tool in TOOLS:
            self.assertTrue(tool["annotations"]["readOnlyHint"])
            self.assertFalse(tool["inputSchema"]["additionalProperties"])
        json.dumps(TOOLS, allow_nan=False)

    def test_search(self):
        get_json = Mock(return_value=[{
            "id": "123", "title": "工高实践面", "boardName": "学习", "replyCount": 12,
            "createdAt": "2025-03-01", "lastReplyTime": "2026-04-05", "hitCount": 0,
            "isAnonymous": True, "userName": "hidden-name",
        }])
        result = call_tool("cc98_search", {"keyword": " 工高 实践 "}, get_json)
        get_json.assert_called_once_with(
            "/topic/search", {"keyword": "工高 实践", "from": 0, "size": 10}
        )
        topic, = result["topics"]
        self.assertEqual(topic["id"], 123)
        self.assertEqual(topic["title"], "工高实践面")
        self.assertEqual(topic["url"], "https://www.cc98.org/topic/123")
        self.assertEqual(topic["time"], "2025-03-01")
        self.assertEqual(topic["lastPostTime"], "2026-04-05")
        self.assertEqual(topic["viewCount"], 0)
        self.assertIsNone(topic["likeCount"])
        self.assertIsNone(result["nextFrom"])
        self.assertNotIn("hidden-name", json.dumps(result))

    def test_search_pagination_counts_raw_rows(self):
        get_json = Mock(side_effect=[
            [{"id": 1, "title": "a"}, {"id": 2, "isDeleted": True}], []
        ])
        args = {"keyword": "ACEE", "from": 20, "size": 2}
        page = call_tool("cc98_search", args, get_json)
        self.assertEqual(len(page["topics"]), 1)
        self.assertEqual(page["nextFrom"], 22)
        page = call_tool("cc98_search", {**args, "from": 22}, get_json)
        self.assertEqual(page["topics"], [])
        self.assertIsNone(page["nextFrom"])

    def test_paginated_posts(self):
        get_json = Mock(return_value=[
            {"floor": 11, "isDeleted": True, "content": "hidden"},
            {"floor": 12, "likeCount": 4, "content": "[url=https://example.org]引用[/url]"},
            {"floor": 13, "content": ""},
        ])
        args = {"topic_id": 25, "from": 10, "size": 3}
        result = call_tool("cc98_topic", args, get_json)
        get_json.assert_called_once_with("/Topic/25/post", {"from": 10, "size": 3})
        post, = result["posts"]
        self.assertEqual(post["offset"], 11)
        self.assertEqual(post["floor"], 12)
        self.assertEqual(post["likeCount"], 4)
        self.assertIn("https://example.org", post["content"])
        self.assertEqual(result["nextFrom"], 13)

    def test_hot_is_paged_locally(self):
        get_json = Mock(return_value=[{"floor": 90, "content": "a"}, {"floor": 8, "content": "b"}])
        args = {"topic_id": 7, "hot": True, "size": 1, "from": 1}
        result = call_tool("cc98_topic", args, get_json)
        get_json.assert_called_once_with("/Topic/7/hot-post", {})
        self.assertEqual(result["posts"][0]["floor"], 8)
        self.assertIsNone(result["nextFrom"])

    def test_long_post_continues_without_data_loss(self):
        body = "工高" * 9000
        rows = [{"floor": n, "content": body} for n in range(1, 11)]
        get_json = Mock(side_effect=[rows, rows[:1], rows[:1]])
        result = call_tool("cc98_topic", {"topic_id": 9}, get_json)
        self.assertLessEqual(sum(len(p["content"]) for p in result["posts"]), 16_000)
        post = result["posts"][0]
        pieces = [post["content"]]
        while post["nextContentFrom"] is not None:
            args = {"topic_id": 9, "size": 1, "from": post["offset"],
                    "content_from": post["nextContentFrom"]}
            post, = call_tool("cc98_topic", args, get_json)["posts"]
            pieces.append(post["content"])
        self.assertEqual("".join(pieces), body)

    def test_invalid_requests_do_not_touch_transport(self):
        get_json = Mock()
        for name, arguments in (
            ("cc98_write", {}),
            ("cc98_topic", None),
            ("cc98_topic", {"topic_id": "../post"}),
            ("cc98_topic", {"topic_id": True}),
            ("cc98_topic", {"topic_id": -1}),
            ("cc98_topic", {"topic_id": 1, "hot": "true"}),
            ("cc98_topic", {"topic_id": 1, "size": 11}),
            ("cc98_topic", {"topic_id": 1, "content_from": 50}),
            ("cc98_search", {"keyword": "  "}),
            ("cc98_search", {"keyword": "x", "size": 21}),
            ("cc98_search", {"keyword": "x", "from": -1}),
            ("cc98_search", {"keyword": "x", "url": "https://example.org"}),
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                call_tool(name, arguments, get_json)
        get_json.assert_not_called()

    def test_unexpected_response_is_not_an_empty_success(self):
        for invalid in (None, {"error": "forbidden"}, ["bad row"], [{"id": 1}]):
            with self.subTest(response=invalid), self.assertRaises(ValueError):
                call_tool("cc98_search", {"keyword": "ACEE"}, Mock(return_value=invalid))


if __name__ == "__main__":
    unittest.main()
