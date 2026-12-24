#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ポケカ情報パイプライン（CardDex／源別結果／未充足キュー）のテスト。

ネットワーク不使用。M7 フィクスチャについて:
- ライブ実証（2026-12-17 調査）: CardDex ja-M7 は114行、シークレット
  36/36 の日本語名・番号・レアリティ・image_url。soubapro も価格36/36。
- ここで通すのは実形フィクスチャ。名前・番号・レアリティは既存の照合済み
  M7 スナップショット、応答の形（キー、meta、(MUR) 表記等）は実応答どおり。
  価格の数値と079以外の画像URL文字列はフィクスチャ用であり、ライブ値の
  コピーではない。コードがURLを推測生成していないことは、応答に入れた
  文字列がそのまま出ることで確認する。
"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_prices as fp  # noqa: E402
import ingest_pipeline as pipe  # noqa: E402
import new_set_ingestion as nsi  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "nsi_test_fixtures", Path(__file__).with_name("test_new_set_ingestion.py"))
_fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fx)
FakeHttp, M7_SECRETS = _fx.FakeHttp, _fx.M7_SECRETS

CARDDEX_RARITY = {"AR": "Illustration rare", "SR": "Ultra Rare",
                  "SAR": "Special illustration rare", "MUR": "Mega Hyper Rare"}
M7_INFO = {"code": "M7", "name": "ハドウシーカー", "release": "2026-11-27",
           "official_total": 78, "source_counts": {}, "cards": {},
           "source_urls": {}, "product": {"release": "2026-11-27",
                                          "series": "MEGA"}}


def carddex_http(cards=None, sets=None):
    if cards is None:
        cards = [{"id": f"ja-M7-{n}", "number": n, "name": name,
                  "name_en": "", "rarity": CARDDEX_RARITY[r],
                  "image_url": f"https://images.carddex.dev/cards/ja-M7/ja-M7-{n}.webp",
                  "image_small_url": None, "image_thumb_url": None}
                 for n, name, r, _ in M7_SECRETS]
    if sets is None:
        sets = [{"id": "ja-M7", "catalog": "ja", "name": "ハドウシーカー",
                 "release_date": "2026-11-27", "official_cards": 78,
                 "total_cards": 114, "set_code": "M7"}]
    return FakeHttp(json_data={
        "https://api.carddex.dev/v1/sets?catalog=ja": {"data": sets},
        "https://api.carddex.dev/v1/sets/ja-M7/cards?pageSize=250": {
            "data": cards,
            "meta": {"total": len(cards), "page": 1, "pageSize": 250,
                     "totalPages": 1}}})


class CardDexTest(unittest.TestCase):
    def test_id_from_response_not_guessed_and_contradiction_rejected(self):
        http = carddex_http()
        src = nsi.fetch_carddex(http, M7_INFO)
        self.assertEqual(src["metadata"]["set_id"], "ja-M7")
        self.assertIn("https://api.carddex.dev/v1/sets?catalog=ja", http.calls)
        bad = carddex_http(sets=[{"id": "ja-M7", "name": "べつの弾",
                                  "release_date": "2026-11-27",
                                  "official_cards": 78, "set_code": "M7"}])
        with self.assertRaises(nsi.SafetyError):
            nsi.fetch_carddex(bad, M7_INFO)
        self.assertIsNone(nsi.fetch_carddex(carddex_http(sets=[]), M7_INFO))

    def test_meta_mismatch_is_parse_error_and_same_group_as_tcgdex(self):
        http = carddex_http()
        doc = http.json_data[
            "https://api.carddex.dev/v1/sets/ja-M7/cards?pageSize=250"]
        doc["meta"]["total"] = 114  # 行数36と食い違う
        with self.assertRaises(nsi.SourceParseError):
            nsi.fetch_carddex(http, M7_INFO)
        self.assertEqual(nsi.source_provenance("carddex")["independence_group"],
                         "tcgdex")

    def test_m7_36_carddex_to_ids_images_and_soubapro_prices(self):
        src = nsi.fetch_carddex(carddex_http(), M7_INFO)
        self.assertEqual(len(src["cards"]), 36)
        master = _fx.empty_master()
        http = FakeHttp()
        plan = nsi.plan_ingestion(master, {"items": {}}, dict(M7_INFO), [src],
                                  http=http)
        cards = [x for x in plan["added"] if x.startswith("m7-0")
                 or x.startswith("m7-1")]
        self.assertEqual(len(cards), 36)
        self.assertEqual((cards[0], cards[-1]), ("m7-079", "m7-114"))
        # 目視前は表示用 images へ1件も入れない。候補とキューに36件残る。
        self.assertEqual(plan["images"]["items"], {})
        self.assertFalse([c for c in http.calls if c.startswith("HEAD ")])
        self.assertEqual(
            plan["card_state"]["m7-079"]["image_candidate"]["url"],
            "https://images.carddex.dev/cards/ja-M7/ja-M7-079.webp")
        self.assertEqual(len([x for x in plan["pending_upserts"]
                              if x["reason"] == "image_visual_check_pending"]),
                         36)
        prov = plan["card_state"]["m7-114"]["image_candidate"]["provenance"]
        self.assertEqual(prov["rights"], "not_granted_by_carddex_terms")
        self.assertEqual(prov["visual"], "not_checked")
        self.assertIn("Data by CardDex", prov["attribution"])
        self.assertEqual({c["status"] for c in plan["card_state"].values()},
                         {"confirmed"})  # 構造化源
        # soubapro 実形（素の名前とタグ付きを混ぜる。価格数値はフィクスチャ）
        m = {x["id"]: {"name": x["name"], "series": fp.series_of(x["id"]),
                       "num": fp.card_num(x["number"]), "rarity": x["rarity"]}
             for x in plan["master"]["singles"]}
        idx = fp.build_index(m)
        matched = {}
        for i, (n, name, r, _) in enumerate(M7_SECRETS):
            label = name if i % 2 else \
                f"{name} ({r}) {{{n}/078}} [M7/ハドウシーカー] [MEGA]"
            row = fp.parse_soubapro_item({
                "name": label, "highestPriceYen": 100 + i,
                "seriesCode": "M7", "modelNumber": f"{n}/078",
                "cardMaster": None, "sourceCount": 1})
            mid, tier, why = fp.resolve_item(row, "M7", idx, m, {"M7"})
            self.assertEqual((tier, why), (fp.TIER_TOP, "ok"), label)
            matched[mid] = row["price"]
        self.assertEqual(len(matched), 36)  # 価格照合36/36（フィクスチャ）

    def test_paging_and_200_zero_is_parse_error(self):
        row = lambda n: {"number": n, "name": "テストモン", "rarity": "Common",
                         "image_url": None}
        http = carddex_http(cards=[row("001")])
        base = "https://api.carddex.dev/v1/sets/ja-M7/cards?pageSize=250"
        http.json_data[base]["meta"] = {"total": 2, "page": 1, "pageSize": 250,
                                        "totalPages": 2}
        http.json_data[base + "&page=2"] = {
            "data": [row("002")],
            "meta": {"total": 2, "page": 2, "pageSize": 250, "totalPages": 2}}
        self.assertEqual(len(nsi.fetch_carddex(http, M7_INFO)["cards"]), 2)
        result = nsi._source_attempt(
            nsi._now("2027-01-25T10:00:00+09:00"), "cardstop", "unofficial",
            "https://example.jp/", lambda: nsi.fetch_cardlist(
                FakeHttp(text={"https://example.jp/": "<html>changed</html>"}),
                "cardstop", "https://example.jp/"))
        self.assertEqual(result["status"], "parse_error")

    def test_image_requires_name_and_rarity_match(self):
        trusted = {"source": "carddex", "kind": "structured",
                   "official_total": 2, "cards": [{
                       "number": "003/002", "name": "テストモン",
                       "rarity": "AR", "image": None}]}
        wrong = {"source": "x", "kind": "unofficial", "official_total": 2,
                 "cards": [{"number": "003/002", "name": "テストモン",
                            "rarity": "SR",
                            "image": "https://example.jp/003.jpg"}]}
        accepted, _ = nsi.consensus_cards([trusted, wrong])
        self.assertIsNone(accepted["003/002"]["image"])


def run_root(root, events, **kw):
    _fx.write_root(root, _fx.m8_master(),
                   {"official_links": _fx.LINKS_M8,
                    "sets": {"m8": _fx.m8_info(events, **kw)},
                    "last_inventory_at": "2027-01-20T09:00:00+09:00"})


DUE = [{"kind": "release_plus_3d", "at": "2027-01-25T09:00:00+09:00",
        "done_at": None},
       {"kind": "release_plus_30d", "at": "2027-02-21T09:00:00+09:00",
        "done_at": None}]
BODY = "003/002 AR Testmon テストモン"


class PipelineRunTest(unittest.TestCase):
    def test_one_source_fetch_error_others_continue_with_queue(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run_root(root, [dict(e) for e in DUE])
            http = FakeHttp(
                text={**_fx.official_text(), _fx.CARDSTOP_M8: BODY,
                      _fx.FUJI_M8: BODY},
                errors={"https://api.carddex.dev/v1/sets?catalog=ja":
                        nsi.SourceError("HTTP 429 carddex")})
            out = nsi.run_pokemon(root=root, now="2027-01-25T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "updated", out)  # 他源で規則充足
            by = {r["source"]: r["status"] for r in out["source_results"]
                  if r.get("code") == "m8"}
            self.assertEqual(by["carddex"], "fetch_error")
            self.assertEqual(by["tcgdex"], "unavailable")
            self.assertEqual(by["cardstop"], "ok")
            self.assertTrue(all("records" not in r
                                for r in out["source_results"]))
            self.assertEqual(out["events"][0]["milestone"], "release_plus_3d")
            state = _fx.read(root, "new-set-state.json")["pokemon"]
            item = state["pending"]["source:m8:carddex:cards"]
            self.assertEqual(item["reason"], "fetch_error")
            self.assertTrue(item["next_retry_at"] > "2027-01-25T10:00:00+09:00")
            self.assertIn("image:m8:m8-003:image", state["pending"])
            self.assertEqual(out["pending_summary"]["total"],
                             len(state["pending"]))
            self.assertTrue(out["data_changed"])

    def test_unlisted_milestone_not_completed_and_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run_root(root, [dict(e) for e in DUE])
            http = FakeHttp(text={**_fx.official_text()})  # 全源404
            out = nsi.run_pokemon(root=root, now="2027-01-25T10:00:00+09:00",
                                  http=http)
            state = _fx.read(root, "new-set-state.json")["pokemon"]
            self.assertFalse(state["sets"]["m8"]["events"][0]["done_at"])
            self.assertIn("card_list:m8:m8:cards", state["pending"])
            self.assertEqual(out["pending_summary"]["by_kind"]["card_list"], 1)
            before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
            dry = nsi.run_pokemon(root=root, now="2027-02-21T10:00:00+09:00",
                                  http=FakeHttp(text={**_fx.official_text(),
                                                      _fx.CARDSTOP_M8: BODY,
                                                      _fx.FUJI_M8: BODY}),
                                  dry_run=True)
            self.assertEqual(dry["status"], "dry_run")
            self.assertFalse(dry["data_changed"])
            self.assertEqual(before, {p.name: p.read_bytes()
                                      for p in (root / "data").iterdir()})

    def test_single_unofficial_queued_not_ingested(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run_root(root, [dict(e) for e in DUE])
            out = nsi.run_pokemon(
                root=root, now="2027-01-25T10:00:00+09:00",
                http=FakeHttp(text={**_fx.official_text(),
                                    _fx.CARDSTOP_M8: BODY}))
            self.assertNotIn("m8-003", [x["id"] for x in
                                        _fx.read(root, "master.json")["singles"]])
            state = _fx.read(root, "new-set-state.json")["pokemon"]
            self.assertIn("consensus:m8:m8-003:card", state["pending"])
            self.assertFalse(state["sets"]["m8"]["events"][0]["done_at"])

    def test_safety_failure_restores_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            run_root(root, [dict(e) for e in DUE],
                     source_counts={"cardstop": 1})
            body = ("001/002 C Testmon テストモン 001/002 C Other べつのモン "
                    "003/002 AR Testmon テストモン")  # 同一源重複矛盾=全体見送り
            out = nsi.run_pokemon(
                root=root, now="2027-01-25T10:00:00+09:00",
                http=FakeHttp(text={**_fx.official_text(),
                                    _fx.CARDSTOP_M8: body, _fx.FUJI_M8: body}))
            self.assertEqual(out["status"], "skipped_safety")
            state = _fx.read(root, "new-set-state.json")["pokemon"]
            info = state["sets"]["m8"]
            self.assertEqual(info["cards"], {})               # 途中状態なし
            self.assertFalse(info["events"][0]["done_at"])
            self.assertEqual(info["source_counts"], {"cardstop": 1})
            self.assertTrue(info["retry_after"])              # 再試行だけ残る

    def test_correction_only_is_data_changed_and_sets_untouched(self):
        master = _fx.m8_master()
        master["singles"].append({"id": "m8-003", "image": "https://example.jp/3.jpg",
                                  "jan": None, "name": "旧名",
                                  "number": "003/002", "rarity": "SR",
                                  "set": "テストシーカー"})
        master["sets"] = [{"category": "set", "id": "deck", "jan": None,
                           "list_price": None, "name": "デッキ",
                           "release": None, "series": "MEGA"}]
        info = _fx.m8_info(cards={"m8-003": {"status": "provisional",
                                             "number": "003/002"}})
        plan = nsi.plan_ingestion(master, None, info, [{
            "source": "carddex", "kind": "structured", "official_total": 2,
            "cards": [{"number": "003/002", "name": "正式名",
                       "rarity": "SAR", "image": None}]}], http=FakeHttp())
        self.assertEqual((plan["added"], plan["filled"]), ([], []))
        self.assertEqual(len(plan["corrections"]), 2)
        self.assertTrue(plan["data_changed"])
        # 実スキーマ: sets はデッキ商品。拡張は box+pack で、二重に足さない
        self.assertEqual(plan["master"]["sets"], master["sets"])
        self.assertFalse(plan["set_listing"]["master_sets_touched"])

    def test_queue_contract_upsert_resolve_due(self):
        q = {}
        item = {"kind": "image", "code": "m8", "entity_id": "m8-003",
                "field": "image", "status": "waiting", "reason": "image_missing",
                "next_retry_at": "2027-01-26T09:00:00+09:00"}
        pipe.queue_upsert(q, item, "2027-01-25T10:00:00+09:00")
        pipe.queue_upsert(q, item, "2027-01-25T11:00:00+09:00")
        self.assertEqual(len(q), 1)
        only = next(iter(q.values()))
        self.assertEqual(only["attempts"], 2)
        self.assertTrue(only["first_seen_at"].startswith("2027-01-25T10:"))
        self.assertEqual(pipe.queue_due(q, "2027-01-25T12:00:00+09:00"), [])
        self.assertEqual(len(pipe.queue_due(q, "2027-01-26T10:00:00+09:00")), 1)
        self.assertTrue(pipe.queue_resolve(q, only["key"]))

    def test_carddex_attribution_in_index(self):
        html = (Path(__file__).resolve().parents[1] / "index.html").read_text(
            encoding="utf-8")
        self.assertIn('Data by <a href="https://carddex.dev"', html)


if __name__ == "__main__":
    unittest.main()
