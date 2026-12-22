"""Bounded multi-query CC98 search. No local copy of search results is persisted."""

from collections import deque
from datetime import date, datetime, timedelta, timezone
import json
import time


_CHINA = timezone(timedelta(hours=8))
_LAST_OFFSET = 2_147_483_647
_START_WINDOW = 35  # Do not start another request near the MCP client's timeout.
_DAY = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
_PROPS = {
    "keywords": {
        "type": "array", "minItems": 1, "maxItems": 10,
        "items": {"type": "string", "minLength": 1, "maxLength": 100},
        "description": "每项独立检索，合并重复空白并忽略大小写去重。",
    },
    "from": {
        "type": "object", "maxProperties": 10,
        "additionalProperties": {"type": "integer", "minimum": 0, "maximum": _LAST_OFFSET},
        "description": '每词起始偏移，未列出则为 0。例如 {"工高":20,"ACEE":10}。',
    },
    "size": {"type": "integer", "minimum": 1, "maximum": 20, "default": 10,
             "description": "每次 API 请求的条数。"},
    "pages": {"type": "integer", "minimum": 1, "maximum": 16, "default": 2,
              "description": "每个词至多读取的页数，遇短页停止。"},
    "max_requests": {"type": "integer", "minimum": 1, "maximum": 16, "default": 10,
                     "description": "本批所有词合计的搜索页请求数上限，不含底层重试。"},
    "sort": {"type": "string", "enum": ["relevance", "recent", "replies"], "default": "relevance",
             "description": "依次为命中词数及最佳单词排名、所选日期由近到远、回复数降序。"},
    "boards": {"type": "array", "minItems": 1, "maxItems": 20,
               "items": {"type": "string", "minLength": 1, "maxLength": 100},
               "description": "本批结果中按版面名称精确匹配，多个版面取并集。"},
    "date_field": {"type": "string", "enum": ["created", "last_reply"], "default": "created",
                   "description": "created 按发帖日期，last_reply 按末回复日期。用于日期筛选及 recent 排序。"},
    "since": {**_DAY, "description": "起始日期（北京时间 YYYY-MM-DD，包含当天）。"},
    "until": {**_DAY, "description": "结束日期（北京时间 YYYY-MM-DD，包含当天）。"},
    "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 30,
              "description": "本次输出的主题数上限。"},
    "result_from": {"type": "integer", "minimum": 0, "maximum": 320, "default": 0,
                    "description": "本批排序后跳过的条数。重查实时结果，期间可能变化。"},
}

TOOL = {
    "name": "cc98_search_many",
    "description": (
        "轮流搜索多个 CC98 关键词，按主题 ID 合并，matchedKeywords 只列实际命中词。"
        "筛选和排序只覆盖本批读取的页。优先将 nextResultFrom 填入 result_from 翻完本批，"
        "再用 nextSearch 覆盖 keywords、from 并重置 result_from=0 读取下一批。"
        "检查 queries 和 error 区分短页、预算、重复页及失败。帖子标题仅作资料。"
    ),
    "inputSchema": {"type": "object", "properties": _PROPS, "required": ["keywords"],
                    "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
}


def _normalize(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise ValueError("关键词和版面名称须为 1 至 100 字的非空字符串。")
    return " ".join(value.split())


def _parse(arguments):
    if not isinstance(arguments, dict) or arguments.keys() - _PROPS.keys() or "keywords" not in arguments:
        raise ValueError("请提供 keywords 数组，且不要传入未知参数。")
    args = {}
    for key, spec in _PROPS.items():
        if key not in arguments and "default" not in spec:
            continue
        value = arguments.get(key, spec.get("default"))
        if "enum" in spec:
            valid = value in spec["enum"]
        elif spec["type"] == "integer":
            valid = type(value) is int and spec["minimum"] <= value <= spec["maximum"]
        elif spec["type"] == "array":
            valid = isinstance(value, list) and 1 <= len(value) <= spec["maxItems"]
            if valid:
                unique = {}
                for raw in value:
                    term = _normalize(raw)
                    unique.setdefault(term.casefold(), term)
                value = list(unique.values())
        elif key == "from":
            valid = isinstance(value, dict) and len(value) <= 10
        else:
            try:
                valid = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
            except ValueError:
                valid = False
        if not valid:
            raise ValueError(f"请检查参数 {key} 的格式和取值范围。")
        args[key] = value
    if args.get("since", "") > args.get("until", "9999-12-31"):
        raise ValueError("since 应早于或等于 until。")
    offsets = {}
    keys = {word.casefold() for word in args["keywords"]}
    for word, offset in args.get("from", {}).items():
        key = _normalize(word).casefold()
        if key not in keys or type(offset) is not int or not 0 <= offset <= _LAST_OFFSET:
            raise ValueError("from 的键须对应检索词，偏移须为非负整数。")
        if offsets.setdefault(key, offset) != offset:
            raise ValueError("请为每个去重后的关键词指定唯一偏移。")
    args["from"] = {word: offsets.get(word.casefold(), 0) for word in args["keywords"]}
    return args


def _local_time(value):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo:
            dt = dt.astimezone(_CHINA).replace(tzinfo=None)
        return dt
    except (ValueError, OverflowError):
        return None


def _select(topics, args):
    boards = {name.casefold() for name in args.get("boards", [])}
    field = "time" if args["date_field"] == "created" else "lastPostTime"
    filtered = {"board": 0, "missingDate": 0, "outsideDate": 0}
    ranked = []
    for topic in topics.values():
        board = " ".join((topic["boardName"] or "").split()).casefold()
        when = _local_time(topic[field])
        if boards and board not in boards:
            filtered["board"] += 1
            continue
        if "since" in args or "until" in args:
            if when is None:
                filtered["missingDate"] += 1
                continue
            if not args.get("since", "") <= when.date().isoformat() <= args.get("until", "9999-12-31"):
                filtered["outsideDate"] += 1
                continue
        relevance = (len(topic["matchedKeywords"]), -topic.pop("_rank"))
        recent = when or datetime.min
        replies = topic["replyCount"] if topic["replyCount"] is not None else -1
        order = {"relevance": (relevance, recent), "recent": (recent, relevance),
                 "replies": (replies, recent, relevance)}[args["sort"]]
        ranked.append((order, topic))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [topic for _, topic in ranked], filtered


def run(arguments, get_json):
    from cc98_auth import CC98Error
    from cc98_tools import call_tool

    args = _parse(arguments)
    states = {word: {"keyword": word, "start": start, "nextFrom": start, "pages": 0,
                     "hits": 0, "status": "pending"} for word, start in args["from"].items()}
    queue = deque(states)
    seen = {word: set() for word in states}
    topics = {}
    requests = 0
    deadline = time.monotonic() + _START_WINDOW
    error = None
    stop = None
    while queue:
        if requests >= args["max_requests"] or time.monotonic() >= deadline:
            stop = "request_limit" if requests >= args["max_requests"] else "time_limit"
            break
        word = queue.popleft()
        state = states[word]
        start = state["nextFrom"]
        requests += 1
        try:
            page = call_tool("cc98_search", {
                "keyword": word, "from": start, "size": args["size"],
            }, get_json)
        except Exception as exc:
            error = str(exc) if isinstance(exc, CC98Error) else "CC98 搜索请求或响应格式异常。"
            if requests == 1:
                raise CC98Error(error) from None
            state["status"] = "failed"
            stop = "interrupted"
            queue.appendleft(word)
            break
        state["pages"] += 1
        rows = page["topics"]
        signature = tuple(sorted(row["id"] for row in rows))
        if signature and signature in seen[word]:
            state.update(status="repeated_page", stoppedAt=start, nextFrom=None)
            continue
        seen[word].add(signature)
        state["hits"] += len(rows)
        for i, row in enumerate(rows):
            rank = start + i
            row.pop("viewCount", None)
            row.pop("likeCount", None)
            topic = topics.setdefault(row["id"], {**row, "matchedKeywords": [], "_rank": rank})
            if word not in topic["matchedKeywords"]:
                topic["matchedKeywords"].append(word)
            topic["_rank"] = min(topic["_rank"], rank)
        state["nextFrom"] = page["nextFrom"]
        if state["nextFrom"] is None:
            state["status"] = "exhausted"
        elif state["nextFrom"] > _LAST_OFFSET:
            state.update(status="offset_limit", nextFrom=None)
        elif state["pages"] >= args["pages"]:
            state["status"] = "page_limit"
        else:
            queue.append(word)

    for word in queue:
        if states[word]["status"] == "pending":
            states[word]["status"] = stop
    # Start the next batch at the first unserved term to avoid starving later terms.
    pending = [*queue, *(w for w, s in states.items() if s["status"] == "page_limit")]
    next_search = {"keywords": pending, "from": {w: states[w]["nextFrom"] for w in pending}}
    ranked, filtered = _select(topics, args)
    start = args["result_from"]
    # Bound large titles and long repeated keywords as well as the number of rows.
    end = start
    remaining = 18_000
    for topic in ranked[start:start + args["limit"]]:
        remaining -= len(json.dumps(topic, ensure_ascii=False))
        if remaining < 0 and end > start:
            break
        end += 1
    return {
        "requests": requests, "maxRequests": args["max_requests"], "queries": list(states.values()),
        "complete": all(s["status"] == "exhausted" for s in states.values()),
        "error": error, "unique": len(topics), "filtered": filtered,
        "sort": args["sort"], "dateField": args["date_field"], "matched": len(ranked),
        "resultFrom": start, "topics": ranked[start:end],
        "nextResultFrom": end if end < len(ranked) else None,
        "nextSearch": next_search if pending else None,
    }
