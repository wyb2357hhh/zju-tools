"""Small, grant-scoped page cache for research. No forum content is saved to disk."""
from collections import OrderedDict
import json
import time

from cc98_content import is_restricted

_FIELDS = frozenset((
    "id", "title", "boardName", "time", "replyCount", "lastPostTime", "hitCount",
    "content", "floor", "contentType", "isLZ", "lastUpdateTime", "isDeleted", "likeCount",
))


def _project(row):
    if not isinstance(row, dict):
        return row
    if is_restricted(row):
        return {"isDeleted": True}  # Reserve an offset, never cache limited-visibility text.
    return {k: v for k, v in row.items() if k in _FIELDS}


class PageCache:
    """Use on the single-threaded MCP loop only. Re-check the current grant on every hit."""
    def __init__(self, ttl=120, max_bytes=4_000_000, max_pages=64):
        self.ttl, self.max_bytes, self.max_pages = ttl, max_bytes, max_pages
        self.pages = OrderedDict()
        self.used = 0

    def _remove(self, key):
        entry = self.pages.pop(key, None)
        if entry:
            self.used -= len(entry[1])

    def reader(self, fetch, identity, *, fresh=False):
        stats = {"reusedPages": 0, "fetchedPages": 0}

        def read(path, params):
            now = time.monotonic()
            key = (path, tuple(sorted(params.items())))
            grant = identity()
            for old, (stamp, _, owner) in list(self.pages.items()):
                if now - stamp >= self.ttl or owner != grant:
                    self._remove(old)
            if not fresh and grant and key in self.pages:
                self.pages.move_to_end(key)
                stats["reusedPages"] += 1
                return json.loads(self.pages[key][1])
            self._remove(key)
            stats["fetchedPages"] += 1
            data = fetch(path, params)
            data = list(map(_project, data)) if isinstance(data, list) else _project(data)
            if grant and grant == identity():
                body = json.dumps(data, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
                if len(body) <= self.max_bytes:
                    self.pages[key] = (now, body, grant)
                    self.used += len(body)
                    while self.used > self.max_bytes or len(self.pages) > self.max_pages:
                        self._remove(next(iter(self.pages)))
            return data
        return read, stats
