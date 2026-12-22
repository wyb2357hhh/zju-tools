"""Offline contracts for CC98 MCP integration, with synthetic grants and no outbound I/O."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import cc98_forum as f
import cc98_storage as store


class Forum(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(store, "_ROOT", self.tmp))
        f._previews.clear()
        f._pages.clear()
        self.addCleanup(f._previews.clear)
        self.addCleanup(f._pages.clear)
        for n in (1, 2):
            with store.account(n), store.locked():
                store.save(dict(client_id=f.auth.CLIENT_ID, scope=f.auth.SCOPES, alias=f"user{n}",
                                access=f"offline-key-{n}", expires=time.time() + 3600,
                                cache_id=f"grant{n}", refresh="offline-refresh"))

    def node(self, js, data=None):
        env = dict(os.environ, LOCALAPPDATA=str(self.tmp))
        env.pop("NODE_OPTIONS", None)
        p = subprocess.run([str(f.NODE), "--input-type=module", "-e", js], cwd=f.ROOT, env=env,
                           input=json.dumps(data).encode(), capture_output=True, timeout=10, check=True)
        return json.loads(p.stdout)

    def test_upstream_parity(self):
        names = self.node("""
          import {cc98Commands} from '../zju-course/upstream/lib/cc98/cli.ts'
          function list(items, prefix=''){
            return Object.entries(items).flatMap(([k,v])=>v.hidden?[]:
              [...(v.options?[prefix+k]:[]),...list(v.children??{},prefix+k+'.')])
          }
          console.log(JSON.stringify(list(cc98Commands)))
        """)
        self.assertEqual(len(names), 32)
        catalog = f.call("cc98_help", {})["data"]
        self.assertCountEqual(names, [op["op"] for op in catalog])
        for key, group in [("query", f.QUERIES), ("write", f.WRITES), ("download", ["topic.download"])]:
            self.assertCountEqual(group, [op["op"] for op in catalog if op["mode"] == key])

    def mocked_worker(self, **request):
        return self.node("""
          import net from 'node:net'
          import {HttpClient} from '../zju-course/upstream/lib/core/http.ts'
          net.Socket.prototype.connect = () => {throw Error('no network')}
          HttpClient.prototype.request = async (url,o)=>{
            if(o.headers.Authorization!=='Bearer offline-key-1')throw Error('unexpected grant')
            if(o.method==='GET' && url==='https://api.cc98.org/topic/hot')return {url,status:200,body:'[]'}
            if(o.method==='PUT' && url==='https://api.cc98.org/me/favorite/42?groupid=0')return {url,status:200,body:''}
            if(o.method==='GET' && url==='https://api.cc98.org/topic/42/isfavorite')return {url,status:200,body:'true'}
            throw Error('unexpected API request')
          }
          globalThis.fetch=async(url,opts)=>{
            if(url!=='https://file.cc98.org/mock/test.txt'||opts.headers.Authorization)throw Error('bad download')
            return new Response('offline')
          }
          await import('./forum.mjs')
        """, request)

    def test_end_to_end_offline(self):
        with patch.object(f, "_worker", self.mocked_worker):
            hot = f.call("cc98_query", {"op": "hot"})
            self.assertEqual(hot, {"ok": True, "data": {"period": "today", "topics": []}})
            result = f.call("cc98_download", {"args": {"url": "https://file.cc98.org/mock/test.txt"}})
            self.assertTrue(result["ok"], result)
            self.assertEqual(next(self.tmp.rglob("test.txt")).read_text(), "offline")
            self.assertFalse(f.call("cc98_download", {"args": {"url": "https://example.com/test.txt"}})["ok"])
            preview = f.call("cc98_preview", {"op": "topic.favorite", "args": {"id": 42}})
            key = preview["data"]["previewId"]
            self.assertFalse(f.call("cc98_commit", {"previewId": key, "authorized": 1})["ok"])
            params = {"previewId": key, "authorized": True}
            result = f.call("cc98_commit", params)
            self.assertTrue(result["ok"], result)
            self.assertTrue(result["results"][0]["data"]["favorite"])
            self.assertFalse(f.call("cc98_commit", params)["ok"])

    def test_guards(self):
        for op in f.WRITES:
            self.assertFalse(f.call("cc98_query", {"op": op})["ok"])
        for args in ({"confirm": True}, {"all": "true"}, {"account": "other"}):
            self.assertFalse(f.call("cc98_preview", {"op": "account.signin", "args": args})["ok"])
        self.assertFalse(f.call("cc98_preview", {"op": "topic.reply", "args": {"id": 1}})["ok"])
        self.assertFalse(f.call("cc98_preview", {"op": "account.signin", "account": 1, "args": {"all": True}})["ok"])
        self.assertFalse(f.call("cc98_preview", {"op": "board.post", "args": {"title": "x"}})["ok"])
        self.assertFalse(f.call("cc98_preview", {"op": "topic.favorite", "args": {"id": 1, "cap": True}})["ok"])

    def test_accounts(self):
        status = f.call("cc98_query", {"op": "session.status"})
        self.assertEqual([t["index"] for t in status["data"]["accounts"]], [1, 2])
        self.assertNotIn("offline", json.dumps(status))
        self.assertEqual(store.session_file().name, "session.dpapi")
        req = {"op": "session.logout", "account": "user2"}
        key = f.call("cc98_preview", req)["data"]["previewId"]
        with store.account(2), store.locked():
            store.save({**store.load(), "cache_id": "new"})
        self.assertFalse(f.call("cc98_commit", {"authorized": True, "previewId": key})["ok"])
        self.assertEqual(list(store.accounts()), [1, 2])
        key = f.call("cc98_preview", req)["data"]["previewId"]
        self.assertTrue(f.call("cc98_commit", {"authorized": True, "previewId": key})["ok"])
        self.assertEqual(list(store.accounts()), [1])

    def test_pagination_and_retry(self):
        data = ["x" * 17000]
        with patch.object(f, "_worker", side_effect=[{"ok": False, "expired": True}, f._ok(data)]) as worker, \
             patch.object(f.auth, "_access", side_effect=["a", "b"]):
            first = f.call("cc98_query", {"op": "hot"})["data"]
            self.assertEqual(worker.call_count, 2)
            more = {"cursor": first["cursor"]}
            second = f.call("cc98_more", more)["data"]
            self.assertEqual(json.loads(first["jsonFragment"] + second["jsonFragment"]), data)
            self.assertFalse(f.call("cc98_more", more)["ok"])
        key = f.call("cc98_preview", {"op": "account.signin", "args": {"all": True}})["data"]["previewId"]
        with patch.object(f, "_worker", return_value={"ok": False, "expired": True}) as worker:
            result = f.call("cc98_commit", {"previewId": key, "authorized": True})
            self.assertEqual(result["skipped"], [2])
            self.assertEqual(worker.call_count, 1)
