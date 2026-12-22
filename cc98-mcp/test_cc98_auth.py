"""Offline OAuth and read-only transport tests with a fake clock and session."""

from contextlib import nullcontext
from unittest.mock import call, patch
import unittest

import cc98_auth as auth


POST = "/Topic/123/post"
TOKEN = auth.ISSUER + "/connect/token"
OK = (200, [{"id": 123}], 0)


def grant(**changes):
    payload = dict(token_type="Bearer", access_token="new-access", expires_in=3600,
                   refresh_token="new-refresh", scope=auth.SCOPES)
    payload.update(changes)
    return 200, payload, 0


class AuthTests(unittest.TestCase):
    def setUp(self):
        self.now = 10000.0
        self.cache = dict(client_id=auth.CLIENT_ID, scope=auth.SCOPES,
                          access="old-access", refresh="old-refresh", expires=self.now + 3600)
        self.store = self.enterContext(patch.object(auth, "store"))
        self.store.locked.side_effect = nullcontext
        self.store.load.side_effect = lambda: self.cache.copy() if self.cache else None
        self.store.save.side_effect = lambda session: setattr(self, "cache", session.copy())
        self.request = self.enterContext(patch.object(auth, "_request", return_value=OK))
        self.clock = self.enterContext(patch.object(auth, "time"))
        self.clock.time.side_effect = lambda: self.now
        self.clock.sleep.side_effect = lambda seconds: setattr(self, "now", self.now + seconds)

    def test_deny_other_paths_before_access(self):
        for path in ("/user/me", "/Topic/0/post", "/Topic/1/post/", "//example.com",
                     "/Topic/123/post?test", "/Topic/../post", "/topic/search#foo",
                     "https://example.com/topic/search", "/Topic/123/post\n"):
            with self.subTest(path=path), self.assertRaises(auth.CC98Error):
                auth.get_json(path, {})
        self.store.load.assert_not_called()
        self.request.assert_not_called()

    def test_only_https_cc98_api_and_encoded_query(self):
        self.assertEqual(auth.get_json(auth.SEARCH, {"keyword": "a b&x=1"}), OK[1])
        auth.get_json(POST, {})
        auth.get_json("/Topic/123/hot-post", {})
        self.assertEqual(self.request.call_args_list, [
            call("https://api.cc98.org/topic/search?keyword=a%20b%26x%3D1", bearer="old-access"),
            call("https://api.cc98.org/Topic/123/post", bearer="old-access"),
            call("https://api.cc98.org/Topic/123/hot-post", bearer="old-access"),
        ])

    def test_exchange_uses_pkce_and_ignores_identity(self):
        self.request.return_value = grant(id_token="ignored")
        self.assertTrue(auth.exchange("fake-code", "fake-verifier"))
        self.request.assert_called_once_with(TOKEN, form={
            "client_id": auth.CLIENT_ID, "grant_type": "authorization_code",
            "code": "fake-code", "redirect_uri": auth.CALLBACK, "code_verifier": "fake-verifier",
        })
        self.assertNotIn("id_token", self.cache)
        self.assertEqual(self.cache["expires"], self.now + 3600)
        self.assertNotIn("new-access", str(auth.status()))
        self.assertNotIn("new-refresh", str(auth.status()))

    def test_401_renews_only_once_even_if_rejected_again(self):
        self.request.side_effect = [(401, "", 0), grant(), (401, "", 0)]
        with self.assertRaisesRegex(auth.CC98Error, "401"):
            auth.get_json(POST, {})
        self.assertEqual(self.request.call_args_list, [
            call(auth.API + POST, bearer="old-access"),
            call(TOKEN, form={"grant_type": "refresh_token", "refresh_token": "old-refresh",
                              "client_id": auth.CLIENT_ID}),
            call(auth.API + POST, bearer="new-access"),
        ])
        self.assertEqual(self.cache["refresh"], "new-refresh")

    def test_concurrent_grant_reused_after_401(self):
        def answer(url, *, bearer):
            if bearer == "old-access":
                self.cache.update(access="other-process-access", refresh="rotated")
                return 401, "", 0
            self.assertEqual(bearer, "other-process-access")
            return OK

        self.request.side_effect = answer
        self.assertEqual(auth.get_json(POST, {}), OK[1])
        self.assertEqual(self.request.call_count, 2)
        self.store.save.assert_not_called()

    def test_refresh_uses_latest_rotated_value_and_retains_if_omitted(self):
        second = grant(access_token="next-access")
        del second[1]["refresh_token"]
        self.request.side_effect = [grant(), second]
        self.assertEqual(auth.refresh_test(), {"refreshed": True, "rotated": True})
        self.assertEqual(auth.refresh_test(), {"refreshed": True, "rotated": False})
        sent = [c.kwargs["form"]["refresh_token"] for c in self.request.call_args_list]
        self.assertEqual(sent, ["old-refresh", "new-refresh"])
        self.assertEqual(self.cache["refresh"], "new-refresh")

    def test_refresh_near_expiry_before_api_call(self):
        self.cache["expires"] = self.now + 91
        self.request.side_effect = [OK, grant(), OK]
        auth.get_json(POST, {})
        self.now += 1
        auth.get_json(POST, {})
        first, renewed, last = self.request.call_args_list
        self.assertEqual(first, call(auth.API + POST, bearer="old-access"))
        self.assertEqual(renewed.args, (TOKEN,))
        self.assertEqual(last, call(auth.API + POST, bearer="new-access"))

    def test_missing_or_incompatible_session(self):
        for session in (dict(self.cache, client_id="wrong"), dict(self.cache, scope="openid"),
                        dict(self.cache, scope=auth.SCOPES + " write-post"), dict(self.cache, expires=0,
                                                                  refresh=None), None):
            self.cache = session
            with self.subTest(session=session), self.assertRaises(auth.CC98Error):
                auth.get_json(POST, {})
        self.request.assert_not_called()

    def test_reject_scope_escalation_and_invalid_grants_without_saving(self):
        for response in (grant(scope=auth.SCOPES + " arbitrary-extra-permission"), grant(scope="openid"),
                         grant(token_type="Other"), grant(expires_in=True),
                         grant(expires_in=-1), grant(access_token=""), (400, "invalid_grant", 0)):
            self.request.return_value = response
            with self.subTest(response=response), self.assertRaises(auth.CC98Error):
                auth.refresh_test()
        self.store.save.assert_not_called()

    def test_same_session_spacing(self):
        auth.get_json(auth.SEARCH, {"keyword": "first"})
        self.now += 0.4
        auth.get_json(auth.SEARCH, {"keyword": "second"})
        self.assertAlmostEqual(self.clock.sleep.call_args.args[0], 0.7)
        self.assertEqual(self.cache["last_search"], self.now)

    def test_search_spacing_survives_refresh(self):
        self.request.side_effect = [OK, grant(), OK]
        auth.get_json(auth.SEARCH, {"keyword": "first"})
        auth.refresh_test()
        self.now += 0.6
        auth.get_json(auth.SEARCH, {"keyword": "next"})
        self.assertAlmostEqual(self.clock.sleep.call_args.args[0], 0.5)

    def test_non_rate_limit_403_stops_immediately(self):
        self.request.return_value = 403, "insufficient_scope", 0
        with self.assertRaisesRegex(auth.CC98Error, "403"):
            auth.get_json(auth.SEARCH, {})
        self.assertEqual(self.request.call_count, 1)
        self.clock.sleep.assert_not_called()

    def test_rate_limit_403_and_429_use_specific_delays(self):
        self.request.side_effect = [(403, "last_search_in_1_seconds", 0), (429, "", 7), OK]
        self.assertEqual(auth.get_json(auth.SEARCH, {}), OK[1])
        self.assertEqual(self.clock.sleep.call_args_list, [call(1.1), call(7)])

    def test_429_two_retries_max_and_default_delay(self):
        self.request.return_value = 429, "", 0
        with self.assertRaises(auth.CC98Error):
            auth.get_json(POST, {})
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.clock.sleep.call_args_list, [call(5), call(5)])

    def test_large_retry_after_is_reported_without_waiting(self):
        self.request.return_value = 429, "", 60
        with self.assertRaisesRegex(auth.CC98Error, "60"):
            auth.get_json(POST, {})
        self.assertEqual(self.request.call_count, 1)
        self.clock.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
