#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新弾情報パイプラインの共通契約。

段階は常に 発表イベント -> 源別取得 -> 正規化 -> ID照合 ->
信頼度/出典 -> 安全弁 -> 反映 -> 未充足キュー更新。
ここはHTTPもタイトル固有パーサも持たず、JSONへそのまま書ける辞書だけを扱う。
本文キャッシュは持たない（実行内メモ化と、状態には件数/ハッシュ等の
メタデータだけ）。armed=false のドライランでは計画を返すだけで、
このモジュールのキュー変更をファイルへ適用しないのは呼び出し側の責任。
"""
from __future__ import annotations

import copy
import datetime as dt
import hashlib

JST = dt.timezone(dt.timedelta(hours=9))
STAGES = ("event", "fetch", "normalize", "match", "confidence",
          "safety", "apply", "pending")
SOURCE_STATUSES = {"ok", "unavailable", "fetch_error", "parse_error",
                   "safety_error"}


def _iso(value):
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=JST)
        return value.astimezone(JST).isoformat(timespec="seconds")
    return str(value)


def _parse(value):
    if isinstance(value, dt.datetime):
        return value if value.tzinfo else value.replace(tzinfo=JST)
    try:
        out = dt.datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return out if out.tzinfo else out.replace(tzinfo=JST)


def make_event(kind, code, due_at=None, reason=None, milestone=None):
    return {"kind": kind, "code": code, "milestone": milestone,
            "due_at": _iso(due_at), "reason": reason or kind}


def source_result(source, kind, status, url=None, fetched_at=None,
                  records=None, error=None, metadata=None, official_total=None):
    if status not in SOURCE_STATUSES:
        raise ValueError(f"unknown source status: {status}")
    records = list(records or [])
    return {"source": source, "kind": kind, "status": status, "url": url,
            "fetched_at": _iso(fetched_at), "count": len(records),
            "official_total": official_total, "records": records,
            "error": error, "metadata": dict(metadata or {})}


def source_summary(result):
    """状態/監査へ残す形。records本文は含めない。"""
    return {k: copy.deepcopy(result.get(k)) for k in
            ("source", "kind", "status", "url", "fetched_at", "count",
             "official_total", "error", "metadata")}


def normalized(entity, code, source, source_key, fields):
    return {"entity": entity, "code": code, "source": source,
            "source_key": source_key, "fields": dict(fields)}


def body_sha256(body):
    if isinstance(body, str):
        body = body.encode("utf-8")
    return hashlib.sha256(body or b"").hexdigest()


def queue_key(kind, code, entity_id, field):
    return ":".join(str(x) for x in (kind, code, entity_id, field))


def queue_upsert(queue, item, now):
    """同じ欠けを一意化する。first_seen_atは維持し、試行時だけattemptsを進める。"""
    key = item.get("key") or queue_key(item["kind"], item["code"],
                                       item["entity_id"], item["field"])
    now_s = _iso(now)
    old = queue.get(key) or {}
    out = {**old, **copy.deepcopy(item), "key": key}
    out["first_seen_at"] = old.get("first_seen_at") or item.get("first_seen_at") or now_s
    if item.get("attempted", True):
        out["attempts"] = int(old.get("attempts") or 0) + 1
        out["last_attempt_at"] = now_s
    else:
        out["attempts"] = int(old.get("attempts") or 0)
        out["last_attempt_at"] = old.get("last_attempt_at")
    out.pop("attempted", None)
    queue[key] = out
    return out


def queue_resolve(queue, key):
    return queue.pop(key, None) is not None


def queue_due(queue, now):
    now_t = _parse(now)
    due = []
    for item in (queue or {}).values():
        if item.get("status") in ("blocked", "manual"):
            continue
        when = _parse(item.get("next_retry_at"))
        if when is None or now_t is None or when <= now_t:
            due.append(item)
    return sorted(due, key=lambda x: x.get("key") or "")


def pending_summary(queue, now=None):
    items = list((queue or {}).values())
    by_kind = {}
    for item in items:
        by_kind[item.get("kind") or "unknown"] = by_kind.get(item.get("kind") or "unknown", 0) + 1
    retries = sorted(x["next_retry_at"] for x in items
                     if x.get("next_retry_at") and x.get("status") not in ("blocked", "manual"))
    seen = sorted(x["first_seen_at"] for x in items if x.get("first_seen_at"))
    return {"total": len(items), "by_kind": by_kind,
            "blocked": sum(x.get("status") == "blocked" for x in items),
            "manual": sum(x.get("status") == "manual" for x in items),
            "oldest_first_seen_at": seen[0] if seen else None,
            "next_retry_at": retries[0] if retries else None}


def retry_at(now, attempts=1, unavailable=False):
    """一時失敗は6h->24h->72h。未掲載は節目待ちを基本に最低24h置く。"""
    base = _parse(now) or dt.datetime.now(JST)
    hours = 24 if unavailable else (6 if attempts <= 1 else 24 if attempts == 2 else 72)
    return _iso(base + dt.timedelta(hours=hours))
