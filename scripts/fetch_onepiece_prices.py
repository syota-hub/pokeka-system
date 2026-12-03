#!/usr/bin/env python3
"""ワンピースカード価格の毎朝取得（daily-update 用）。

ポケカ側 fetch_prices.py と同じ流儀で、api.soubapro.com（トレカプロ相場）の
gameKey=one_piece_card_game の item を走査し、マスター
（data/onepiece-master.json）と照合して data/onepiece-prices.json を更新する。

照合ルール（2026-12-02 の構築ドライラン／Codex 設計 v0.1 から不変。緩めない）:
- 通常版は「修飾なし・正式名と完全一致（NFKC＋空白正規化のみ）」の候補だけ。
- 修飾（パラレル等）は対応する版種別にだけ照合する。スーパーパラレル/金パラレル/
  レッドパラレル/漫画系はマスターに同種別が無いため未照合（理由を記録）。
- 同じ (型番, 版種別, 収録先) バケットに候補が複数あれば未照合。
- 別版の価格を通常版に流用しない。通常版 item が無ければ未照合のまま。

出力 data/onepiece-prices.json:
  {"updated_at": "YYYY-MM-DD",
   "items": {"<masterId>": {"buyback": int|null, "flea": null, "psa": null, "sale": null}}}
  アプリは items 付き・平坦の両形式に対応する。日次運用では updated_at 付きで書く。
  あわせて data/onepiece-price-match-report.json に照合レポートを出す（監査用）。

失敗時の扱い（ポケカ側 fetch_prices.py の流儀）:
- 取得が全滅（item 0 件）または照合 0 件なら、前回ファイルを書き換えずに
  終了する（exit 0。ステップ側は continue-on-error でもある）。
- 一部クエリだけ失敗した回は、照合できた分の価格は前回値へマージするが、
  updated_at は前回のまま据え置く（鮮度日付は「全クエリ成功した日」を意味する）。
- 既存の価格は消さない：今回照合できなかったエントリは前回値を保持する。

走査クエリはマスターのセット一覧（OP/EB/ST/PRB の数字付きコード）から自動生成し、
広域クエリ（OP/EB/ST/PRB/P-）で補完する。新弾がマスターへ追加されれば自動で対象になる。

Python stdlib + curl（API 取得はドライラン時と同じ curl 経由）。
"""

import json
import os
import random
import re
import subprocess
import sys
import time
import unicodedata
import urllib.parse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
DATA_DIR = PKG / "data"
MASTER_PATH = DATA_DIR / "onepiece-master.json"
PRICES_PATH = DATA_DIR / "onepiece-prices.json"
REPORT_PATH = DATA_DIR / "onepiece-price-match-report.json"

API = "https://api.soubapro.com/cards/search"
UA = "pokeca-asset-bot/1.2 (+personal use; 1 run/day)"
LIMIT = 100
MAX_PAGES = 30
INTERVAL = 2.5
TIME_BUDGET_SEC = 12 * 60  # yml 側ステップ上限（15分）の内側に収める
JST = timezone(timedelta(hours=9))
BROAD_QUERIES = ["OP", "EB", "ST", "PRB", "P-"]


def log(msg: str) -> None:
    print(msg, flush=True)


def atomic_write_json(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


# ---------- API 収集（ドライラン版 price_match.py の collect と同一手順） ----------

def api_get(q, offset):
    params = urllib.parse.urlencode({"q": q, "limit": LIMIT, "offset": offset,
                                     "qualificationKind": "ungraded_unknown"})
    url = API + "?" + params
    last = None
    for attempt in range(6):
        try:
            r = subprocess.run(
                ["curl", "-sS", "--max-time", "60", "--compressed",
                 "-A", UA, "-H", "Accept: application/json",
                 "-H", "Accept-Language: ja,en;q=0.5", url],
                capture_output=True, timeout=90)
            if r.returncode == 0 and r.stdout:
                return json.loads(r.stdout.decode("utf-8"))
            last = RuntimeError("curl rc=" + str(r.returncode) + " " + r.stderr.decode("utf-8", "replace")[:120])
        except Exception as e:  # noqa: BLE001
            last = e
        time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"api failed q={q} offset={offset}: {last!r}")


def build_queries(master):
    codes = set()
    for s in master.get("sets", []):
        sid = (s.get("id") or "").upper()
        if re.fullmatch(r"(OP|EB|ST|PRB)\d+", sid):
            codes.add(sid)

    def key(c):
        m = re.fullmatch(r"(OP|EB|ST|PRB)(\d+)", c)
        order = {"OP": 0, "EB": 1, "ST": 2, "PRB": 3}[m.group(1)]
        return (order, int(m.group(2)))

    return sorted(codes, key=key) + BROAD_QUERIES


def collect(queries, deadline):
    """(items, failed_queries) を返す。クエリ単位の失敗は記録して続行する。"""
    items = {}
    failed = []
    for q in queries:
        if time.monotonic() > deadline:
            failed.append(q + " (time budget)")
            continue
        try:
            got = 0
            for page in range(MAX_PAGES):
                doc = api_get(q, page * LIMIT)
                batch = doc.get("items", [])
                for it in batch:
                    if it.get("gameKey") == "one_piece_card_game":
                        if it["comparisonKey"] not in items:
                            got += 1
                        items[it["comparisonKey"]] = it
                if not doc.get("hasMore") or not batch:
                    break
                time.sleep(INTERVAL + random.uniform(0, 1.0))
            log(f"q={q}: new={got} total_items={len(items)}")
        except Exception as e:  # noqa: BLE001
            log(f"q={q}: FAILED {e!r}")
            failed.append(q)
        time.sleep(INTERVAL + random.uniform(0, 1.0))
    log(f"collect done: {len(items)} items, failed_queries={failed}")
    return list(items.values()), failed


# ---------- 照合（ドライラン版 price_match.py の match と同一ルール） ----------

def norm_name(s):
    s = unicodedata.normalize("NFKC", s or "")
    s = re.sub(r"\s+", " ", s)
    return s.strip()


MOD_RE = re.compile(r"\(([^()]*)\)\s*$")


def parse_item_name(name):
    """末尾の半角括弧修飾を分解する。(base, [mods])"""
    mods = []
    rest = name or ""
    while True:
        m = MOD_RE.search(rest)
        if not m:
            break
        mods.insert(0, m.group(1))
        rest = rest[:m.start()]
    return rest.strip(), mods


STAMP_MODS = {"刻印あり", "刻印なし"}
KIND_BY_MOD = {
    "パラレル": "parallel",
    "スーパーパラレル": "super-parallel",
    "金パラレル": "gold-parallel",
    "レッドパラレル": "red-parallel",
    "漫画背景": "manga",
    "漫画絵": "manga",
    "SP": "sp",
    "sp": "sp",
}


def classify_mods(mods):
    """(kind, unknown_mods) を返す。kind=None は判定不能。"""
    unknown = []
    kinds = []
    for md in mods:
        if md in STAMP_MODS:
            continue
        if md in KIND_BY_MOD:
            kinds.append(KIND_BY_MOD[md])
        else:
            unknown.append(md)
    if unknown:
        return None, unknown
    if not kinds:
        return "standard", []
    # 複合修飾（例: パラレル+スーパーパラレル）は最も限定的な種別を代表とする
    priority = ["gold-parallel", "red-parallel", "super-parallel", "manga", "sp", "parallel"]
    for p in priority:
        if p in kinds:
            return p, []
    return kinds[0], []


def match(items, master):
    singles = master["singles"]
    # master buckets: (card_key, kind, printing) -> [entries]
    buckets = {}
    for e in singles:
        printing = e["printing"]
        buckets.setdefault((e["card_key"], e["variant"], printing), []).append(e)

    # 価格表記ゆれ対策: seriesCode のハイフン有無を吸収（OP-18 等は来ない想定だが保険）
    def norm_code(c):
        return (c or "").replace("-", "").upper()

    prices = {}
    report = {
        "items_total": len(items),
        "matched": 0,
        "tiers": {"standard_exact": 0, "variant_parallel": 0, "variant_sp": 0},
        "unmatched_reasons": {},
        "variant_blocked": 0,
        "examples": {},
        "modifier_tokens": {},
    }

    def unmatch(reason, item, extra=None):
        report["unmatched_reasons"][reason] = report["unmatched_reasons"].get(reason, 0) + 1
        ex = report["examples"].setdefault(reason, [])
        if len(ex) < 8:
            ex.append({"name": item.get("name"), "seriesCode": item.get("seriesCode"),
                       "modelNumber": item.get("modelNumber"),
                       "price": item.get("highestPriceYen"), **(extra or {})})

    for it in items:
        base, mods = parse_item_name(it.get("name"))
        for md in mods:
            report["modifier_tokens"][md] = report["modifier_tokens"].get(md, 0) + 1
        kind, unknown = classify_mods(mods)
        number = it.get("modelNumber")
        printing = norm_code(it.get("seriesCode"))
        if unknown:
            if mods:
                report["variant_blocked"] += 1
            unmatch("unknown_modifier", it, {"mods": mods})
            continue
        if kind in ("super-parallel", "gold-parallel", "red-parallel", "manga"):
            report["variant_blocked"] += 1
            unmatch("kind_not_in_master:" + kind, it, {"mods": mods})
            continue
        cands = buckets.get((number, kind, printing), [])
        if not cands:
            if kind != "standard":
                report["variant_blocked"] += 1
            unmatch("no_master_entry", it, {"kind": kind, "printing": printing})
            continue
        if len(cands) > 1:
            if kind != "standard":
                report["variant_blocked"] += 1
            unmatch("multiple_master_entries", it, {"kind": kind, "printing": printing,
                                                     "entries": [c["id"] for c in cands]})
            continue
        entry = cands[0]
        if norm_name(base) != norm_name(entry["name"]):
            if kind != "standard":
                report["variant_blocked"] += 1
            unmatch("name_mismatch", it, {"base": base, "master_name": entry["name"]})
            continue
        # 同一バケットに複数 item が来ていないかは後段で検証するため一旦保留リストへ
        it["_target"] = entry["id"]
        it["_kind"] = kind

    # バケット内の item 重複チェック（複数候補は未照合）
    by_target_bucket = defaultdict(list)
    for it in items:
        if "_target" in it:
            by_target_bucket[(it["modelNumber"], it["_kind"], norm_code(it.get("seriesCode")))].append(it)
    for key, group in by_target_bucket.items():
        if len(group) > 1:
            for it in group:
                if it["_kind"] != "standard":
                    report["variant_blocked"] += 1
                unmatch("multiple_items_same_bucket", it, {"bucket": list(key)})
                it.pop("_target", None)
    for it in items:
        tid = it.pop("_target", None)
        kind = it.pop("_kind", None)
        if tid is None:
            continue
        if tid in prices:
            unmatch("duplicate_target", it)
            continue
        prices[tid] = {"buyback": it.get("highestPriceYen"), "flea": None, "psa": None, "sale": None}
        report["matched"] += 1
        if kind == "standard":
            report["tiers"]["standard_exact"] += 1
        elif kind == "parallel":
            report["tiers"]["variant_parallel"] += 1
        elif kind == "sp":
            report["tiers"]["variant_sp"] += 1

    report["master_singles"] = len(singles)
    report["priced_entries"] = len(prices)
    report["match_rate_master"] = round(len(prices) / len(singles), 4) if singles else 0
    return prices, report


# ---------- 前回値の読み込み ----------

def load_previous():
    """(items, updated_at) を返す。平坦形式・items 付き形式の両対応。"""
    if not PRICES_PATH.exists():
        return {}, None
    try:
        data = json.loads(PRICES_PATH.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        log(f"previous prices unreadable, treating as empty: {e!r}")
        return {}, None
    if isinstance(data, dict) and isinstance(data.get("items"), dict):
        return data["items"], data.get("updated_at")
    if isinstance(data, dict):
        return data, None
    return {}, None


def write_step_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except OSError:
        pass


def main() -> int:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    if not MASTER_PATH.exists():
        raise SystemExit(f"マスターが見つかりません: {MASTER_PATH}")
    master = json.loads(MASTER_PATH.read_text(encoding="utf-8"))
    if not master.get("singles"):
        raise SystemExit("マスターの singles が 0 件です（形を確認してください）")

    prev_items, prev_updated = load_previous()
    log(f"previous: {len(prev_items)} priced entries, updated_at={prev_updated}")

    queries = build_queries(master)
    log(f"queries: {len(queries)}")
    deadline = time.monotonic() + TIME_BUDGET_SEC
    try:
        items, failed = collect(queries, deadline)
    except Exception as e:  # noqa: BLE001
        log(f"collect failed entirely: {e!r} -- keeping previous prices")
        return 0

    if not items:
        log("collected 0 items -- keeping previous prices, no write")
        return 0

    new_prices, report = match(items, master)
    if not new_prices:
        log("matched 0 entries -- keeping previous prices, no write")
        return 0

    merged = dict(prev_items)
    changed = 0
    for mid, p in new_prices.items():
        if merged.get(mid) != p:
            changed += 1
        merged[mid] = p

    full = not failed
    updated_at = today if full else prev_updated
    out = {}
    if updated_at:
        out["updated_at"] = updated_at
    out["items"] = merged
    atomic_write_json(PRICES_PATH, out)

    report["run"] = {
        "date": today,
        "mode": "full" if full else "partial",
        "failed_queries": failed,
        "prev_priced_entries": len(prev_items),
        "merged_priced_entries": len(merged),
        "values_changed_or_new": changed,
        "updated_at_written": updated_at,
    }
    report["priced_entries"] = len(merged)
    atomic_write_json(REPORT_PATH, report)

    summary = [
        "## One Piece prices",
        f"- date: {today} ({'full' if full else 'partial'} run)",
        f"- collected items: {len(items)}",
        f"- matched this run: {report['matched']} "
        f"(standard {report['tiers']['standard_exact']} / parallel {report['tiers']['variant_parallel']} / sp {report['tiers']['variant_sp']})",
        f"- priced entries in file: {len(merged)} (previous {len(prev_items)}, changed/new {changed})",
        f"- updated_at: {updated_at}",
    ]
    if failed:
        summary.append(f"- failed queries: {', '.join(failed)}")
    for line in summary:
        log(line)
    write_step_summary(summary)
    return 0


if __name__ == "__main__":
    sys.exit(main())
