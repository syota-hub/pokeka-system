#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""new_set_ingestion（ポケカ、イベント駆動）のテスト。

実行: python3 -m unittest discover -s package/tests -p 'test_new_set*.py'
ネットワークは使わない（FakeHttp 注入）。
"""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import new_set_ingestion as nsi  # noqa: E402

INDEX = nsi.OFFICIAL_INDEX_URL
SERIES = "https://www.pokemon-card.com/rules/regulation/mega.html"
SV = "https://www.pokemon-card.com/rules/regulation/sv.html"
CARDSTOP_M8 = "https://price.cardstophk.com/en/cardlist/pokemon/m8/"
FUJI_M8 = "https://example.jp/card-lists/test/"


class FakeHttp:
    def __init__(self, text=None, json_data=None, errors=None, images=True):
        self.text = text or {}
        self.json_data = json_data or {}
        self.errors = errors or {}
        self.images = images
        self.calls = []

    def _get(self, table, url):
        self.calls.append(url)
        if url in self.errors:
            raise self.errors[url]
        if url not in table:
            raise nsi.SourceUnavailable(f"404 {url}")
        return copy.deepcopy(table[url])

    def get_text(self, url):
        return self._get(self.text, url)

    def get_json(self, url):
        return self._get(self.json_data, url)

    def verify_image(self, url):
        self.calls.append("HEAD " + url)
        return self.images if isinstance(self.images, bool) else url in self.images


def index_html():
    return ('<a href="/rules/regulation/mega.html">「ポケモンカードゲーム MEGA」 シリーズ</a>'
            '<a href="/rules/regulation/sv.html">「ポケモンカードゲーム スカーレット＆バイオレット」シリーズ</a>'
            # 実ページ同様、同じ一覧の再掲は一意化される
            '<a href="/rules/regulation/mega.html">「ポケモンカードゲーム MEGA」 シリーズ</a>')


def series_html(code="m8", name="テストシーカー"):
    return f'<a href="/ex/{code}/">拡張パック「{name}」</a>'


def official_text(code="m8", name="テストシーカー", page=None):
    return {INDEX: index_html(),
            SERIES: series_html(code, name) if page is None else page}


def empty_master():
    return {"singles": [], "boxes": [], "packs": [], "sets": [],
            "updated_at": "2026-12-16"}


def write_root(root, master, pokemon_state=None, images=None):
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data/master.json").write_text(
        json.dumps(master, ensure_ascii=False), encoding="utf-8")
    if images is not None:
        (root / "data/images.json").write_text(
            json.dumps(images, ensure_ascii=False), encoding="utf-8")
    state = {"official_links": {}, "sets": {}, "ignored_codes": [],
             "last_inventory_at": "2026-12-16T09:00:00+09:00", "audit": []}
    state.update(pokemon_state or {})
    (root / "data/new-set-state.json").write_text(
        json.dumps({"pokemon": state}, ensure_ascii=False), encoding="utf-8")
    return state


def read(root, name):
    return json.loads((root / "data" / name).read_text(encoding="utf-8"))


def m8_info(events=None, **kw):
    info = {"code": "M8", "name": "テストシーカー", "release": "2027-01-22",
            "product": {"release": "2027-01-22", "series": "MEGA",
                        "pack_list_price": 200},
            "official_total": 2, "source_urls": {"fuji": FUJI_M8},
            "source_counts": {}, "cards": {}, "status": "ingesting",
            "events": events or [], "retry_after": None}
    info.update(kw)
    return info


def m8_master():
    m = empty_master()
    m["singles"] = [{"id": "m8-001", "image": None, "jan": None,
                     "name": "テストモン", "number": "001/002", "rarity": "C",
                     "set": "テストシーカー"}]
    m["boxes"] = [{"category": "box", "id": "m8-box", "jan": None,
                   "list_price": None, "name": "テストシーカー",
                   "release": "2027-01-22", "series": "MEGA"}]
    m["packs"] = [{"id": "m8-box-pack", "name": "テストシーカー"}]
    return m


LINKS_M8 = {"m8": {"url": "https://www.pokemon-card.com/ex/m8/",
                   "text": "拡張パック「テストシーカー」"}}
OFFICIAL_BASELINE_M8 = {
    "official_links": LINKS_M8,
    "official_products": [{"code": "m8",
                           "url": "https://www.pokemon-card.com/ex/m8/",
                           "text": "拡張パック「テストシーカー」"}],
    "official_product_count": 1,
    "official_series_url": SERIES,
    "official_series_text": "「ポケモンカードゲーム MEGA」 シリーズ",
    "official_series_urls": [SERIES, SV],
    "official_series_count": 2,
}


class EventDrivenTest(unittest.TestCase):
    def test_no_change_does_no_heavy_fetch_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            events = [{"kind": "release", "at": "2027-01-22T09:00:00+09:00",
                       "done_at": None}]
            write_root(root, m8_master(),
                       {**OFFICIAL_BASELINE_M8,
                        "sets": {"m8": m8_info(events)}})
            before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
            http = FakeHttp(text={**official_text()})
            out = nsi.run_pokemon(root=root, now="2026-12-16T18:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "no_change")
            self.assertEqual(http.calls, [INDEX, SERIES])  # 索引＋最新シリーズだけ
            self.assertEqual(before,
                             {p.name: p.read_bytes() for p in (root / "data").iterdir()})

    def test_announcement_registers_product_milestones_box_pack_cards(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_root(root, empty_master())
            product = """<h1>ポケモンカードゲーム MEGA 拡張パック「テストシーカー」</h1>
              希望小売価格：200円（税込） 内容物：カード5枚入り
              発売日：2027年1月22日（金）"""
            tcg = {"id": "M8", "cardCount": {"official": 2, "total": 3},
                   "cards": [{"localId": "1", "name": "テストモン",
                              "image": "https://assets.tcgdex.net/ja/M/M8/001"},
                             {"localId": "2", "name": "テストex"},
                             {"localId": "3", "name": "テストモン"}]}
            http = FakeHttp(
                text={**official_text(),
                      "https://www.pokemon-card.com/ex/m8/": product},
                json_data={"https://api.tcgdex.net/v2/ja/sets/M8": tcg,
                           "https://api.tcgdex.net/v2/ja/cards/M8-1":
                               {"rarity": "Common"},
                           "https://api.tcgdex.net/v2/ja/cards/M8-2":
                               {"rarity": "Double rare"},
                           "https://api.tcgdex.net/v2/ja/cards/M8-3":
                               {"rarity": "Illustration rare"}})
            out = nsi.run_pokemon(root=root, now="2026-12-16T18:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "updated", out)
            self.assertEqual(out["products"][0]["pack_list_price"], 200)
            self.assertEqual(out["products"][0]["release"], "2027-01-22")
            master = read(root, "master.json")
            self.assertEqual([x["id"] for x in master["singles"]],
                             ["m8-001", "m8-002", "m8-003"])  # 日次価格が接頭辞で拾える
            self.assertIsNone(master["boxes"][0]["list_price"])  # 箱定価は推測しない
            self.assertEqual(master["packs"][0]["id"], "m8-box-pack")
            info = read(root, "new-set-state.json")["pokemon"]["sets"]["m8"]
            kinds = [e["kind"] for e in info["events"]]
            self.assertEqual(kinds, ["announcement", "card_list_expected",
                                     "release", "release_plus_3d",
                                     "release_plus_7d", "release_plus_30d",
                                     "release_plus_90d"])
            self.assertTrue(info["events"][0]["done_at"])
            self.assertFalse(info["events"][2]["done_at"])

    def test_milestone_reobserves_and_backfills_secret_provisionally(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            events = [{"kind": "release_plus_3d",
                       "at": "2027-01-25T09:00:00+09:00", "done_at": None},
                      {"kind": "release_plus_30d",
                       "at": "2027-02-21T09:00:00+09:00", "done_at": None}]
            write_root(root, m8_master(),
                       {"official_links": LINKS_M8,
                        "sets": {"m8": m8_info(events, cards={"m8-003": {
                            "visual_checked": {
                                "url": "https://example.jp/img/m8-003.jpg",
                                "checked_at": "2027-01-24", "by": "test"}}})},
                        "last_inventory_at": "2027-01-20T09:00:00+09:00"})
            http = FakeHttp(text={
                **official_text(),
                CARDSTOP_M8: "003/002 AR Testmon テストモン Third-party card image",
                FUJI_M8: ('<img src="https://example.jp/img/m8-003.jpg">'
                          "003/002 TestmonテストモンAR")})
            out = nsi.run_pokemon(root=root, now="2027-01-25T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "updated", out)
            self.assertEqual(out["heavy_observations"][0]["why"],
                             "milestone:release_plus_3d")
            rec = read(root, "master.json")["singles"][-1]
            self.assertEqual((rec["id"], rec["rarity"], rec["image"]),
                             ("m8-003", "AR", "https://example.jp/img/m8-003.jpg"))
            info = read(root, "new-set-state.json")["pokemon"]["sets"]["m8"]
            self.assertEqual(info["cards"]["m8-003"]["status"], "provisional")
            # 節目を消化した直後は、また重い取得をしない（冪等）。
            http2 = FakeHttp(text={**official_text()})
            out2 = nsi.run_pokemon(root=root, now="2027-01-25T11:00:00+09:00",
                                   http=http2)
            self.assertEqual(out2["status"], "no_change")
            self.assertEqual(http2.calls, [INDEX, SERIES])

    def test_fetch_failure_keeps_master_and_sets_retry(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            events = [{"kind": "release", "at": "2027-01-22T09:00:00+09:00",
                       "done_at": None}]
            write_root(root, m8_master(),
                       {"official_links": LINKS_M8,
                        "sets": {"m8": m8_info(events)},
                        "last_inventory_at": "2027-01-20T09:00:00+09:00"})
            before = (root / "data/master.json").read_bytes()
            http = FakeHttp(
                text={**official_text()},
                errors={"https://api.tcgdex.net/v2/ja/sets/M8":
                        nsi.SourceError("HTTP 503")})
            out = nsi.run_pokemon(root=root, now="2027-01-22T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "skipped_fetch_failure")
            self.assertEqual((root / "data/master.json").read_bytes(), before)
            info = read(root, "new-set-state.json")["pokemon"]["sets"]["m8"]
            self.assertTrue(info["retry_after"] > "2027-01-22T10:00:00+09:00")

    def test_abnormal_conflict_skips_whole_pokemon_change(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            events = [{"kind": "release", "at": "2027-01-22T09:00:00+09:00",
                       "done_at": None}]
            write_root(root, m8_master(),
                       {"official_links": LINKS_M8,
                        "sets": {"m8": m8_info(events)},
                        "last_inventory_at": "2027-01-20T09:00:00+09:00"})
            before = (root / "data/master.json").read_bytes()
            # 同一源内の重複矛盾（隔離対象でない安全異常）+ 正しい新規1枚。
            body = ("001/002 C Testmon テストモン 001/002 C Other べつのモン "
                    "003/002 AR Testmon テストモン")
            http = FakeHttp(text={**official_text(), CARDSTOP_M8: body,
                                  FUJI_M8: body})
            out = nsi.run_pokemon(root=root, now="2027-01-22T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "skipped_safety")
            self.assertEqual((root / "data/master.json").read_bytes(), before)


MEGA_PAGE = """
<a href="/ex/m7/">拡張パック「ハドウシーカー」</a>
<a href="https://www.30th.pokemon-card.com/product/m6a">拡張パック「30th CELEBRATION」</a>
<a href="/ex/m6/">拡張パック「ストームエメラルダ」</a>
<a href="/ex/m5/index.html">拡張パック「アビスアイ」</a>
<a href="/ex/m4/">拡張パック「ニンジャスピナー」</a>
<a href="/ex/m3/">拡張パック「ムニキスゼロ」</a>
<a href="/ex/m2a/">ハイクラスパック「MEGAドリームex」</a>
<a href="/ex/m2/">拡張パック「インフェルノX」</a>
<a href="/ex/m1/">拡張パック「メガブレイブ」</a>
<a href="/ex/m1/">拡張パック「メガシンフォニア」</a>
<a href="/ex/mc/">スタートデッキ100 バトルコレクション</a>
<a href="https://example.com/ex/zz/">拡張パック「外部」</a>
"""


class RegulationAndDegradedTest(unittest.TestCase):
    def test_real_shaped_mega_10_products_9_codes(self):
        series = nsi.parse_regulation_index(index_html())
        self.assertEqual([x["url"] for x in series], [SERIES, SV])
        parsed = nsi.parse_official_series(MEGA_PAGE, SERIES)
        self.assertEqual((parsed["product_count"], parsed["code_count"]), (10, 9))
        self.assertEqual(parsed["links"]["m6a"]["url"],
                         "https://www.30th.pokemon-card.com/product/m6a")
        self.assertTrue(parsed["links"]["m5"]["url"].endswith("/ex/m5/index.html"))
        self.assertEqual([x["text"] for x in parsed["products"]
                          if x["code"] == "m1"],
                         ["拡張パック「メガブレイブ」",
                          "拡張パック「メガシンフォニア」"])
        self.assertNotIn("mc", parsed["links"])
        self.assertNotIn("zz", parsed["links"])

    def test_known_m1l_m1s_and_old_codes_do_not_announce(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            master = empty_master()
            master["singles"] = [
                {"id": f"{c}-001", "image": None, "jan": None, "name": c,
                 "number": "001/001", "rarity": "C", "set": c}
                for c in ("m1l", "m1s", "m2", "m2a", "m3", "m4", "m5",
                          "m6", "m6a", "m7")]
            write_root(root, master)
            http = FakeHttp(text=official_text(page=MEGA_PAGE))
            out = nsi.run_pokemon(root=root, now="2026-12-17T17:00:00+09:00",
                                  http=http, dry_run=True)
            self.assertEqual(out["status"], "no_change", out)
            self.assertEqual((out["official_product_count"],
                              out["official_code_count"]), (10, 9))
            self.assertEqual(http.calls, [INDEX, SERIES])

    def test_unseen_first_series_is_new_and_count_baseline_resets(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_root(root, empty_master(), {
                **OFFICIAL_BASELINE_M8, "official_product_count": 10})
            nxt = "https://www.pokemon-card.com/rules/regulation/next.html"
            index = ('<a href="/rules/regulation/next.html">「次」シリーズ</a>'
                     + index_html())
            http = FakeHttp(text={
                INDEX: index,
                nxt: '<a href="/ex/n1/">拡張パック「次シーカー」</a>',
                "https://www.pokemon-card.com/ex/n1/":
                    "<h1>拡張パック「次シーカー」</h1>発売日：2027年9月1日"})
            out = nsi.run_pokemon(root=root, now="2027-08-01T10:00:00+09:00",
                                  http=http, known_product_count=10)
            self.assertEqual(out["status"], "updated", out)
            self.assertTrue(out["official_new_series"])
            self.assertIsNone(out["known_product_count"])
            self.assertEqual(out["trigger"], {"n1": "announcement"})
            state = read(root, "new-set-state.json")["pokemon"]
            self.assertEqual(state["official_series_url"], nxt)
            self.assertEqual(state["official_product_count"], 1)

    def test_old_series_returning_to_front_is_safety(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_root(root, m8_master(), OFFICIAL_BASELINE_M8)
            index = ('<a href="/rules/regulation/sv.html">「SV」シリーズ</a>'
                     '<a href="/rules/regulation/mega.html">「MEGA」シリーズ</a>')
            http = FakeHttp(text={INDEX: index})
            out = nsi.run_pokemon(root=root, now="2027-01-01T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "skipped_safety")
            self.assertTrue(out["degraded"])
            self.assertEqual(http.calls, [INDEX])

    @staticmethod
    def _degraded_root(root):
        events = [{"kind": "release", "at": "2027-01-22T09:00:00+09:00",
                   "done_at": None},
                  {"kind": "release_plus_30d",
                   "at": "2027-02-21T09:00:00+09:00", "done_at": None}]
        write_root(root, m8_master(), {
            **OFFICIAL_BASELINE_M8,
            "sets": {"m8": m8_info(events)},
            "last_inventory_at": "2026-01-01T09:00:00+09:00",
            "pending": {"source:m8:carddex:cards": {
                "key": "source:m8:carddex:cards", "kind": "source",
                "code": "m8", "entity_id": "carddex", "field": "cards",
                "status": "retry", "reason": "pipeline_source_added",
                "next_retry_at": "2027-01-22T09:00:00+09:00",
                "first_seen_at": "2027-01-22T09:00:00+09:00",
                "attempts": 0}}})

    def test_official_zero_processes_only_due_queue(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self._degraded_root(root)
            body = "003/002 AR Testmon テストモン"
            http = FakeHttp(text={**official_text(page="<html>changed</html>"),
                                  CARDSTOP_M8: body, FUJI_M8: body})
            out = nsi.run_pokemon(root=root, now="2027-01-22T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "skipped_safety", out)
            self.assertTrue(out["degraded"])
            self.assertEqual(out["trigger"], {"m8": "retry_due"})
            self.assertEqual(out["products"], [])
            self.assertTrue(out["data_changed"])
            self.assertIn("m8-003", [x["id"] for x in
                                     read(root, "master.json")["singles"]])
            state = read(root, "new-set-state.json")["pokemon"]
            for key, value in OFFICIAL_BASELINE_M8.items():
                self.assertEqual(state[key], value, key)
            self.assertFalse(state["sets"]["m8"]["events"][0]["done_at"])
            self.assertEqual(state["last_inventory_at"],
                             "2026-01-01T09:00:00+09:00")

    def test_fetch_failure_degraded_and_card_safety_rolls_back(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self._degraded_root(root)
            before = (root / "data/master.json").read_bytes()
            body = ("001/002 C Testmon テストモン 001/002 C Other べつのモン "
                    "003/002 AR Testmon テストモン")
            http = FakeHttp(text={CARDSTOP_M8: body, FUJI_M8: body},
                            errors={INDEX: nsi.SourceError("HTTP 503 official")})
            out = nsi.run_pokemon(root=root, now="2027-01-22T10:00:00+09:00",
                                  http=http)
            self.assertEqual(out["status"], "skipped_safety", out)
            self.assertTrue(out["degraded"])
            self.assertFalse(out["data_changed"])
            self.assertEqual((root / "data/master.json").read_bytes(), before)
            state = read(root, "new-set-state.json")["pokemon"]
            self.assertEqual(state["official_product_count"], 1)
            self.assertFalse(state["sets"]["m8"]["events"][0]["done_at"])
            self.assertEqual(state["last_inventory_at"],
                             "2026-01-01T09:00:00+09:00")
            self.assertTrue(state["sets"]["m8"]["retry_after"])

    def test_parse_failure_is_degraded_skip(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            write_root(root, m8_master(), OFFICIAL_BASELINE_M8)
            out = nsi.run_pokemon(root=root, now="2027-01-01T10:00:00+09:00",
                                  http=FakeHttp(text={INDEX: None}))
            self.assertEqual(out["status"], "skipped_safety")
            self.assertTrue(out["degraded"])
            self.assertIn("parse failure", out["errors"][0])


class PlanTest(unittest.TestCase):
    def src(self, name, cards, kind="unofficial"):
        return {"source": name, "kind": kind, "cards": cards,
                "official_total": 2}

    def test_single_unofficial_rumor_is_rejected(self):
        card = {"number": "003/002", "name": "テストモン", "rarity": "AR",
                "image": None}
        accepted, rejected = nsi.consensus_cards([self.src("a", [card])])
        self.assertEqual(accepted, {})
        self.assertEqual(rejected[0]["reason"], "no_two_source_consensus")

    def test_count_drop_and_duplicate_are_safety_errors(self):
        card = {"number": "003/002", "name": "テストモン", "rarity": "AR",
                "image": None}
        info = m8_info(source_counts={"a": 100})
        with self.assertRaises(nsi.SafetyError):
            nsi.plan_ingestion(m8_master(), None, info, [self.src("a", [card])])
        dup = [card, {**card, "name": "べつのモン"}]
        with self.assertRaises(nsi.SafetyError):
            nsi.plan_ingestion(m8_master(), None, m8_info(),
                               [self.src("a", dup)])

    def test_official_confirmed_conflict_quarantined_others_proceed(self):
        # M7実例の縮小形: 公式Cに対し構造化源だけU。既存を守り他行は入る
        cards = [{"number": "001/002", "name": "テストモン", "rarity": "U",
                  "image": "https://example.jp/wrong.jpg"},
                 {"number": "003/002", "name": "テストモン", "rarity": "AR",
                  "image": None}]
        info = m8_info(cards={"m8-001": {"status": "confirmed",
                                         "sources": ["official"],
                                         "number": "001/002"}})
        plan = nsi.plan_ingestion(m8_master(), None, info,
                                  [self.src("carddex", cards, "structured")])
        by_id = {x["id"]: x for x in plan["master"]["singles"]}
        self.assertEqual(by_id["m8-001"]["rarity"], "C")
        self.assertIsNone(by_id["m8-001"]["image"])  # 隔離行の画像も入れない
        self.assertIn("m8-003", by_id)
        self.assertNotIn("m8-001", plan["card_state"])  # 既存状態に触らない
        self.assertEqual(plan["alerts"], [])
        self.assertEqual(plan["quarantined"][0]["resolution"],
                         "existing_official_kept")

    def test_non_official_conflict_quarantined_with_manual_alert(self):
        cards = [{"number": "001/002", "name": "テストモン", "rarity": "U",
                  "image": None}]
        plan = nsi.plan_ingestion(m8_master(), None, m8_info(),
                                  [self.src("carddex", cards, "structured")])
        self.assertEqual(plan["master"]["singles"][0]["rarity"], "C")
        self.assertEqual(plan["alerts"][0]["type"], "existing_record_conflict")
        self.assertTrue(any(x["status"] == "manual"
                            for x in plan["pending_upserts"]))

    def test_systematic_conflicts_and_number_conflict_stay_safety(self):
        master = m8_master()
        master["singles"] = [
            {"id": f"m8-{i:03d}", "image": None, "jan": None,
             "name": f"モン{i}", "number": f"{i:03d}/002", "rarity": "C",
             "set": "テストシーカー"} for i in range(1, 5)]
        cards = [{"number": f"{i:03d}/002", "name": f"モン{i}",
                  "rarity": "U", "image": None} for i in range(1, 5)]
        with self.assertRaises(nsi.SafetyError):
            nsi.plan_ingestion(master, None, m8_info(),
                               [self.src("carddex", cards, "structured")])
        master["singles"][0]["number"] = "002/002"
        with self.assertRaises(nsi.SafetyError):
            nsi.plan_ingestion(master, None, m8_info(),
                               [self.src("carddex", cards[:1], "structured")])

    def test_remote_split_images_and_idempotent(self):
        card = {"number": "003/002", "name": "テストモン", "rarity": "AR",
                "image": "https://example.jp/m8-003.jpg"}
        sources = [self.src("a", [card]), self.src("b", [dict(card)])]
        info = m8_info(cards={"m8-003": {"visual_checked": {
            "url": card["image"], "checked_at": "2027-01-24", "by": "test"}}})
        plan = nsi.plan_ingestion(m8_master(), {"items": {}}, info,
                                  sources, http=FakeHttp())
        rec = plan["master"]["singles"][-1]
        self.assertIsNone(rec["image"])  # split では master は null 維持
        self.assertEqual(plan["images"]["items"]["m8-003"], card["image"])
        again = nsi.plan_ingestion(plan["master"], plan["images"], info,
                                   sources, http=FakeHttp())
        self.assertEqual((again["added"], again["filled"]), ([], []))
        self.assertEqual(again["master"], plan["master"])

    def test_unverified_image_is_not_adopted(self):
        card = {"number": "003/002", "name": "テストモン", "rarity": "AR",
                "image": "https://example.jp/missing-003.jpg"}
        plan = nsi.plan_ingestion(
            m8_master(), None,
            m8_info(cards={"m8-003": {"visual_checked": {
                "url": card["image"], "checked_at": "2027-01-24",
                "by": "test"}}}),
            [self.src("a", [card]), self.src("b", [dict(card)])],
            http=FakeHttp(images=False))
        self.assertIsNone(plan["master"]["singles"][-1]["image"])

    def test_cardlist_parser_both_formats(self):
        cardstop = nsi.parse_cardlist_html(
            "091/078 SR Sceptile ex ジュカインex Third-party card image "
            "114/078 MUR Mega Lucario Z ex メガルカリオZex", CARDSTOP_M8)
        fuji = nsi.parse_cardlist_html(
            "091/078 Sceptile exジュカインexSR 099/078 Pokégear 3.0ポケギア3.0SR",
            FUJI_M8)
        self.assertEqual([(c["name"], c["rarity"]) for c in cardstop],
                         [("ジュカインex", "SR"), ("メガルカリオZex", "MUR")])
        self.assertEqual([(c["name"], c["rarity"]) for c in fuji],
                         [("ジュカインex", "SR"), ("ポケギア3.0", "SR")])


# --- M7 36枚: 2026-12-16 に Fuji / Cardstop の両リストで全件一致を確認した
# スナップショット。画像URLは Fuji ページの Images 脚注（079-099）と
# 個別リンク（100-114）から正確にコピーしたもの。113 は公式ページでも確認。
_F = "https://www.fujicardshop.com/wp-content/uploads/2026/11/"
M7_SECRETS = [
    ("079", "マダツボミ", "AR", _F + "m7-serebii-20261127-079-215x300.jpg"),
    ("080", "キュウコン", "AR", _F + "m7-serebii-20261127-080-215x300.jpg"),
    ("081", "カメックス", "AR", _F + "m7-serebii-20261127-081-214x300.jpg"),
    ("082", "ブイゼル", "AR", _F + "m7-serebii-20261127-082-215x300.jpg"),
    ("083", "ヤレユータン", "AR", _F + "m7-serebii-20261127-083-215x300.jpg"),
    ("084", "ブリムオン", "AR", _F + "m7-serebii-20261127-084-214x300.jpg"),
    ("085", "リオル", "AR", _F + "m7-serebii-20261127-085-215x300.jpg"),
    ("086", "ルチャブル", "AR", _F + "m7-serebii-20261127-086-213x300.jpg"),
    ("087", "タイレーツ", "AR", _F + "m7-serebii-20261127-087-215x300.jpg"),
    ("088", "キラーメ", "AR", _F + "m7-serebii-20261127-088-215x300.jpg"),
    ("089", "ペルシアン", "AR", _F + "m7-serebii-20261127-089-215x300.jpg"),
    ("090", "レジギガス", "AR", _F + "m7-serebii-20261127-090-215x300.jpg"),
    ("091", "ジュカインex", "SR", _F + "m7-serebii-20261127-091-215x300.jpg"),
    ("092", "フローゼルex", "SR", _F + "m7-serebii-20261127-092-215x300.jpg"),
    ("093", "メガアブソルZex", "SR", _F + "m7-serebii-20261127-093-215x300.jpg"),
    ("094", "シンボラーex", "SR", _F + "m7-serebii-20261127-094-215x300.jpg"),
    ("095", "メガキラフロルex", "SR", _F + "m7-serebii-20261127-095-215x300.jpg"),
    ("096", "メガルカリオZex", "SR", _F + "m7-serebii-20261127-096-215x300.jpg"),
    ("097", "トゲデマルex", "SR", _F + "m7-serebii-20261127-097-215x300.jpg"),
    ("098", "メガガブリアスZex", "SR", _F + "m7-serebii-20261127-098-215x300.jpg"),
    ("099", "ポケギア3.0", "SR", _F + "m7-serebii-20261127-099-215x300.jpg"),
    ("100", "きずなのタスキ", "SR", _F + "m7-serebii-20261127-100.jpg"),
    ("101", "コルニの本気", "SR", _F + "m7-serebii-20261127-101.jpg"),
    ("102", "マキシの熱血", "SR", _F + "m7-serebii-20261127-102.jpg"),
    ("103", "レポーター", "SR", _F + "m7-serebii-20261127-103.jpg"),
    ("104", "ファイトアリーナ", "SR", _F + "m7-serebii-20261127-104.jpg"),
    ("105", "テレパス超エネルギー", "SR", _F + "m7-serebii-20261127-105.jpg"),
    ("106", "シャドー悪エネルギー", "SR", _F + "m7-serebii-20261127-106.jpg"),
    ("107", "マグネット鋼エネルギー", "SR", _F + "m7-serebii-20261127-107.jpg"),
    ("108", "メガアブソルZex", "SAR", _F + "m7-serebii-20261127-108.jpg"),
    ("109", "シンボラーex", "SAR", _F + "m7-serebii-20261127-109.jpg"),
    ("110", "メガルカリオZex", "SAR", _F + "m7-serebii-20261127-110.jpg"),
    ("111", "メガガブリアスZex", "SAR", _F + "m7-serebii-20261127-111.jpg"),
    ("112", "コルニの本気", "SAR", _F + "m7-serebii-20261127-112.jpg"),
    ("113", "マキシの熱血", "SAR", _F + "m7-113-japanese-official-20261106.webp"),
    ("114", "メガルカリオZex", "MUR", _F + "m7-serebii-20261127-114.jpg"),
]


class M7DryRunTest(unittest.TestCase):
    def test_m7_36_secrets_dry_run(self):
        master = empty_master()
        master["boxes"] = [{"category": "box", "id": "hadou-seeker-box",
                            "jan": None, "list_price": 6000,
                            "name": "ハドウシーカー", "release": "2026-11-27",
                            "series": "MEGA"}]
        master["packs"] = [{"id": "hadou-seeker-box-pack", "name": "ハドウシーカー"}]
        info = {"code": "M7", "name": "ハドウシーカー", "official_total": 78,
                "product": {"release": "2026-11-27", "series": "MEGA"},
                "source_counts": {}, "cards": {}, "source_urls": {}}
        fuji = [{"number": f"{n}/078", "name": name, "rarity": r, "image": img}
                for n, name, r, img in M7_SECRETS]
        cardstop = [{**c, "image": None} for c in fuji]
        official = [c for c in fuji if c["number"] == "113/078"]
        sources = [
            {"source": "official", "kind": "official", "cards": official,
             "official_total": 78},
            {"source": "fuji", "kind": "unofficial", "cards": fuji,
             "official_total": 78},
            {"source": "cardstop", "kind": "unofficial", "cards": cardstop,
             "official_total": 78},
        ]
        plan = nsi.plan_ingestion(master, None, info, sources, http=FakeHttp())
        self.assertEqual(len(plan["added"]), 36)
        self.assertEqual(plan["added"][0], "m7-079")
        self.assertEqual(plan["added"][-1], "m7-114")
        self.assertTrue(all(x["image"] is None for x in plan["master"]["singles"]))  # Fuji直リンク未許可
        statuses = [c["status"] for c in plan["card_state"].values()]
        self.assertEqual(statuses.count("confirmed"), 1)    # 113 公式
        self.assertEqual(statuses.count("provisional"), 35)  # 2ソース合意
        self.assertEqual(plan["rejected"], [])
        # 冪等: 同じスナップショットを再適用しても増えない。
        again = nsi.plan_ingestion(plan["master"], None, info, sources,
                                   http=FakeHttp())
        self.assertEqual((again["added"], again["filled"]), ([], []))


if __name__ == "__main__":
    unittest.main()
