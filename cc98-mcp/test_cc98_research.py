"""Regression checks for excerpts, aggregate tools, cache isolation and CLI."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

import cc98_auth as auth
from cc98_cache import PageCache
from cc98_content import parse_content, summarize, linked_topics
from cc98_tools import call_tool
import server


class ContentTests(unittest.TestCase):
    def test_ubb_and_markdown_quotes_separate(self):
        p = parse_content("[quote=abc]A[quote]B[/quote]C[/quote]\n> D\n> E\n[b]F[/b]\n"
                          "<blockquote>G</blockquote>H")
        self.assertEqual(p["content"].split(), ["F", "H"])
        self.assertEqual(set(p["quotes"]), {"ABC", "D\nE", "G"})
        self.assertIn("保留", parse_content("残缺[quote]保留")["content"])

    def test_links_beyond_excerpt_and_attachments(self):
        text = "资料" + " ".join(f"https://file.cc98.org/{i}.png" for i in range(40))
        text += "\n[quote][url=/topic/765/1#3]别人的链接[/url][/quote]"
        text += "\n[url=/topic/9]看这里[/url] 再看https://www.cc98.org/topic/55/2#13。 /topic/9"
        text += "\nhttps://example.org/topic/678 https://cc98.org.not-real.example/topic/66"
        self.assertEqual(linked_topics(text), [9, 55])
        part = summarize({"content": text, "floor": 1}, limit=20)
        self.assertTrue(part["truncated"])
        self.assertIn("https://www.cc98.org/topic/55", part["links"])

    def test_restricted_text_stays_out(self):
        for flags in ({"isDeleted": True}, {"isAllowedOnly": True},
                      {"isPrivate": True}, {"allowedViewers": [1, 2]}):
            row = {"content": "limited", **flags}
            self.assertEqual(summarize(row, limit=50), {})
            result = call_tool("cc98_topic", {"topic_id": 1}, lambda p, q: [row])
            self.assertEqual(result["posts"], [])

    def test_link_normalization(self):
        text = "（https://example.org/a?x=1&amp;y=2） [x](https://example.com/aa_(bb))"
        self.assertEqual(parse_content(text)["links"],
                         ["https://example.org/a?x=1&y=2", "https://example.com/aa_(bb)"])


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = PageCache(ttl=5, max_pages=2)
        self.identity = Mock(return_value="first")
        self.fetch = Mock(return_value=[{"id": 1, "content": "ok", "userName": "redacted"},
                                        {"content": "restricted", "isAllowedOnly": True}])
        self.read, self.stats = self.cache.reader(self.fetch, self.identity)

    def test_isolated_anonymous_snapshot_and_change_of_grant(self):
        posts = self.read("page", {})
        self.assertNotIn("redacted", str(posts))
        self.assertNotIn("restricted", str(posts))
        posts[0]["content"] = "changed"
        self.assertEqual(self.read("page", {})[0]["content"], "ok")
        self.assertEqual(self.stats, {"fetchedPages": 1, "reusedPages": 1})
        self.identity.return_value = "second"
        self.read("page", {})
        self.assertEqual(self.fetch.call_count, 2)
        self.identity.side_effect = auth.CC98Error("需要重新授权")
        with self.assertRaises(auth.CC98Error):
            self.read("page", {})

    def test_expiry_and_bypass(self):
        with patch("cc98_cache.time.monotonic", side_effect=[0, 2, 4, 9]):
            self.read("page", {})
            self.read("page", {})
            uncached, _ = self.cache.reader(self.fetch, self.identity, fresh=True)
            uncached("page", {})
            self.read("page", {})
        self.assertEqual(self.fetch.call_count, 3)

    def test_capacity_and_failures(self):
        for offset in [0, 10, 20, 0]:
            self.read("page", {"from": offset})
        self.assertEqual(self.fetch.call_count, 4)
        self.assertEqual(len(self.cache.pages), 2)
        self.fetch.side_effect = RuntimeError("unexpected")
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.read("unavailable", {})
        self.assertEqual(self.fetch.call_count, 6)


class IntegrationTests(unittest.TestCase):
    def test_restricted_metadata_survives_projection(self):
        rows = [[{"content": "restricted body", "id": 2, "floor": 1}],
                {"id": 1, "title": "restricted title", "allowedViewers": [123]}]
        with patch.object(auth, "get_json", side_effect=rows), patch.object(
                auth, "cache_identity", return_value="test"), patch.object(server, "_CACHE", PageCache()):
            result = server._call("cc98_read_many", {"topic_ids": [1]})
            self.assertNotIn("restricted", str(result))
            self.assertTrue(json.loads(result["content"][0]["text"])["partial"])

    def test_cache_and_related(self):
        def fake(path, params):
            if path == "/topic/1":
                return {"id": 1, "title": "测试", "replyCount": 0}
            if path == "/Topic/1/post":
                return [{"id": 2, "floor": 1, "isLZ": True,
                         "content": "原文 [url=/topic/1]自己[/url] [url=/topic/9]关联帖[/url]"}]
            raise ValueError(path)
        with patch.object(auth, "get_json", side_effect=fake), patch.object(
                auth, "cache_identity", return_value="test"), patch.object(server, "_CACHE", PageCache()):
            result = server._call("cc98_read_many", {"topic_ids": [1], "hot": False})
            data = json.loads(result["content"][0]["text"])
            self.assertEqual(data["topics"][0]["relatedTopics"], [{"id": 9, "sourceFloor": 1}])
            f = server._call("cc98_find", {"topic_id": 1, "keywords": ["原文"]})
            self.assertEqual(json.loads(f["content"][0]["text"])["cache"]["reusedPages"], 1)
            invalid = server._call("cc98_find", {"topic_id": 1, "fresh": "true"})
            self.assertTrue(invalid["isError"])

    def test_query_cli_discovery_and_bad_input(self):
        launch = [sys.executable, "-E", "-s", "-B", str(Path(__file__).with_name("query.py"))]
        self.assertEqual(len(json.loads(subprocess.check_output([*launch, "--list"]))), len(server.TOOLS))
        for cmd, body in (("cc98_search", b"[]"), ("cc98_write", b"{}"), ("cc98_topic", b"{bad")):
            p = subprocess.run([*launch, cmd], input=body, capture_output=True)
            self.assertEqual(p.returncode, 2)
            self.assertFalse(p.stderr)
