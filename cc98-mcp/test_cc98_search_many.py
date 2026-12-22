"""All search pages and errors come from in-memory fixtures."""

import json
import sys
import unittest
from types import ModuleType
from unittest.mock import Mock, call, patch

from cc98_search_many import TOOL, run


class SafeError(RuntimeError):
    pass


def row(uid, **extra):
    return {"id": uid, "title": f"主题{uid}", **extra}


class MultiSearchTests(unittest.TestCase):
    def setUp(self):
        auth = ModuleType("cc98_auth")
        auth.CC98Error = SafeError
        self.enterContext(patch.dict(sys.modules, {"cc98_auth": auth}))

    def test_schema_and_invalid_arguments(self):
        self.assertEqual(TOOL["name"], "cc98_search_many")
        self.assertTrue(TOOL["annotations"]["readOnlyHint"])
        json.dumps(TOOL)
        client = Mock()
        for args in (
            {"keywords": []}, {"keywords": ["x"] * 11}, {"keywords": ["  "]},
            {"keywords": "single"}, {"keywords": ["x" * 101]}, {"size": True}, {"limit": 51},
            {"boards": "水区"}, {"boards": []}, {"from": {"unknown": 1}},
            {"from": {"X": 2, "x": 1}}, {"from": {"x": -1}}, {"from": {"x": True}},
            {"since": "20260201"}, {"since": "2026-02-29"}, {"until": "2026-02-04T02:00"},
            {"since": "2026-03-02", "until": "2026-03-01"}, {"sort": "magic"},
            {"max_requests": 17}, {"date_field": "auto"}, {"url": "bogus"},
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                run({"keywords": ["x"], **args}, client)
        client.assert_not_called()

    def test_round_robin_dedup_and_matches(self):
        client = Mock(side_effect=[
            [row(1), row(2)], [row(3), row(2)], [row(1)], [],
        ])
        result = run({
            "keywords": [" ACEE ", "acee", "工高  实践", "工高\t实践"],
            "from": {"acEE": 10}, "size": 2, "pages": 10,
        }, client)
        self.assertEqual(client.call_args_list, [
            call("/topic/search", {"keyword": k, "from": f, "size": 2})
            for k, f in [("ACEE", 10), ("工高 实践", 0), ("ACEE", 12), ("工高 实践", 2)]
        ])
        self.assertEqual([t["id"] for t in result["topics"]], [2, 3, 1])
        self.assertEqual(result["topics"][0]["matchedKeywords"], ["ACEE", "工高 实践"])
        self.assertEqual(result["topics"][2]["matchedKeywords"], ["ACEE"])
        self.assertEqual(result["unique"], 3)
        self.assertIsNone(result["nextSearch"])
        self.assertTrue(result["complete"])

    def test_short_page_uses_raw_row_count_not_visible_count(self):
        client = Mock(side_effect=[
            [row(1, isDeleted=True), row(2, isDeleted=True)], [row(3)],
        ])
        result = run({"keywords": ["a"], "size": 2}, client)
        self.assertEqual(result["requests"], 2)
        self.assertEqual(result["topics"][0]["id"], 3)
        self.assertEqual(result["queries"][0]["status"], "exhausted")

    def test_budget_resumes_unserved_keywords_first(self):
        args = {"keywords": ["a", "b", "c"], "size": 1, "max_requests": 2}
        result = run(args, Mock(side_effect=[[row(1)], [row(2)]]))
        self.assertFalse(result["complete"])
        self.assertEqual(result["nextSearch"], {
            "keywords": ["c", "a", "b"], "from": {"c": 0, "a": 1, "b": 1},
        })
        self.assertEqual(result["queries"][2]["status"], "request_limit")
        client = Mock(return_value=[])
        run({**args, **result["nextSearch"]}, client)
        self.assertEqual(client.call_args_list[0].args[1]["keyword"], "c")
        self.assertEqual(client.call_args_list[1].args[1]["from"], 1)

    def test_page_limit_and_repeated_page_stop(self):
        client = Mock(side_effect=[[row(1), row(2)], [row(2), row(1)]])
        result = run({"keywords": ["a"], "size": 2, "pages": 8}, client)
        self.assertEqual(client.call_count, 2)
        self.assertEqual(result["queries"][0]["status"], "repeated_page")
        self.assertIsNone(result["nextSearch"])
        self.assertFalse(result["complete"])
        result = run({"keywords": ["a"], "size": 1, "pages": 1}, Mock(return_value=[row(1)]))
        self.assertEqual(result["queries"][0]["status"], "page_limit")
        self.assertEqual(result["nextSearch"]["from"], {"a": 1})

    def test_date_filter_uses_explicit_field_and_china_calendar(self):
        client = Mock(return_value=[
            row(1, time="2025-01-01", lastPostTime="2026-02-28T16:00:00Z", boardName="ACEE"),
            row(2, time="2026-03-01", lastPostTime="2026-03-01 23:59:59", boardName="ACEE"),
            row(3, time="2026-03-01", lastPostTime="2026-03-01T16:00:00Z", boardName="ACEE"),
            row(4, lastPostTime="bad", boardName="ACEE"), row(5, boardName="ACEE CLUB"),
        ])
        args = {"keywords": ["a"], "since": "2026-03-01", "until": "2026-03-01",
                "boards": ["acee"], "sort": "recent"}
        result = run({**args, "date_field": "last_reply"}, client)
        self.assertEqual([t["id"] for t in result["topics"]], [2, 1])
        self.assertEqual(result["filtered"], {"missingDate": 1, "outsideDate": 1, "board": 1})
        result = run(args, client)
        self.assertEqual([t["id"] for t in result["topics"]], [2, 3])

    def test_sorted_result_slices_and_character_budget(self):
        client = Mock(return_value=[row(1), row(2, replyCount=0), row(3, replyCount=99)])
        args = {"keywords": ["a"], "sort": "replies", "limit": 2}
        first = run(args, client)
        self.assertEqual([t["id"] for t in first["topics"]], [3, 2])
        self.assertEqual(first["nextResultFrom"], 2)
        last = run({**args, "result_from": first["nextResultFrom"]}, client)
        self.assertEqual([t["id"] for t in last["topics"]], [1])
        self.assertIsNone(last["nextResultFrom"])
        client = Mock(return_value=[row(i, title="工" * 300) for i in range(1, 21)])
        result = run({"keywords": [str(i) * 100 for i in range(10)],
                      "limit": 50, "pages": 1, "size": 20}, client)
        self.assertLess(len(result["topics"]), 20)
        self.assertEqual(result["nextResultFrom"], len(result["topics"]))

    def test_first_failure_is_not_a_zero_result_and_no_raw_details_escape(self):
        for error in [SafeError("CC98 限流"), RuntimeError("private-token"), ValueError("private-token")]:
            client = Mock(side_effect=error)
            with self.assertRaises(SafeError) as exc:
                run({"keywords": ["a", "b"]}, client)
            self.assertNotIn("private-token", str(exc.exception))
            if isinstance(error, SafeError):
                self.assertEqual(str(exc.exception), str(error))
            self.assertEqual(client.call_count, 1)

    def test_partial_failure_is_visible_and_preserves_offset(self):
        for failure in [SafeError("HTTP 401"), OSError("private-token"), {"raw": "private-token"}]:
            client = Mock(side_effect=[[row(1)], failure])
            result = run({"keywords": ["a", "b", "c"], "from": {"b": 40}}, client)
            self.assertEqual(client.call_count, 2)
            self.assertEqual(result["queries"][1]["status"], "failed")
            self.assertEqual(result["queries"][2]["status"], "interrupted")
            self.assertEqual(result["nextSearch"]["from"], {"b": 40, "c": 0})
            self.assertFalse(result["complete"])
            self.assertTrue(result["error"])
            self.assertEqual(result["topics"][0]["id"], 1)
            self.assertNotIn("private-token", json.dumps(result))

    def test_soft_deadline(self):
        client = Mock(return_value=[row(1)])
        with patch("cc98_search_many.time.monotonic", side_effect=[0, 0.01, 40]):
            result = run({"keywords": ["a", "b"]}, client)
        self.assertEqual(client.call_count, 1)
        self.assertEqual(result["queries"][1]["status"], "time_limit")
        self.assertEqual(result["nextSearch"], {"keywords": ["b"], "from": {"b": 0}})


if __name__ == "__main__":
    unittest.main()
