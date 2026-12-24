#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画像目視ゲート／CardDex 上限・規約対応のテスト（ネットワーク不使用）。

Claude 監査 must-fix（2026-12-17）:
- 新規パイプライン画像は URL 単位の visual_checked 印があるものだけ表示へ。
- 既存表示画像は一斉に消さない。公式優先。CardDex は 30/min・1,000/day
  の内側で、429 でその回停止。保持は最小フィールドのみ。
"""
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import new_set_ingestion as nsi  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "nsi_fx_gate", Path(__file__).with_name("test_new_set_ingestion.py"))
_fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fx)
FakeHttp = _fx.FakeHttp

IMG = "https://images.carddex.dev/cards/ja-M8/ja-M8-003.webp"
OFFICIAL = "https://www.pokemon-card.com/ex/m8/assets/003.webp"


def src(name="carddex", kind="structured", image=IMG, **kw):
    card = {"number": "003/002", "name": "テストモン", "rarity": "AR",
            "image": image, **kw}
    return {"source": name, "kind": kind, "official_total": 2, "cards": [card]}


def info(mark=None, **kw):
    cards = {"m8-003": {"visual_checked": mark}} if mark is not None else {}
    return _fx.m8_info(cards=cards, **kw)


def mark(url=IMG):
    return {"url": url, "checked_at": "2027-01-24T10:00:00+09:00", "by": "test"}


class VisualGateTest(unittest.TestCase):
    def test_unchecked_stays_candidate_and_queue_not_images(self):
        http = FakeHttp()
        plan = nsi.plan_ingestion(_fx.m8_master(), {"items": {}}, info(),
                                  [src()], http=http)
        self.assertEqual(plan["images"]["items"], {})
        self.assertIsNone(plan["master"]["singles"][-1]["image"])
        st = plan["card_state"]["m8-003"]
        self.assertEqual(st["image_candidate"]["url"], IMG)
        self.assertFalse(st["image_candidate"]["visual_checked"])
        self.assertEqual(st["image_policy"], "candidate_only_visual_check_pending")
        q = [x for x in plan["pending_upserts"] if x["kind"] == "image"]
        self.assertEqual((q[0]["reason"], q[0]["detail"]["candidate_url"]),
                         ("image_visual_check_pending", IMG))
        self.assertFalse([c for c in http.calls if c.startswith("HEAD ")])

    def test_exact_url_mark_publishes_after_head(self):
        http = FakeHttp()
        plan = nsi.plan_ingestion(_fx.m8_master(), {"items": {}},
                                  info(mark()), [src()], http=http)
        self.assertEqual(plan["images"]["items"], {"m8-003": IMG})
        self.assertIn("HEAD " + IMG, http.calls)
        st = plan["card_state"]["m8-003"]
        self.assertEqual(st["image_policy"], "visual_checked")
        self.assertEqual(st["visual_checked"]["url"], IMG)  # 印を持ち越す
        self.assertFalse([x for x in plan["pending_upserts"]
                          if x["kind"] == "image"])

    def test_changed_url_and_boolean_mark_do_not_pass(self):
        for bad in (mark("https://images.carddex.dev/old.webp"), True,
                    {"checked_at": "2027-01-24"}):
            plan = nsi.plan_ingestion(_fx.m8_master(), {"items": {}},
                                      info(bad), [src()], http=FakeHttp())
            self.assertEqual(plan["images"]["items"], {}, bad)

    def test_existing_grandfathered_not_removed_or_replaced(self):
        old = "https://limitlesstcg.nyc3.cdn.digitaloceanspaces.com/tpc/M8/3.png"
        master = _fx.m8_master()
        master["singles"].append({"id": "m8-003", "image": None, "jan": None,
                                  "name": "テストモン", "number": "003/002",
                                  "rarity": "AR", "set": "テストシーカー"})
        for m in (None, mark()):  # 未確認でも目視済みでも既存表示は churn しない
            plan = nsi.plan_ingestion(master, {"items": {"m8-003": old}},
                                      info(m), [src()], http=FakeHttp())
            self.assertEqual(plan["images"]["items"]["m8-003"], old)
            self.assertEqual(plan["card_state"]["m8-003"]["image_policy"],
                             "existing_grandfathered")
            self.assertFalse([x for x in plan["pending_upserts"]
                              if x["kind"] == "image"])

    def test_unlicensed_existing_is_not_displayed_and_checked_replaces(self):
        master = _fx.m8_master()
        master["singles"].append({
            "id": "m8-003", "image": "https://www.fujicardshop.com/003.jpg",
            "jan": None, "name": "テストモン", "number": "003/002",
            "rarity": "AR", "set": "テストシーカー"})
        pending = nsi.plan_ingestion(master, None, info(), [src()],
                                     http=FakeHttp())
        self.assertEqual([x["reason"] for x in pending["pending_upserts"]
                          if x["kind"] == "image"],
                         ["image_visual_check_pending"])
        done = nsi.plan_ingestion(master, None, info(mark()), [src()],
                                  http=FakeHttp())
        self.assertEqual(done["master"]["singles"][-1]["image"], IMG)

    def test_official_priority_regardless_of_fetch_order(self):
        sources = [src(), src("official", "official", OFFICIAL)]
        accepted, _ = nsi.consensus_cards(sources)
        self.assertEqual([c["source"] for c in
                          accepted["003/002"]["image_candidates"]],
                         ["official", "carddex"])
        plan = nsi.plan_ingestion(_fx.m8_master(), {"items": {}}, info(),
                                  sources, http=FakeHttp())
        self.assertEqual(plan["card_state"]["m8-003"]["image_candidate"]["url"],
                         OFFICIAL)
        # 公式が未確認でも目視済み下位候補は出せる
        plan = nsi.plan_ingestion(_fx.m8_master(), {"items": {}}, info(mark()),
                                  sources, http=FakeHttp())
        self.assertEqual(plan["images"]["items"]["m8-003"], IMG)

    def test_corrected_card_keeps_unchecked_candidate_queued(self):
        master = _fx.m8_master()
        master["singles"].append({"id": "m8-003",
                                  "image": "https://example.jp/old.jpg",
                                  "jan": None, "name": "旧名",
                                  "number": "003/002", "rarity": "SR",
                                  "set": "テストシーカー"})
        i = _fx.m8_info(cards={"m8-003": {"status": "provisional",
                                          "number": "003/002"}})
        plan = nsi.plan_ingestion(master, None, i, [src()], http=FakeHttp())
        self.assertEqual(plan["master"]["singles"][-1]["image"],
                         "https://example.jp/old.jpg")  # 未確認では差し替えない
        q = [x for x in plan["pending_upserts"] if x["kind"] == "image"]
        self.assertEqual(q[0]["reason"], "image_visual_check_pending")
        self.assertTrue(q[0]["detail"]["existing_image_kept"])


class CardDexBudgetTest(unittest.TestCase):
    def test_schedule_arithmetic_under_limits(self):
        # 20分おき24時間=72回。API上限10/回 + robots最大2ホストでも内側。
        self.assertEqual(nsi.SCHEDULED_RUNS_PER_DAY_MAX, 72)
        self.assertLess(72 * (nsi.CARDDEX_REQUESTS_PER_RUN + 2),
                        nsi.CARDDEX_DAILY_LIMIT)
        self.assertLess(nsi.CARDDEX_DAILY_LOCAL_CAP, nsi.CARDDEX_DAILY_LIMIT)
        key, interval = nsi.PoliteHttp._throttle_policy("api.carddex.dev")
        self.assertEqual((key, interval), ("carddex.dev", 2.5))
        self.assertEqual(nsi.PoliteHttp._throttle_policy(
            "images.carddex.dev")[0], "carddex.dev")  # apiと画像で間隔共有
        self.assertLessEqual(60 / interval, 30)

    def test_per_run_and_daily_caps_make_no_extra_calls(self):
        http = FakeHttp(json_data={f"https://api.carddex.dev/{i}": {}
                                   for i in range(30)})
        b = nsi.CardDexBudget(date_utc="2027-01-25")
        for i in range(nsi.CARDDEX_REQUESTS_PER_RUN):
            b.get_json(http, f"https://api.carddex.dev/{i}")
        with self.assertRaises(nsi.SourceError):
            b.get_json(http, "https://api.carddex.dev/20")
        self.assertEqual(len(http.calls), nsi.CARDDEX_REQUESTS_PER_RUN)
        b = nsi.CardDexBudget(used_today=nsi.CARDDEX_DAILY_LOCAL_CAP - 1,
                              date_utc="2027-01-25")
        b.get_json(http, "https://api.carddex.dev/21")
        with self.assertRaises(nsi.SourceError):
            b.get_json(http, "https://api.carddex.dev/22")
        self.assertEqual(b.usage()["requests"], nsi.CARDDEX_DAILY_LOCAL_CAP)

    def test_429_stops_carddex_for_rest_of_run_and_listing_cached(self):
        http = FakeHttp(errors={"https://api.carddex.dev/v1/sets?catalog=ja":
                                nsi.SourceError("HTTP 429 carddex")})
        b = nsi.CardDexBudget()
        for _ in range(2):  # 2弾目でも再び叩かない
            with self.assertRaises(nsi.SourceError):
                nsi.fetch_carddex(http, _fx.m8_info(), b)
        self.assertEqual(len(http.calls), 1)
        self.assertTrue(b.blocked_429)

        ok = FakeHttp(json_data={
            "https://api.carddex.dev/v1/sets?catalog=ja": {"data": [{
                "id": "ja-M8", "name": "テストシーカー",
                "release_date": "2027-01-22", "official_cards": 2,
                "total_cards": 3, "set_code": "M8"}]},
            "https://api.carddex.dev/v1/sets/ja-M8/cards?pageSize=250": {
                "data": [{"number": "003", "name": "テストモン",
                          "rarity": "Illustration rare", "image_url": IMG,
                          "name_en": "x", "cardmarket_id": 1,
                          "tcgplayer_id": 2, "price": 999, "hp": 60}],
                "meta": {"total": 1, "page": 1, "pageSize": 250,
                         "totalPages": 1}}})
        b = nsi.CardDexBudget()
        first = nsi.fetch_carddex(ok, _fx.m8_info(), b)
        nsi.fetch_carddex(ok, _fx.m8_info(), b)
        self.assertEqual(b.run_requests, 3)  # 一覧1 + カード2（実行内メモ化）
        # 最小フィールド: 生データ・価格・外部IDを保持しない
        self.assertLessEqual(set(first["cards"][0]),
                             {"number", "name", "rarity", "image", "image_meta"})
        blob = json.dumps(first, ensure_ascii=False)
        for banned in ("cardmarket", "tcgplayer", "999", "name_en"):
            self.assertNotIn(banned, blob)

    def _root(self, root):
        events = [{"kind": "release_plus_3d",
                   "at": "2027-01-25T09:00:00+09:00", "done_at": None},
                  {"kind": "release_plus_30d",
                   "at": "2027-02-21T09:00:00+09:00", "done_at": None}]
        _fx.write_root(root, _fx.m8_master(),
                       {"official_links": _fx.LINKS_M8,
                        "sets": {"m8": _fx.m8_info(events, source_urls={})},
                        "last_inventory_at": "2027-01-20T09:00:00+09:00"})
        return FakeHttp(
            text={**_fx.official_text()},
            json_data={
                "https://api.carddex.dev/v1/sets?catalog=ja": {"data": [{
                    "id": "ja-M8", "name": "テストシーカー",
                    "release_date": "2027-01-22", "official_cards": 2,
                    "total_cards": 3, "set_code": "M8"}]},
                "https://api.carddex.dev/v1/sets/ja-M8/cards?pageSize=250": {
                    "data": [{"number": "003", "name": "テストモン",
                              "rarity": "Illustration rare",
                              "image_url": IMG}],
                    "meta": {"total": 1, "page": 1, "pageSize": 250,
                             "totalPages": 1}}})

    def test_counter_persisted_armed_but_dry_run_writes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            http = self._root(root)
            before = {p.name: p.read_bytes() for p in (root / "data").iterdir()}
            dry = nsi.run_pokemon(root=root, now="2027-01-25T10:00:00+09:00",
                                  http=http, dry_run=True)
            self.assertEqual(dry["carddex_usage"]["run_requests"], 2)
            self.assertEqual(before, {p.name: p.read_bytes()
                                      for p in (root / "data").iterdir()})
            out = nsi.run_pokemon(root=root, now="2027-01-25T10:00:00+09:00",
                                  http=self._root_http(http))
            self.assertEqual(out["status"], "updated", out)
            state = _fx.read(root, "new-set-state.json")["pokemon"]
            self.assertEqual(state["carddex_usage"]["requests"], 2)
            self.assertEqual(state["carddex_usage"]["date_utc"], "2027-01-25")
            rec = _fx.read(root, "master.json")["singles"][-1]
            self.assertIsNone(rec["image"])  # 目視前はカード行だけ
            self.assertEqual(state["pending"]["image:m8:m8-003:image"]["reason"],
                             "image_visual_check_pending")

    @staticmethod
    def _root_http(http):
        return FakeHttp(text=dict(http.text), json_data=dict(http.json_data))


class NoticesTest(unittest.TestCase):
    def test_referrerpolicy_attribution_and_mit_notice(self):
        pkg = Path(__file__).resolve().parents[1]
        html = (pkg / "index.html").read_text(encoding="utf-8")
        card_imgs = [line for line in html.splitlines() if "pk-thumb" in line
                     and "<img" in line]
        self.assertEqual(len(card_imgs), 3)
        self.assertTrue(all('referrerpolicy="no-referrer"' in x
                            for x in card_imgs))
        self.assertIn('Data by <a href="https://carddex.dev"', html)
        notice = (pkg / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
        self.assertIn("MIT License", notice)
        self.assertIn("TCGdex", notice)
        self.assertIn("Data by CardDex", notice)


if __name__ == "__main__":
    unittest.main()
