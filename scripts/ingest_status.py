#!/usr/bin/env python3
"""新弾無人取り込みの機械可読状態（通知先には依存しない）。

data/ingest-status.json が、タイトル別の武装状態・最終成功・最終観測・
見送り連続回数と期間・未処理節目・要確認状態を持つ。アプリ内表示や
GitHub Issue への通知はここでは行わない。将来どちらを選んでも、
``alert_needed`` と ``alert_reasons`` を読むだけで接続できる。

初期状態は両タイトルとも未武装（armed=false）。未武装では呼び出し側が
各モジュールを dry-run で実行し、マスター等へは書かず、詳細な初回
ドライラン結果だけをこの状態ファイルへ残す。
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
from pathlib import Path

JST = dt.timezone(dt.timedelta(hours=9))
TITLES = ("pokemon", "onepiece")
RECENT_RUNS_KEEP = 60
ALERTS_KEEP = 50
SKIP_COUNT_INTERVAL = dt.timedelta(hours=6)
SKIP_ALERT_AFTER = dt.timedelta(days=7)
DRY_RUN_INTERVAL = dt.timedelta(hours=24)

SUCCESS_STATUSES = {"no_change", "observed_no_change", "updated", "ok", "dry_run"}
SKIP_STATUSES = {"skipped_safety", "skipped_fetch_failure", "aborted", "error"}


def _title_default() -> dict:
    return {
        "armed": False,
        "last_success_at": None,
        "last_observed_at": None,
        # 実際にアプリのデータを書き換えた時刻だけ。観測して変更が
        # 無かった回・ドライラン・状態ファイルだけの更新では進めない。
        # アプリ内の「更新した日付と時間」は last_updated_at を出す。
        "last_updated_at": None,
        "last_applied_at": None,
        "official_product_count": None,
        "last_observed_product_count": None,
        "pending_milestones": [],
        "pending_summary": {"total": 0, "by_kind": {}, "blocked": 0,
                            "manual": 0, "oldest_first_seen_at": None,
                            "next_retry_at": None},
        "source_summary": [],
        "skip": {
            "consecutive_count": 0,
            "since": None,
            "last_at": None,
            "last_counted_at": None,
            "duration_seconds": 0,
            "reason": None,
            "milestone_keys": [],
        },
        "alert_needed": False,
        "alert_reasons": [],
        "manual_alerts": [],
        "last_dry_run_at": None,
        "dry_run_requested": False,
        "last_dry_run": None,
        "recent_runs": [],
    }


def default_status() -> dict:
    return {"version": 1, "last_checked_at": None,
            "titles": {t: _title_default() for t in TITLES}}


def load_status(path: Path) -> dict:
    """状態を読む。欠けたキーは安全な初期値（未武装）で補う。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    out = default_status()
    out["version"] = 1
    out["last_checked_at"] = data.get("last_checked_at") if isinstance(data.get("last_checked_at"), str) else None
    titles = data.get("titles") if isinstance(data.get("titles"), dict) else {}
    for title in TITLES:
        saved = titles.get(title) if isinstance(titles.get(title), dict) else {}
        merged = {**_title_default(), **saved}
        merged["skip"] = {**_title_default()["skip"],
                          **(saved.get("skip") if isinstance(saved.get("skip"), dict) else {})}
        # armed は明示的な true のときだけ武装。壊れた値は未武装へ倒す。
        merged["armed"] = saved.get("armed") is True
        out["titles"][title] = merged
    return out


def atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def parse_time(value, fallback=None):
    if isinstance(value, dt.datetime):
        t = value
    elif value:
        try:
            t = dt.datetime.fromisoformat(str(value))
        except ValueError:
            t = fallback
    else:
        t = fallback
    if t is None:
        t = dt.datetime.now(JST)
    if t.tzinfo is None:
        t = t.replace(tzinfo=JST)
    return t.astimezone(JST)


def iso(t: dt.datetime) -> str:
    return t.astimezone(JST).isoformat(timespec="seconds")


def dry_run_due(title_state: dict, now: dt.datetime) -> bool:
    """未武装の重いドライランを20分おきに繰り返さない。"""
    if title_state.get("dry_run_requested"):
        return True
    last = title_state.get("last_dry_run_at")
    if not last:
        return True
    return now - parse_time(last, now) >= DRY_RUN_INTERVAL


def _milestone_keys(result: dict) -> list[str]:
    keys = []
    trigger = result.get("trigger")
    if isinstance(trigger, dict):  # pokemon: {code: "milestone:release,..."}
        for code, why in trigger.items():
            if str(why).startswith("milestone:"):
                for kind in str(why).split(":", 1)[1].split(","):
                    if kind:
                        keys.append(f"{code}:{kind}")
    for item in result.get("triggers") or []:  # onepiece
        if isinstance(item, dict) and item.get("type") == "milestone":
            for code, labels in (item.get("milestones") or {}).items():
                keys.extend(f"{code}:{label}" for label in labels)
    # 取得・パース異常で trigger が作れなくても、期限到来中の節目は
    # pending_milestones に入るため、見送り対象として数える。
    for item in result.get("pending_milestones") or []:
        if isinstance(item, dict) and item.get("code") and item.get("kind"):
            keys.append(f"{item['code']}:{item['kind']}")
    return list(dict.fromkeys(keys))


def _reason(result: dict) -> str | None:
    errors = result.get("errors") or []
    if errors:
        return "; ".join(str(e) for e in errors)[:1000]
    return str(result["error"])[:1000] if result.get("error") else None


def _refresh_alerts(state: dict) -> None:
    reasons = []
    skip = state["skip"]
    if len(skip.get("milestone_keys") or []) >= 2:
        reasons.append("milestone_skips_consecutive_2_or_more")
    if (skip.get("duration_seconds") or 0) >= SKIP_ALERT_AFTER.total_seconds():
        reasons.append("skip_continuing_7_days_or_more")
    if state.get("manual_alerts"):
        reasons.append("manual_confirmation_required")
    state["alert_reasons"] = reasons
    state["alert_needed"] = bool(reasons)


def _summary(result: dict, at: str) -> dict:
    keep = ("status", "dry_run", "official_product_count",
            "official_code_count", "official_series", "official_series_count",
            "official_new_series", "degraded", "degraded_reason",
            "known_product_count", "trigger", "triggers", "new_sets",
            "new_singles", "images_filled", "pending_milestones", "alerts",
            "id_mappings", "errors", "error", "warnings", "events",
            "source_results", "pending_summary", "corrections")
    out = {"at": at}
    for key in keep:
        if key in result:
            out[key] = copy.deepcopy(result[key])
    for key in ("added", "filled", "rejected", "products"):
        if isinstance(result.get(key), list):
            out[key + "_count"] = len(result[key])
    return out


def _data_changed(result: dict, result_status: str) -> bool:
    """アプリに見えるデータが実際に変わった回か。

    ポケカは added（カード/BOX/パック）・filled（画像/欠け補完/修正）、
    ワンピースは new_sets・new_singles・images_filled で判定する。
    ``observed_no_change`` や、節目を観測したが差分の無いワンピースの
    ``ok`` は更新ではない。products.json への追加は記録後に分かるため
    呼び出し側が mark_data_updated() で別途進める。
    """
    if isinstance(result.get("data_changed"), bool):
        return result["data_changed"]
    if result_status == "updated":
        return True
    if result.get("added") or result.get("filled") or result.get("corrections"):
        return True
    if result.get("new_sets"):
        return True
    for key in ("new_singles", "images_filled", "products_added"):
        value = result.get(key)
        if isinstance(value, int) and value > 0:
            return True
    return False


def mark_data_updated(status: dict, title: str, at) -> None:
    """記録後に判明した実データ更新（products.json追加等）の時刻を進める。"""
    state = status["titles"][title]
    stamp = iso(parse_time(at))
    state["last_updated_at"] = stamp
    state["last_applied_at"] = stamp


def record_result(status: dict, title: str, result: dict, *,
                  now=None, armed: bool) -> dict:
    """1回分の結果を状態へ記録する。通知は送らない。"""
    state = status["titles"][title]
    t = parse_time(result.get("at") or result.get("checked_at") or now,
                   parse_time(now) if now else None)
    at = iso(t)
    result_status = str(result.get("status") or "error")
    state["last_observed_at"] = at
    if result.get("pending_milestones") is not None:
        state["pending_milestones"] = copy.deepcopy(result["pending_milestones"])
    # 未充足キュー本体はタイトル状態が正。中央には要約だけ置く。
    if isinstance(result.get("pending_summary"), dict):
        state["pending_summary"] = copy.deepcopy(result["pending_summary"])
    if isinstance(result.get("source_results"), list):
        state["source_summary"] = [
            {k: copy.deepcopy(r.get(k)) for k in
             ("source", "kind", "status", "count", "official_total", "error")}
            for r in result["source_results"] if isinstance(r, dict)]

    count = result.get("official_product_count")
    if isinstance(count, int):
        state["last_observed_product_count"] = count
        # 0件・急減・パース不能の回で基準件数を下げない。正常に読めた
        # 回だけ次回の比較基準にする。
        if result_status in SUCCESS_STATUSES and count > 0:
            state["official_product_count"] = count

    # 番号違い等、自動確定しない要確認事項。同じ案件は重複させない。
    known_alerts = {
        (a.get("type"), a.get("old_id"), a.get("new_id"))
        for a in state.get("manual_alerts") or [] if isinstance(a, dict)}
    for alert in result.get("alerts") or []:
        if not isinstance(alert, dict):
            continue
        key = (alert.get("type"), alert.get("old_id"), alert.get("new_id"))
        if key not in known_alerts:
            state["manual_alerts"].append({"at": at, **copy.deepcopy(alert)})
            known_alerts.add(key)
    state["manual_alerts"] = state["manual_alerts"][-ALERTS_KEEP:]

    # 更新時刻は武装中に実データが変わった回だけ進める。公式一覧障害中
    # の degraded キュー処理でも、実際に master/images が変わればその
    # 時刻は本物の更新である。ただし status／skip は異常のまま残し、
    # 公式商品件数の基準も下の成功条件外なので更新しない。
    if armed and _data_changed(result, result_status) and (
            result_status in SUCCESS_STATUSES or result.get("degraded") is True):
        state["last_updated_at"] = at
        state["last_applied_at"] = at
    if result_status in SUCCESS_STATUSES:
        state["last_success_at"] = at
        state["skip"] = _title_default()["skip"]
    elif result_status in SKIP_STATUSES:
        skip = state["skip"]
        reason = _reason(result) or result_status
        if not skip.get("since"):
            skip.update({"consecutive_count": 1, "since": at,
                         "last_counted_at": at, "milestone_keys": []})
        else:
            last_counted = parse_time(skip.get("last_counted_at"), t)
            if reason != skip.get("reason") or t - last_counted >= SKIP_COUNT_INTERVAL:
                skip["consecutive_count"] = int(skip.get("consecutive_count") or 0) + 1
                skip["last_counted_at"] = at
        skip["last_at"] = at
        skip["reason"] = reason
        skip["duration_seconds"] = max(
            0, int((t - parse_time(skip["since"], t)).total_seconds()))
        for key in _milestone_keys(result):
            if key not in skip["milestone_keys"]:
                skip["milestone_keys"].append(key)
        skip["milestone_keys"] = skip["milestone_keys"][-ALERTS_KEEP:]

    if not armed:
        state["last_dry_run_at"] = at
        state["dry_run_requested"] = False
        # 初回確認に必要な差分詳細は、肥大化しないよう最新1回だけ保持。
        state["last_dry_run"] = copy.deepcopy(result)

    state["recent_runs"] = (
        (state.get("recent_runs") or []) + [_summary(result, at)]
    )[-RECENT_RUNS_KEEP:]
    _refresh_alerts(state)
    return state


def mark_checked_daily(status: dict, now) -> bool:
    """ジョブ生存確認。JSTの暦日ごとに最大1回だけ進める。"""
    t = parse_time(now)
    last = status.get("last_checked_at")
    if last:
        try:
            if parse_time(last, t).date() >= t.date():
                return False
        except Exception:
            pass
    status["last_checked_at"] = iso(t)
    return True


def _without_volatile(status: dict) -> dict:
    out = copy.deepcopy(status)
    out.pop("last_checked_at", None)
    for state in (out.get("titles") or {}).values():
        for k in ("last_observed_at", "last_success_at",
                  "last_observed_product_count", "recent_runs"):
            state.pop(k, None)
        skip = state.get("skip") or {}
        skip.pop("last_at", None); skip.pop("duration_seconds", None)
    return out


def status_write_needed(before: dict, after: dict, heartbeat_changed: bool) -> bool:
    """通常の変更なし観測だけで20分ごとのcommitを作らない。

    実更新・異常/alert・基準件数・節目・ドライラン等の意味ある差分、
    または1日1回の生存確認がある回だけ書く。
    """
    return heartbeat_changed or _without_volatile(before) != _without_volatile(after)
