"""Offline tests for bounded in-thread searches, using no account or network."""
import json
import unittest
from unittest.mock import Mock, call, patch

from cc98_auth import CC98Error
from cc98_find import TOOL, run


def post(floor, content="无关内容", **extra):
    return {"id": 1000 + floor, "floor": floor, "content": content, **extra}


class FindTests(unittest.TestCase):
    args = {"topic_id": 123, "keywords": ["工高"]}

    def test_descriptor_and_validation_before_request(self):
        self.assertEqual(TOOL["name"], "cc98_find")
        self.assertTrue(TOOL["annotations"]["readOnlyHint"])
        self.assertFalse(TOOL["inputSchema"]["additionalProperties"])
        json.dumps(TOOL, allow_nan=False)
        get = Mock()
        for bad in (None, [], {"keywords": ["工高"]}, {"topic_id": 123},
                    *({**self.args, **invalid} for invalid in [
                        {"topic_id": "../topic"}, {"topic_id": 0}, {"topic_id": True},
                        {"from": -1}, {"from": 2**31}, {"from": False}, {"from": 0.0},
                        {"keywords": []}, {"keywords": "工高"}, {"keywords": ["  "]},
                        {"keywords": [None]}, {"keywords": ["x" * 101]}, {"keywords": ["x"] * 11},
                        {"max_pages": 0}, {"max_pages": 21}, {"match": "regex"},
                        {"author_only": 1}, {"include_quotes": "yes"}, {"limit": 0},
                        {"limit": 31}, {"path": "/other"},
                    ])):
            with self.subTest(args=bad), self.assertRaises(ValueError):
                run(bad, get)
        get.assert_not_called()

    def test_matches_only_own_words_and_retains_offsets(self):
        get = Mock(return_value=[
            post(10, "[quote]工高[/quote]同问"),
            post(11, "> 工高\n同问"),
            post(12, "<blockquote>工高</blockquote>同问"),
            post(13, "[quote]别的内容[/quote]我考过[b]工高[/b]", likeCount=3, time="2026-03-01"),
        ])
        result = run({**self.args, "from": 9}, get)
        get.assert_called_once_with("/Topic/123/post", {"from": 9, "size": 10})
        self.assertEqual(result["scanned"], 4)
        self.assertEqual(result["searched"], 4)
        self.assertEqual(result["matched"], 1)
        self.assertEqual(result["url"], "https://www.cc98.org/topic/123")
        self.assertTrue(result["complete"])
        self.assertIsNone(result["nextFrom"])
        hit, = result["matches"]
        self.assertEqual(hit, {
            "floor": 13, "id": 1013, "from": 12, "offset": 12, "time": "2026-03-01",
            "likeCount": 3, "keywords": ["工高"], "snippet": "我考过工高",
        })

    def test_include_quotes_is_explicit_and_does_not_reveal_hidden_rows(self):
        get = Mock(return_value=[
            post(1, "> 工高", userName="sensitive"),
            post(2, "[quote]工高[/quote]同问"),
            post(3, "工高 sensitive", isDeleted=True),
            post(4, "工高 sensitive", isAllowedOnly=True),
            post(5, "工高 sensitive", allowedViewers=[1]),
            post(6, "工高 sensitive", isPrivate=True),
            post(7, "  "), {"isDeleted": True},
        ])
        result = run({**self.args, "include_quotes": True}, get)
        self.assertTrue(result["includeQuotes"])
        self.assertEqual(result["skippedUnreadable"], 6)
        self.assertEqual(result["readable"], 2)
        self.assertEqual([p["snippet"] for p in result["matches"]], ["> 工高", "[quote]工高[/quote]同问"])
        self.assertNotIn("sensitive", json.dumps(result))

    def test_author_only_uses_forum_marker_even_for_anonymous_posts(self):
        get = Mock(return_value=[
            post(1, "主楼"), post(2, "其他作者", isLZ=False, isAnonymous=True, userId=0),
            post(3, "楼主回复", isLZ=True, isAnonymous=True, userId=0, lastUpdateTime="2026-04-01"),
            post(4, "身份不明", isAnonymous=True, userId=0),
            post(5, "工高", isLZ=True), post(6, "工高", isLZ="false"),
        ])
        result = run({"topic_id": 123, "author_only": True}, get)
        self.assertEqual([p["floor"] for p in result["matches"]], [1, 3, 5])
        self.assertEqual(result["skippedUnknownAuthor"], 2)
        self.assertEqual(result["searched"], 3)
        self.assertTrue(result["matches"][1]["isLZ"])
        self.assertEqual(result["matches"][1]["editedAt"], "2026-04-01")
        self.assertNotIn("userId", json.dumps(result))
        self.assertEqual(run({**self.args, "author_only": True}, get)["matched"], 1)

    def test_literal_case_insensitive_matching_and_late_hit_context(self):
        args = {**self.args, "keywords": [" ACEE ", "Acee", "C++", ".*"]}
        get = Mock(return_value=[
            post(1, "acee"), post(2, "C"), post(3, "C++"),
            post(4, "占" * 25000 + "准备acee实践面和C++，.*" + "尾" * 1000),
            post(5, "[quote]C++[/quote]Acee .*"),
        ])
        self.assertEqual(run(args, get)["matched"], 4)
        result = run({**args, "match": "all"}, get)
        hit, = result["matches"]
        self.assertEqual(hit["floor"], 4)
        self.assertEqual(hit["keywords"], ["ACEE", "C++", ".*"])
        self.assertIn("准备acee实践面和C++，.*", hit["snippet"])
        self.assertLessEqual(len(hit["snippet"]), 258)
        self.assertEqual(args["keywords"][0], " ACEE ")

    def test_resume_mid_page_counts_raw_rows_and_finishes_at_exact_end(self):
        rows = [post(1, "工高", isDeleted=True), post(2, "工高"), post(3), post(4, "工高")]
        get = Mock(side_effect=[rows, rows[2:]])
        args = {**self.args, "limit": 1}
        result = run(args, get)
        self.assertEqual(result["stopReason"], "limit")
        self.assertFalse(result["complete"])
        self.assertEqual(result["scanned"], 2)
        self.assertEqual(result["nextFrom"], 2)
        result = run({**args, "from": result["nextFrom"]}, get)
        get.assert_called_with("/Topic/123/post", {"from": 2, "size": 10})
        self.assertEqual(result["matches"][0]["offset"], 3)
        self.assertEqual(result["stopReason"], "end")
        self.assertIsNone(result["nextFrom"])

    def test_max_budget_and_empty_page(self):
        def page(path, params):
            return [post(params["from"] + i + 1) for i in range(10)]
        get = Mock(side_effect=page)
        result = run({**self.args, "max_pages": 20}, get)
        self.assertEqual(get.call_args_list, [
            call("/Topic/123/post", {"from": n, "size": 10}) for n in range(0, 200, 10)
        ])
        self.assertEqual(result["stopReason"], "page_limit")
        self.assertEqual(result["nextFrom"], 200)
        self.assertEqual(result["searched"], 200)
        self.assertFalse(result["complete"])
        last = run({**self.args, "from": result["nextFrom"]}, Mock(return_value=[]))
        self.assertTrue(last["complete"])
        self.assertIsNone(last["nextFrom"])

    def test_cannot_continue_past_supported_offset(self):
        get = Mock(return_value=[post(1), post(2)])
        result = run({**self.args, "from": 2**31 - 1}, get)
        self.assertEqual(result["stopReason"], "offset_limit")
        self.assertFalse(result["complete"])
        self.assertEqual(result["scanned"], 1)
        self.assertIsNone(result["nextFrom"])

    def test_output_budget_returns_next_unread_offset(self):
        terms = [str(n) * 100 for n in range(10)]
        get = Mock(side_effect=[
            [post(i + n, "".join(terms)) for i in range(1, 11)] for n in (0, 10, 20)
        ])
        result = run({"topic_id": 123, "keywords": terms, "limit": 30}, get)
        self.assertEqual(result["stopReason"], "output_limit")
        self.assertEqual(result["nextFrom"], result["matched"])
        self.assertLess(len(json.dumps(result, ensure_ascii=False)), 18_500)

    def test_failures_do_not_look_like_no_hits_or_leak_transport_details(self):
        for response in (None, {"error": "secret"}, [{"error": "secret"}], [1],
                         [post(1, ["secret"])], [post(1)] * 11,
                         RuntimeError("secret"), CC98Error("授权失效")):
            with self.subTest(response=response), self.assertRaises(CC98Error) as caught:
                run(self.args, Mock(side_effect=[response]))
            self.assertNotIn("secret", str(caught.exception))
        self.assertEqual(str(caught.exception), "授权失效")

    def test_later_failure_preserves_prior_hits_and_resume_offset(self):
        page = [post(1, "工高")] + [post(i) for i in range(2, 11)]
        for problem in (CC98Error("授权失效"), RuntimeError("secret"), {"error": "secret"}):
            with self.subTest(problem=problem):
                result = run(self.args, Mock(side_effect=[page, problem]))
                self.assertEqual(result["stopReason"], "interrupted")
                self.assertTrue(result["error"])
                self.assertFalse(result["complete"])
                self.assertEqual(result["matched"], 1)
                self.assertEqual(result["nextFrom"], 10)
                self.assertNotIn("secret", json.dumps(result))

    def test_avoid_repeated_or_late_requests(self):
        page = [post(i) for i in range(1, 11)]
        result = run(self.args, Mock(return_value=page))
        self.assertEqual(result["stopReason"], "repeated_page")
        self.assertIsNone(result["nextFrom"])
        self.assertFalse(result["complete"])
        self.assertEqual(result["scanned"], 10)
        with patch("cc98_find.time.monotonic", side_effect=[0, 40]):
            result = run(self.args, Mock(return_value=page))
        self.assertEqual(result["stopReason"], "time_limit")
        self.assertEqual(result["nextFrom"], 10)


if __name__ == "__main__":
    unittest.main()
