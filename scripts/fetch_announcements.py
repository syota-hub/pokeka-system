#!/usr/bin/env python3
"""新弾のイベント駆動取り込み（既存 watch-announcements 用）。

抽選監視のため workflow 自体は20分おきでも、ここではマスター全体を
重く巡回しない。ポケカ／ワンピースとも公式商品一覧の軽い差分確認だけを
通常回に行い、発表・カードリスト公開見込み・発売日・発売後の節目、または
低頻度棚卸しのときだけ対象弾を観測する。

タイトル単位で分離する。片方の取得失敗・異常・例外で、もう片方を止めない。
異常な回は各モジュールがそのタイトルの変更を丸ごと見送り、既存データを
保持する。ユーザーへの報告・確認・通知はしない。監査結果は標準出力と
data 内の機械用状態ファイルに残る。
"""

from __future__ import annotations

import copy
import json
import os
import sys
import datetime as dt
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from ingest_status import (  # noqa: E402
    JST, atomic_write_json as write_status, dry_run_due, iso, load_status,
    mark_checked_daily, mark_data_updated, record_result,
    status_write_needed)
from new_set_ingestion import run_pokemon  # noqa: E402
from onepiece_new_set_ingestion import run_onepiece  # noqa: E402

PRODUCTS_PATH = ROOT / "data" / "products.json"
STATUS_PATH = ROOT / "data" / "ingest-status.json"


def _atomic_write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True,
                  separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def merge_pokemon_products(audit: dict, path: Path = PRODUCTS_PATH) -> int:
    """成功した発表イベントの商品だけを products.json へ冪等に足す。

    既存レコードは手修正の可能性があるため一切上書きしない。取得失敗・
    安全弁見送り・例外の回は商品一覧も変更しない。
    """
    if audit.get("status") not in ("updated", "observed_no_change"):
        return 0
    products = audit.get("products") or []
    if not products:
        return 0
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {"updated_at": None, "items": []}
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("products.json schema anomaly")
    known = {it.get("id") for it in data["items"] if isinstance(it, dict)}
    known_codes = {
        str(it.get("code")).upper()
        for it in data["items"]
        if isinstance(it, dict) and it.get("code")
    }
    added = 0
    announced_at = str(audit.get("at") or "")[:10] or None
    for p in products:
        if not isinstance(p, dict) or not p.get("id") or not p.get("name"):
            continue
        if p["id"] in known or str(p.get("code") or "").upper() in known_codes:
            continue
        kind = p.get("kind") or "拡張パック"
        data["items"].append({
            "announced_at": announced_at,
            "cards_per_pack": p.get("cards_per_pack"),
            "code": p.get("code"),
            "id": p["id"],
            "kind": kind,
            # 公式商品ページの希望小売価格は1パック価格。箱定価は推測しない。
            "list_price": p.get("pack_list_price"),
            "name": f"{kind}「{p['name']}」",
            "pack_list_price": p.get("pack_list_price"),
            "release": p.get("release"),
            "series": p.get("series"),
            "url": p.get("url"),
        })
        known.add(p["id"])
        if p.get("code"):
            known_codes.add(str(p["code"]).upper())
        added += 1
    if added:
        data["updated_at"] = announced_at
        _atomic_write_json(path, data)
    return added


def _run_title(title: str, fn) -> dict:
    """モジュール外の想定外例外もタイトル内に閉じ込める。"""
    try:
        result = fn()
        if not isinstance(result, dict):
            return {"title": title, "status": "error",
                    "errors": ["ingestion returned a non-dict result"]}
        return result
    except Exception as e:  # noqa: BLE001 - 他タイトルと抽選監視を止めない
        return {"title": title, "status": "error",
                "errors": [f"{type(e).__name__}: {e}"]}


def _run_with_gate(title: str, fn, status: dict, now: dt.datetime) -> dict:
    state = status["titles"][title]
    armed = state["armed"] is True
    if not armed and not dry_run_due(state, now):
        return {"title": title, "status": "unarmed_waiting",
                "at": iso(now), "dry_run": True,
                "pending_milestones": state.get("pending_milestones") or []}
    result = _run_title(title, lambda: fn(
        dry_run=not armed,
        known_product_count=state.get("official_product_count")))
    result["armed"] = armed
    record_result(status, title, result, now=now, armed=armed)
    return result


def main(root: Path = ROOT, now=None) -> int:
    root = Path(root)
    now = now or dt.datetime.now(JST)
    if isinstance(now, str):
        now = dt.datetime.fromisoformat(now)
    if now.tzinfo is None:
        now = now.replace(tzinfo=JST)
    status_path = root / "data" / "ingest-status.json"
    status = load_status(status_path)
    status_before = copy.deepcopy(status)
    heartbeat_changed = mark_checked_daily(status, now)

    pokemon = _run_with_gate(
        "pokemon",
        lambda **kw: run_pokemon(root=root, now=now, **kw), status, now)
    # 未武装ドライランでは products.json を含むデータ書き込みをしない。
    if status["titles"]["pokemon"]["armed"]:
        try:
            pokemon["products_added"] = merge_pokemon_products(
                pokemon, PRODUCTS_PATH if root == ROOT else root / "data" / "products.json")
            if pokemon["products_added"]:
                # カード差分が無くても新商品一覧が増えた回は実データ更新。
                mark_data_updated(status, "pokemon",
                                  pokemon.get("at") or now)
        except Exception as e:  # noqa: BLE001 - 商品一覧異常でもワンピを止めない
            pokemon.setdefault("errors", []).append(
                f"products merge skipped: {type(e).__name__}: {e}")
            pokemon["products_added"] = 0
    else:
        pokemon["products_added"] = 0

    onepiece = _run_with_gate(
        "onepiece",
        lambda **kw: run_onepiece(root=root, now=now, **kw), status, now)

    # 状態・監査ログだけは未武装でも更新できるが、通常の変更なし観測
    # だけで20分ごとのcommitは作らない。生存確認は1日1回。
    if status_write_needed(status_before, status, heartbeat_changed):
        write_status(status_path, status)
    print(json.dumps({"pokemon": pokemon, "onepiece": onepiece,
                      "ingest_status": {
                          t: {"armed": status["titles"][t]["armed"],
                              "alert_needed": status["titles"][t]["alert_needed"],
                              "alert_reasons": status["titles"][t]["alert_reasons"]}
                          for t in status["titles"]}},
                     ensure_ascii=False, sort_keys=True))
    # 新弾処理の失敗で後続の抽選監視を止めない。異常は監査ログに残し、
    # 次の軽い差分確認・節目・棚卸しで自動再試行する。
    return 0

if __name__ == "__main__":
    sys.exit(main())
