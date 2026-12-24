#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
price_parser_regression_dryrun.py — 価格パーサ変更の回帰ドライラン

cardMaster:null 行のトップレベル seriesCode/modelNumber 照合（TIER_TOP）が、
既存の照合価格を変えていないかを、**同じ API 応答**で旧ロジックと新ロジックを
両方走らせて比べる。市場の自然変動と混同しないため、保存済み prices.json との
比較はしない（data/ の価格ファイルは読むだけでもなく、一切書かない）。

- 旧ロジック = 現在の resolve_item でトップレベルキーだけを無効化したもの
  （tag_* / cm_* / 名前検算 / バリアントガード / ティア競合規則は新と共通）。
- 新ロジック = 現在の resolve_item そのまま。
- カード単位の集約（信頼度の高い item を採用、同信頼度で価格が食い違えば
  conflict として不採用）は fetch_prices.fetch_tcgpro と同じ規則をここで再現する。
- 主比較はカバレッジ急減ガード適用前の「照合できた価格」。急減ガードが
  旧／新それぞれで発動するかは、実行時の data/prices-meta.json の前回件数を
  使って系列ごとに別途記録する（ローカルの meta が古い場合はその旨を結果に残す）。

取得は api.soubapro.com の公開 JSON のみで、fetch_prices.Http（robots.txt、
同一ホスト最小間隔 2.5 秒＋ゆらぎ）と fetch_soubapro_series（ページ途中失敗・
ページ上限で部分データを破棄）をそのまま使う。ただし Http は 429 を
バックオフ再試行する作りなので、このドライランでは 429／403 を受けた時点で
再試行せず全体を止める（RateLimitStop）。

使い方:
  # 代表範囲
  python3 scripts/price_parser_regression_dryrun.py \
      --series M7,SM7,SV8A --time-budget-sec 900 \
      --output /tmp/price-parser-regression.json \
      --cache-rows /tmp/price-parser-regression-rows.json
  # 全セット（初回 Actions ドライラン用。本番全件実測は約43分）
  python3 scripts/price_parser_regression_dryrun.py --all \
      --time-budget-sec 3300 --output /tmp/price-parser-regression.json
  # 取得済み行から再計算（API を叩き直さない）
  python3 scripts/price_parser_regression_dryrun.py \
      --from-rows /tmp/price-parser-regression-rows.json \
      --output /tmp/price-parser-regression.json

結果は機械可読 JSON。系列ごとに書き直すので、時間上限や 429 で止まっても
実測済み範囲が残る。--output / --cache-rows に data/ 配下は指定できない。
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import fetch_prices as fp  # noqa: E402

TIER_NAMES = {fp.TIER_AGREE: "agree", fp.TIER_NAME: "name",
              fp.TIER_TOP: "top", fp.TIER_CM: "cm"}
EXAMPLE_LIMIT = 10


class RateLimitStop(BaseException):
    """429／403 で即停止するための例外。

    fetch_prices.Http.get / _robots_ok は Exception を捕まえて再試行するため、
    通常の Exception では止まらない。BaseException にして再試行経路を素通りさせる。
    """

    def __init__(self, code: int, url: str):
        super().__init__(f"HTTP {code}: {url}")
        self.code = code
        self.url = url


class GuardedHttp(fp.Http):
    """既存 Http の robots／間隔はそのまま、429／403 だけ即停止に変えたもの。"""

    def _raw_get(self, url: str, accept: str):
        code, text, headers = super()._raw_get(url, accept)
        if code in (429, 403):
            raise RateLimitStop(code, url)
        return code, text, headers


def resolve_rows(rows: list[dict], series: str, idx, master,
                 known_series: set[str], top_enabled: bool) -> dict:
    """1系列の同じ行集合を旧／新どちらかの規則で集約する。

    集約規則は fetch_tcgpro と同一: 信頼度（小さいほど高い）を優先し、
    同信頼度で価格が食い違ったカードは conflict として照合結果から外す。
    後からより信頼度の高い item が来れば置き換えて conflict も解ける。"""
    best: dict[str, tuple[int, int, dict]] = {}  # mid -> (tier, price, 元の行)
    conflicted: set[str] = set()
    st = {"conflict_events": 0, "dup_same": 0, "dup_lower_tier": 0}
    why_counts: dict[str, int] = {}
    for r in rows:
        rr = r if top_enabled else dict(r, top_series=None, top_num=None)
        mid, tier, why = fp.resolve_item(rr, series, idx, master, known_series)
        if mid is None:
            why_counts[why] = why_counts.get(why, 0) + 1
            continue
        if mid in best:
            bt, bp, _ = best[mid]
            if tier > bt:
                st["dup_lower_tier"] += 1
                continue
            if tier == bt:
                if bp == r["price"]:
                    st["dup_same"] += 1
                else:
                    st["conflict_events"] += 1
                    conflicted.add(mid)
                continue
            st["dup_lower_tier"] += 1
            conflicted.discard(mid)
        best[mid] = (tier, r["price"], r)
    got = {mid: v for mid, v in best.items() if mid not in conflicted}
    by_tier: dict[str, int] = {}
    for tier, _price, _r in got.values():
        by_tier[TIER_NAMES[tier]] = by_tier.get(TIER_NAMES[tier], 0) + 1
    return {"got": got, "conflicted": conflicted, "by_tier": by_tier,
            "why_counts": why_counts, **st}


def _example(mid: str, master, entry=None, old_price=None, new_price=None) -> dict:
    ex = {"id": mid, "master_name": master[mid]["name"]}
    if old_price is not None:
        ex["old_price_yen"] = old_price
    if new_price is not None:
        ex["new_price_yen"] = new_price
    if entry is not None:
        tier, price, r = entry
        ex.update({"tier": TIER_NAMES[tier], "price_yen": price,
                    "item_name": r["name"],
                    "top": [r.get("top_series"), r.get("top_num")],
                    "cm": [r.get("cm_series"), r.get("cm_num")],
                    "tag": [r.get("tag_series"), r.get("tag_num")]})
    return ex


def compare_series(rows: list[dict], series: str, idx, master,
                   known_series: set[str], prev_matched: int | None = None) -> dict:
    """同じ行集合で旧（トップレベル無効）vs 新を比べ、系列分の結果を返す。"""
    old = resolve_rows(rows, series, idx, master, known_series, top_enabled=False)
    new = resolve_rows(rows, series, idx, master, known_series, top_enabled=True)
    old_ids, new_ids = set(old["got"]), set(new["got"])

    new_match_ids = sorted(new_ids - old_ids)
    top_cm_null, top_other, other_tier = [], [], []
    for mid in new_match_ids:
        tier, _price, r = new["got"][mid]
        if tier != fp.TIER_TOP:
            other_tier.append(mid)
        elif r.get("cm_series") is None and r.get("cm_num") is None:
            # parse_soubapro_item 後は cardMaster:null と cm 欠落が同じ形になる
            top_cm_null.append(mid)
        else:
            top_other.append(mid)

    changed_ids = sorted(mid for mid in old_ids & new_ids
                         if old["got"][mid][1] != new["got"][mid][1])
    lost_ids = sorted(old_ids - new_ids)
    newly_conflicted = sorted(new["conflicted"] - old["conflicted"])
    resolved_conflicted = sorted(old["conflicted"] - new["conflicted"])

    def would_drop(n: int) -> bool | None:
        if prev_matched is None:
            return None
        return (prev_matched >= fp.COVERAGE_MIN_PREV
                and n < prev_matched * fp.COVERAGE_DROP)

    return {
        "series": series,
        "status": "ok" if rows else "empty",
        "master_count": sum(1 for m in master.values() if m["series"] == series),
        "api_priced_items": len(rows),
        "old_matched": len(old_ids),
        "new_matched": len(new_ids),
        "old_by_tier": old["by_tier"],
        "new_by_tier": new["by_tier"],
        "old_unresolved_why": old["why_counts"],
        "new_unresolved_why": new["why_counts"],
        "new_matches": {
            "count": len(new_match_ids),
            "top_cardmaster_null_count": len(top_cm_null),
            "top_other_count": len(top_other),
            "other_tier_count": len(other_tier),
            "ids": new_match_ids,
            "top_cardmaster_null_ids": top_cm_null,
            "examples": [_example(m, master, new["got"][m])
                         for m in new_match_ids[:EXAMPLE_LIMIT]],
        },
        "existing_price_changed": {
            "count": len(changed_ids),
            "ids": changed_ids,
            "examples": [_example(m, master, new["got"][m],
                                  old_price=old["got"][m][1],
                                  new_price=new["got"][m][1])
                         for m in changed_ids[:EXAMPLE_LIMIT]],
        },
        "lost_matches": {
            "count": len(lost_ids),
            "ids": lost_ids,
            "examples": [_example(m, master, old["got"][m])
                         for m in lost_ids[:EXAMPLE_LIMIT]],
        },
        "conflict": {
            "old_cards": len(old["conflicted"]),
            "new_cards": len(new["conflicted"]),
            "old_events": old["conflict_events"],
            "new_events": new["conflict_events"],
            "newly_conflicted_count": len(newly_conflicted),
            "newly_conflicted_ids": newly_conflicted,
            "resolved_count": len(resolved_conflicted),
            "resolved_ids": resolved_conflicted,
        },
        "coverage_guard": {
            "prev_matched_in_meta": prev_matched,
            "old_would_drop": would_drop(len(old_ids)),
            "new_would_drop": would_drop(len(new_ids)),
        },
    }


def _sum_series(results: list[dict]) -> dict:
    ok = [r for r in results if r["status"] in ("ok", "empty")]
    return {
        "series": len(ok),
        "api_priced_items": sum(r["api_priced_items"] for r in ok),
        "old_matched": sum(r["old_matched"] for r in ok),
        "new_matched": sum(r["new_matched"] for r in ok),
        "new_matches": sum(r["new_matches"]["count"] for r in ok),
        "new_matches_top_cardmaster_null": sum(
            r["new_matches"]["top_cardmaster_null_count"] for r in ok),
        "new_matches_top_other": sum(r["new_matches"]["top_other_count"] for r in ok),
        "new_matches_other_tier": sum(r["new_matches"]["other_tier_count"] for r in ok),
        "existing_price_changed": sum(r["existing_price_changed"]["count"] for r in ok),
        "existing_price_changed_ids": sorted(
            m for r in ok for m in r["existing_price_changed"]["ids"]),
        "lost_matches": sum(r["lost_matches"]["count"] for r in ok),
        "lost_match_ids": sorted(m for r in ok for m in r["lost_matches"]["ids"]),
        "conflict_old_cards": sum(r["conflict"]["old_cards"] for r in ok),
        "conflict_new_cards": sum(r["conflict"]["new_cards"] for r in ok),
        "conflict_old_events": sum(r["conflict"]["old_events"] for r in ok),
        "conflict_new_events": sum(r["conflict"]["new_events"] for r in ok),
        "conflict_newly_cards": sum(r["conflict"]["newly_conflicted_count"] for r in ok),
        "conflict_newly_ids": sorted(
            m for r in ok for m in r["conflict"]["newly_conflicted_ids"]),
        "conflict_resolved_cards": sum(r["conflict"]["resolved_count"] for r in ok),
    }


def build_report(*, selected: list[str], all_series: list[str], results: list[dict],
                 stop_reason: str | None, started_at: str, elapsed_sec: float,
                 http_stats: dict, source: str, note: str | None) -> dict:
    attempted = [r["series"] for r in results]
    fetched = [r for r in results if r["status"] in ("ok", "empty")]
    return {
        "kind": "price_parser_top_level_regression_dryrun",
        "started_at": started_at,
        "elapsed_sec": round(elapsed_sec, 1),
        "source": source,
        "note": note,
        "definitions": {
            "old_logic": "current resolve_item with top_series/top_num disabled",
            "new_logic": "current resolve_item unchanged (TIER_TOP enabled)",
            "same_response": True,
            "saved_prices_compared": False,
            "main_comparison": "matched prices before coverage-drop guard",
            "cardmaster_null": "winning item is TIER_TOP and parsed cm_series/cm_num are both null",
            "existing_price_changed": "matched by both logics with different price",
            "lost_matches": "matched by old only (saved price would be kept, not rewritten)",
            "conflict_cards": "cards excluded by same-tier price disagreement",
            "data_files_written": [],
        },
        "http": {
            "host": "api.soubapro.com",
            "min_interval_sec": fp.MIN_INTERVAL_SEC,
            "jitter_sec": fp.JITTER_SEC,
            "page_limit_per_series": fp.MAX_PAGES_PER_SET,
            "items_per_page": fp.SOUBAPRO_LIMIT,
            "stop_on_429_403": True,
            "stats": http_stats,
        },
        "scope": {
            "master_series_total": len(all_series),
            "selected_series": selected,
            "attempted_series": attempted,
            "fetch_success_series": [r["series"] for r in fetched],
            "empty_series": [r["series"] for r in results if r["status"] == "empty"],
            "failed_series": [r["series"] for r in results
                              if r["status"] not in ("ok", "empty")],
            "not_attempted_selected": [s for s in selected if s not in attempted],
            "unverified_master_series_count": len(
                [s for s in all_series if s not in {r["series"] for r in fetched}]),
            "unverified_master_series": [
                s for s in all_series if s not in {r["series"] for r in fetched}],
            "stop_reason": stop_reason,
        },
        "totals": {
            "all_measured": _sum_series(results),
            "m7": _sum_series([r for r in results if r["series"] == "M7"]),
            "non_m7": _sum_series([r for r in results if r["series"] != "M7"]),
        },
        "series_results": results,
    }


def merge_reports(reports: list[dict], all_series: list[str],
                  labels: list[str] | None = None) -> dict:
    """本実行＋失敗系列の再試行などを1つの結果にまとめる。

    系列ごとには取得成功（ok/empty）を失敗より優先し、同順位なら後の
    レポートを使う。各系列の旧／新比較は元の実行内で同じ応答から作られて
    いるので、実行をまたいで価格同士を比べることはない。"""
    selected: list[str] = []
    best: dict[str, dict] = {}
    http_stats: dict[str, dict[str, int]] = {}
    for report in reports:
        for series in report["scope"]["selected_series"]:
            if series not in selected:
                selected.append(series)
        for r in report["series_results"]:
            prev = best.get(r["series"])
            if (prev is None or r["status"] in ("ok", "empty")
                    or prev["status"] not in ("ok", "empty")):
                best[r["series"]] = r
        for host, stats in report.get("http", {}).get("stats", {}).items():
            agg = http_stats.setdefault(host, {})
            for k, v in stats.items():
                agg[k] = agg.get(k, 0) + v
    results = [best[s] for s in selected if s in best]
    merged = build_report(
        selected=selected, all_series=all_series, results=results,
        stop_reason=None, started_at=reports[0]["started_at"],
        elapsed_sec=sum(r.get("elapsed_sec", 0) for r in reports),
        http_stats=http_stats,
        source="merged dry-run reports (each series compared within its own response)",
        note=" | ".join(r.get("note") or "" for r in reports))
    merged["provenance"] = [
        {"label": (labels[i] if labels else None),
         "started_at": r["started_at"], "elapsed_sec": r.get("elapsed_sec"),
         "source": r.get("source"), "stop_reason": r["scope"].get("stop_reason"),
         "fetch_success_series": r["scope"]["fetch_success_series"],
         "failed_series": r["scope"]["failed_series"],
         "http_stats": r.get("http", {}).get("stats", {})}
        for i, r in enumerate(reports)]
    return merged


def _reject_data_path(path: Path, label: str) -> None:
    resolved, data = path.resolve(), fp.DATA.resolve()
    if resolved == data or data in resolved.parents:
        raise SystemExit(f"{label} に data/ 配下は指定できません: {path}")


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="価格パーサ変更の回帰ドライラン（data/ には書かない）")
    ap.add_argument("--series", help="対象系列（カンマ区切り。指定順に取得）")
    ap.add_argument("--all", action="store_true", help="マスターの全系列")
    ap.add_argument("--from-rows", help="--cache-rows で保存した行 JSON から再計算（API 不使用）")
    ap.add_argument("--merge", nargs="+", metavar="JSON",
                    help="既存の結果 JSON 群を系列単位で統合（API 不使用。成功を失敗より優先）")
    ap.add_argument("--cache-rows", help="取得したパース済み行の保存先（data/ 配下不可）")
    ap.add_argument("--output", required=True, help="結果 JSON（data/ 配下不可）")
    ap.add_argument("--time-budget-sec", type=float, default=900.0)
    ap.add_argument("--note", help="対象範囲の選び方など、結果 JSON に残す注記")
    a = ap.parse_args(argv)

    output = Path(a.output)
    _reject_data_path(output, "--output")
    cache_path = Path(a.cache_rows) if a.cache_rows else None
    if cache_path:
        _reject_data_path(cache_path, "--cache-rows")

    master = fp.load_master()
    idx = fp.build_index(master)
    known = {m["series"] for m in master.values() if m["series"]}
    all_series = sorted(known)
    meta = fp.load_json(fp.META_PATH, {})
    series_meta = (meta.get("sources", {}).get("tcgpro", {}).get("series", {})
                   if isinstance(meta, dict) else {})

    if a.merge:
        reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in a.merge]
        merged = merge_reports(reports, all_series, labels=a.merge)
        _write_json(output, merged)
        fp.log(f"結果: {output}")
        fp.log(f"scope: measured={len(merged['scope']['fetch_success_series'])} "
               f"failed={merged['scope']['failed_series']}")
        fp.log(f"non_m7: {json.dumps(merged['totals']['non_m7'], ensure_ascii=False)}")
        fp.log(f"m7: {json.dumps(merged['totals']['m7'], ensure_ascii=False)}")
        return 0

    cached: dict[str, list[dict] | None] = {}
    if a.from_rows:
        doc = json.loads(Path(a.from_rows).read_text(encoding="utf-8"))
        cached = doc["rows_by_series"]
        selected = list(cached)
        source = f"cached parsed rows: {a.from_rows}"
    elif a.all:
        selected = all_series
        source = "live api.soubapro.com public JSON"
    elif a.series:
        selected = [s.strip().upper() for s in a.series.split(",") if s.strip()]
        source = "live api.soubapro.com public JSON"
    else:
        ap.error("--series / --all / --from-rows のどれかが必要です")
    unknown = [s for s in selected if s not in known]
    if unknown:
        raise SystemExit(f"マスターにない系列: {unknown}")

    started = dt.datetime.now(fp.JST).isoformat(timespec="seconds")
    t0 = time.monotonic()
    http = GuardedHttp(deadline=t0 + a.time_budget_sec)
    results: list[dict] = []
    rows_by_series: dict[str, list[dict] | None] = {}
    stop_reason = None

    def checkpoint() -> None:
        _write_json(output, build_report(
            selected=selected, all_series=all_series, results=results,
            stop_reason=stop_reason, started_at=started,
            elapsed_sec=time.monotonic() - t0, http_stats=http.stats,
            source=source, note=a.note))
        if cache_path and not a.from_rows:
            _write_json(cache_path, {"started_at": started,
                                     "rows_by_series": rows_by_series})

    for n, series in enumerate(selected, 1):
        if not a.from_rows and http.out_of_time():
            stop_reason = f"time_budget ({a.time_budget_sec}s) before {series}"
            break
        if a.from_rows:
            rows = cached[series]
        else:
            try:
                rows = fp.fetch_soubapro_series(http, series, None)
            except RateLimitStop as e:
                stop_reason = f"rate_limit_or_block HTTP {e.code} at {series}; stopped without retry"
                fp.log(f"!! {stop_reason}")
                break
            rows_by_series[series] = rows
            if rows is None and http.out_of_time():
                results.append({"series": series, "status": "time_budget_incomplete"})
                stop_reason = f"time_budget ({a.time_budget_sec}s) during {series}"
                checkpoint()
                break
        if rows is None:
            # 通信失敗・ページ途中失敗・ページ上限。部分データは破棄済み
            results.append({"series": series, "status": "failed_or_page_limit"})
        else:
            prev = series_meta.get(series, {}).get("matched")
            results.append(compare_series(
                rows, series, idx, master, known,
                prev_matched=prev if isinstance(prev, int) else None))
        r = results[-1]
        fp.log(f"regression {n}/{len(selected)} {series}: {r['status']}"
               + (f" items={r['api_priced_items']} old={r['old_matched']} "
                  f"new={r['new_matched']} new_matches={r['new_matches']['count']} "
                  f"changed={r['existing_price_changed']['count']} "
                  f"lost={r['lost_matches']['count']} "
                  f"conflict_new={r['conflict']['new_cards']}"
                  if r["status"] in ("ok", "empty") else ""))
        checkpoint()

    checkpoint()
    report = json.loads(output.read_text(encoding="utf-8"))
    fp.log(f"結果: {output}")
    fp.log(f"scope: measured={len(report['scope']['fetch_success_series'])} "
           f"failed={report['scope']['failed_series']} stop={stop_reason}")
    fp.log(f"non_m7: {json.dumps(report['totals']['non_m7'], ensure_ascii=False)}")
    fp.log(f"m7: {json.dumps(report['totals']['m7'], ensure_ascii=False)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
