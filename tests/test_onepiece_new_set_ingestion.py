#!/usr/bin/env python3
"""onepiece_new_set_ingestion.py のテスト（ネットワーク不使用、http 注入）。

実行: python3 package/tests/test_onepiece_new_set_ingestion.py
観点: イベント駆動（変化なしでは商品一覧1ページだけ／節目で再観測）、
新弾検知、パラレル/SP/再録の別レコード化、プロモ棚卸し、画像後日補完、
異常時見送り、冪等性、スーパーパラレル等を通常パラレルへ誤着地させないこと。
"""
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_onepiece_prices as F  # noqa: E402
import onepiece_new_set_ingestion as I  # noqa: E402

OP01_NAME = "ブースターパック ROMANCE DAWN【OP-01】"
OP19_NAME = "ブースターパック 応答せよ、世界【OP-19】"
ALL_MILESTONES = [I._milestone_label(o) for o in I.MILESTONE_OFFSETS]


def response_image(rid, query="1"):
    # フィクスチャ応答の data-src を絶対URL化した期待値（本番は生成しない）
    return (f"https://www.onepiece-cardgame.com/images/cardlist/card/"
            f"{rid}.png?{query}")


def row_html(rid, number, name, rarity, getinfo, category="CHARACTER",
             query="1"):
    return (
        f'<dl class="modalCol" id="{rid}"><dt>'
        f'<div class="infoCol"><span>{number}</span> | <span>{rarity}</span>'
        f' | <span>{category}</span></div>'
        f'<div class="cardName">{name}</div></dt><dd>'
        f'<div class="frontCol"><img class="lazy" '
        f'data-src="../images/cardlist/card/{rid}.png?{query}" '
        f'alt="{name}"></div>'
        f'<div class="feature"><h3>特徴</h3>麦わらの一味</div>'
        f'<div class="text"><h3>テキスト</h3>効果テキスト</div>'
        f'<div class="getInfo"><h3>入手情報</h3>{getinfo}'
        f'<div class="getInfoBtnCol"></div></div>'
        f'</dd><dd class="cardFaqWrap"></dd></dl>')


def index_html(extra=()):
    options = [("550101", OP01_NAME), ("550901", "プロモーションカード")]
    return "".join(f'<option value="{sid}">{name}</option>'
                   for sid, name in list(extra) + options)


def products_html(items):
    out = []
    for name, release, price, sid in items:
        out.append(
            f'<a href="/products/x.html"><span>ブースター</span> {name} '
            f'発売日{release}(土) メーカー希望小売価格 {price}円(税込)</a>')
        if sid:
            out.append(f'<a href="../cardlist/?series={sid}">収録カード</a>')
    # コード無し商品（スリーブ等）は差分に数えない
    out.append('<a href="/products/s.html">その他 オフィシャルカードスリーブ 17 '
               '発売日2026.12.19(土) メーカー希望小売価格 990円(税込)</a>')
    return "".join(out)


OP01_PRODUCT = (OP01_NAME, "2022.07.08", "198", "550101")
PROMO_PAGE = row_html("P-001", "P-001", "モンキー・D・ルフィ", "P", "大会プロモ")


class MockHttp:
    def __init__(self, pages=None, heads=()):
        self.pages = pages or {}
        self.heads = set(heads)
        self.calls = []

    def __call__(self, url, method="GET"):
        self.calls.append((method, url))
        if method == "HEAD":
            return (200, "") if url in self.heads else (404, "")
        page = self.pages.get(url)
        if page is None:
            return 404, ""
        return page if isinstance(page, tuple) else (200, page)

    def gets(self):
        return [u for m, u in self.calls if m == "GET"]


def single(vid, name, set_name, number, rarity, variant, printing, image="x"):
    return {"id": vid, "name": name, "set": set_name, "number": number,
            "rarity": rarity, "image": image, "jan": None,
            "title": "onepiece", "category": "CHARACTER",
            "traits": "麦わらの一味", "text": "効果テキスト",
            "card_key": number, "variant": variant, "printing": printing}


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "data").mkdir()
        self.master = {
            "title": "onepiece", "updated_at": "2026-12-10",
            "sets": [
                {"id": "op01", "name": OP01_NAME, "category": "set",
                 "series_id": "550101", "jan": None, "list_price": None,
                 "release": None, "series": "ワンピースカード"},
                {"id": "promo", "name": "プロモーションカード",
                 "category": "set", "series_id": "550901", "jan": None,
                 "list_price": None, "release": None,
                 "series": "ワンピースカード"}],
            "singles": [
                single("op01-001", "ロロノア・ゾロ", OP01_NAME, "OP01-001",
                       "L", "standard", "OP01"),
                single("op01-001~op01~parallel~art-a", "ロロノア・ゾロ",
                       OP01_NAME, "OP01-001", "L", "parallel", "OP01"),
                single("p-001", "モンキー・D・ルフィ", "大会プロモ", "P-001",
                       "P", "standard", "PROMO")]}
        self.state = {
            "version": 1, "title": "onepiece", "last_inventory_at": "2026-12-15",
            "products": {"OP01": {
                "name": OP01_NAME, "release": "2022-07-08", "list_price": 198,
                "series_id": "550101", "announced_at": "2026-12-02",
                "milestones_done": list(ALL_MILESTONES)}},
            "series": {
                "550101": {"code": "OP01", "name": OP01_NAME, "row_count": 2},
                "550901": {"code": "PROMO", "name": "プロモーションカード",
                           "row_count": 1}},
            "rows": {
                "OP01-001": {"variant_id": "op01-001", "card_key": "OP01-001",
                             "printing": "OP01", "kind": "standard", "key": None,
                             "series_id": "550101", "set_name": OP01_NAME},
                "OP01-001_p1": {
                    "variant_id": "op01-001~op01~parallel~art-a",
                    "card_key": "OP01-001", "printing": "OP01",
                    "kind": "parallel", "key": "art-a", "series_id": "550101",
                    "set_name": OP01_NAME},
                "P-001": {"variant_id": "p-001", "card_key": "P-001",
                          "printing": "PROMO", "kind": "standard", "key": None,
                          "series_id": "550901", "set_name": "大会プロモ"}},
            "audit": []}
        self.save()

    def tearDown(self):
        self.tmp.cleanup()

    def save(self):
        (self.root / "data/onepiece-master.json").write_text(
            json.dumps(self.master, ensure_ascii=False, indent=1), encoding="utf-8")
        (self.root / "data/onepiece-new-set-state.json").write_text(
            json.dumps(self.state, ensure_ascii=False, indent=1), encoding="utf-8")

    def load(self, name):
        return json.loads((self.root / "data" / name).read_text(encoding="utf-8"))

    def run_op(self, http, now="2026-12-16T18:00:00+09:00", **kw):
        return I.run_onepiece(root=self.root, now=now, http=http, **kw)

    def op19_page(self, extra=""):
        return "".join([
            row_html("OP19-001", "OP19-001", "モンキー・D・ルフィ", "L",
                     OP19_NAME, "LEADER"),
            row_html("OP19-001_p1", "OP19-001", "モンキー・D・ルフィ", "L",
                     OP19_NAME, "LEADER"),
            row_html("OP19-002", "OP19-002", "ナミ", "SR", OP19_NAME),
            row_html("OP01-001_p2", "OP01-001", "ロロノア・ゾロ", "SPカード",
                     OP19_NAME),
            row_html("OP01-002_r1", "OP01-002", "トラファルガー・ロー", "L",
                     OP19_NAME),
            extra])

    def op19_http(self, heads=(), page=None):
        return MockHttp({
            I.PRODUCTS_URL: products_html(
                [(OP19_NAME, "2027.02.27", "240", "550119"), OP01_PRODUCT]),
            I.CARDLIST_URL: index_html([("550119", OP19_NAME)]),
            I.CARDLIST_URL + "?series=550119": page or self.op19_page(),
            I.CARDLIST_URL + "?series=550901": PROMO_PAGE,
        }, heads=heads)

    # ---- イベント駆動 ----
    def test_no_change_fetches_only_light_products_page(self):
        before = {p.name: p.read_bytes()
                  for p in (self.root / "data").iterdir()}
        http = MockHttp({I.PRODUCTS_URL: products_html([OP01_PRODUCT])})
        r = self.run_op(http)
        self.assertEqual(r["status"], "no_change")
        self.assertEqual(http.calls, [("GET", I.PRODUCTS_URL)],
                         "変化なしではカードリスト・画像を取得しない")
        self.assertEqual(before, {p.name: p.read_bytes()
                                  for p in (self.root / "data").iterdir()})

    def test_announcement_registers_product_and_release_only(self):
        http = MockHttp({
            I.PRODUCTS_URL: products_html(
                [(OP19_NAME, "2027.02.27", "240", None), OP01_PRODUCT]),
            I.CARDLIST_URL: index_html()})   # カードリスト未公開
        r = self.run_op(http)
        self.assertEqual(r["status"], "ok")
        self.assertEqual(r["new_singles"], 0)
        self.assertNotIn(I.CARDLIST_URL + "?series=550119", http.gets())
        p = self.load("onepiece-new-set-state.json")["products"]["OP19"]
        self.assertEqual(p["release"], "2027-02-27")
        self.assertEqual(p["list_price"], 240)
        self.assertEqual(p["milestones_done"], [])

    def test_milestone_reobservation_fills_late_rows_and_images(self):
        self.state["last_inventory_at"] = "2027-02-19"
        self.save()
        official = response_image("OP19-001")
        http = self.op19_http(heads=[official])
        r = self.run_op(http, now="2027-02-20T12:00:00+09:00")
        self.assertFalse(any("limitless" in u for _, u in http.calls),
                         "LimitlessパターンURLを取りに行かない")
        self.assertEqual(r["status"], "ok", r)
        # 節目と節目の間: 商品一覧だけ
        http = self.op19_http()
        r = self.run_op(http, now="2027-02-21T12:00:00+09:00")
        self.assertEqual(r["status"], "no_change")
        self.assertEqual(http.calls, [("GET", I.PRODUCTS_URL)])
        # 発売+3日の節目: 後追いパラレルと欠けていた画像を埋める
        state = self.load("onepiece-new-set-state.json")
        state["last_inventory_at"] = "2027-02-28"   # 棚卸しではなく節目で起動
        (self.root / "data/onepiece-new-set-state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        late = row_html("OP19-002_p1", "OP19-002", "ナミ", "SR", OP19_NAME)
        heads = [response_image(rid) for rid in
                 ("OP19-001_p1", "OP19-002", "OP19-002_p1", "OP01-001_p2",
                  "OP01-002_r1")]
        r = self.run_op(self.op19_http(heads=heads,
                                       page=self.op19_page(extra=late)),
                        now="2027-03-02T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        self.assertIn("milestone", [t["type"] for t in r["triggers"]])
        self.assertNotIn("inventory", [t["type"] for t in r["triggers"]])
        singles = {e["id"]: e
                   for e in self.load("onepiece-master.json")["singles"]}
        self.assertIn("op19-002~op19~parallel~art-a", singles)
        self.assertTrue(all(e["image"] for e in singles.values()))
        self.assertEqual(singles["op19-001"]["image"], official,
                         "既存画像は上書きしない")

    # ---- 取り込み本体 ----
    def test_new_set_parallel_sp_reprint_and_set_list(self):
        heads = [response_image("OP19-001"), response_image("OP19-001_p1")]
        http = self.op19_http(heads=heads)
        r = self.run_op(http, now="2027-02-20T12:00:00+09:00")
        self.assertFalse(any("limitless" in u for _, u in http.calls))
        self.assertEqual([x for x in r["source_results"]
                          if x["source"] == "limitless"][0]["status"],
                         "unavailable")
        self.assertEqual(r["status"], "ok", r)
        master = self.load("onepiece-master.json")
        singles = {e["id"]: e for e in master["singles"]}
        self.assertEqual(set(r["new_single_ids"]), {
            "op19-001", "op19-001~op19~parallel~art-a", "op19-002",
            "op01-001~op19~sp~art-a", "op01-002~op19~standard~reprint-a"})
        self.assertEqual(singles["op01-001~op19~sp~art-a"]["variant"], "sp")
        self.assertEqual(singles["op19-001"]["image"],
                         response_image("OP19-001"),
                         "応答内data-srcをクエリ込みでそのまま")
        self.assertEqual(singles["op19-001~op19~parallel~art-a"]["image"],
                         response_image("OP19-001_p1"))
        self.assertIsNone(singles["op19-002"]["image"],
                          "実在確認できない画像は書かない")
        new_set = [s for s in master["sets"] if s["id"] == "op19"][0]
        self.assertEqual((new_set["series_id"], new_set["release"],
                          new_set["list_price"]),
                         ("550119", "2027-02-27", 240))
        self.assertTrue({e["variant"] for e in master["singles"]}
                        <= I.VARIANTS, "スーパー/金等を推測で作らない")

    def test_super_and_gold_prices_never_land_on_parallel(self):
        r = self.run_op(self.op19_http(), now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        master = self.load("onepiece-master.json")

        def item(name, price):
            return {"name": name, "seriesCode": "OP19",
                    "modelNumber": "OP19-001", "highestPriceYen": price,
                    "comparisonKey": name, "gameKey": "one_piece_card_game"}

        for name in ("【スーパーパラレル】OP19-001 モンキー・D・ルフィ L",
                     "モンキー・D・ルフィ(パラレル)(金パラレル)",
                     "【レッドパラレル】OP19-001 モンキー・D・ルフィ L"):
            prices, _ = F.match([item(name, 999999)], master)
            self.assertEqual(prices, {}, name)
        # 通常パラレルは既存の日次照合がそのまま拾える
        prices, _ = F.match(
            [item("【パラレル】OP19-001 モンキー・D・ルフィ L", 30000)],
            master)
        self.assertEqual(list(prices), ["op19-001~op19~parallel~art-a"])
        self.assertIn("OP19", F.build_queries(master),
                      "価格走査クエリに新弾が自動で入る")

    def test_inventory_picks_up_promo_additions(self):
        self.state["last_inventory_at"] = "2026-12-01"
        self.save()
        page = PROMO_PAGE + "".join([
            row_html("P-002", "P-002", "ナミ", "P", "新しい大会プロモ"),
            row_html("P-001_p1", "P-001", "モンキー・D・ルフィ", "P",
                     "新しい大会プロモ")])
        http = MockHttp({
            I.PRODUCTS_URL: products_html([OP01_PRODUCT]),
            I.CARDLIST_URL: index_html(),
            I.CARDLIST_URL + "?series=550901": page})
        r = self.run_op(http)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual([t["type"] for t in r["triggers"]], ["inventory"])
        singles = {e["id"]: e
                   for e in self.load("onepiece-master.json")["singles"]}
        self.assertEqual(singles["p-002"]["set"], "新しい大会プロモ")
        self.assertIn("p-001~promo~parallel~art-a", singles)
        self.assertNotIn(I.CARDLIST_URL + "?series=550101", http.gets(),
                         "棚卸しでも全シリーズは取得しない")

    def test_idempotent(self):
        r = self.run_op(self.op19_http(), now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        first = self.load("onepiece-master.json")
        state = self.load("onepiece-new-set-state.json")
        state["last_inventory_at"] = "2027-02-01"    # 棚卸しを強制
        (self.root / "data/onepiece-new-set-state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        r = self.run_op(self.op19_http(), now="2027-02-21T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(r["new_singles"], 0)
        again = self.load("onepiece-master.json")
        self.assertEqual([e["id"] for e in again["singles"]],
                         [e["id"] for e in first["singles"]])

    # ---- 安全弁 ----
    def test_shrink_aborts_whole_change(self):
        self.state["last_inventory_at"] = "2026-12-01"
        self.save()
        before = (self.root / "data/onepiece-master.json").read_bytes()
        http = MockHttp({
            I.PRODUCTS_URL: products_html([OP01_PRODUCT]),
            I.CARDLIST_URL: index_html(),
            I.CARDLIST_URL + "?series=550901":
                row_html("P-002", "P-002", "ナミ", "P", "プロモ")})  # P-001 消失
        r = self.run_op(http)
        self.assertEqual(r["status"], "aborted")
        self.assertIn("known_rows_disappeared", r["error"])
        self.assertEqual(before,
                         (self.root / "data/onepiece-master.json").read_bytes())

    def test_id_collision_aborts(self):
        self.master["singles"].append(single(
            "op19-001", "手入力の別カード", OP19_NAME, "OP19-001", "L",
            "standard", "OP19"))
        self.save()
        before = (self.root / "data/onepiece-master.json").read_bytes()
        r = self.run_op(self.op19_http(), now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "aborted")
        self.assertIn("id_collision", r["error"])
        self.assertEqual(before,
                         (self.root / "data/onepiece-master.json").read_bytes())

    def test_fetch_failure_and_duplicate_rows_abort(self):
        before = (self.root / "data/onepiece-master.json").read_bytes()
        r = self.run_op(MockHttp({I.PRODUCTS_URL: (500, "")}))
        self.assertEqual(r["status"], "aborted")
        self.assertEqual(r["error_kind"], "fetch_error")
        dup = self.op19_page() + row_html("OP19-002", "OP19-002", "ナミ",
                                          "SR", OP19_NAME)
        r = self.run_op(self.op19_http(page=dup),
                        now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "aborted")
        self.assertEqual(r["error_kind"], "safety_error")
        self.assertIn("duplicate_rowid", r["error"])
        self.assertEqual(before,
                         (self.root / "data/onepiece-master.json").read_bytes())

    def test_dry_run_writes_nothing(self):
        before = {p.name: p.read_bytes()
                  for p in (self.root / "data").iterdir()}
        r = self.run_op(self.op19_http(), now="2027-02-20T12:00:00+09:00",
                        dry_run=True)
        self.assertEqual((r["status"], r["new_singles"]), ("ok", 5))
        planned = r["planned_changes"]
        self.assertFalse(planned["applied"])
        self.assertEqual([x["id"] for x in planned["reprints"]],
                         ["op01-002~op19~standard~reprint-a"])
        self.assertTrue(all(not x["existing_id_collision"] and
                            not x["existing_record_rewritten"]
                            for x in planned["new_singles"]))
        self.assertEqual(planned["existing_record_changes"], [])
        self.assertEqual(before, {p.name: p.read_bytes()
                                  for p in (self.root / "data").iterdir()})

    # ---- 明示パイプライン / 未充足キュー ----
    def test_unlisted_milestone_stays_pending_and_is_not_refetched_heavily(self):
        self.state["products"]["OP19"] = {
            "name": OP19_NAME, "release": "2026-12-19", "list_price": 240,
            "series_id": None, "announced_at": "2026-12-01",
            "milestones_done": []}
        self.save()
        pages = {I.PRODUCTS_URL: products_html(
                     [(OP19_NAME, "2026.12.19", "240", None), OP01_PRODUCT]),
                 I.CARDLIST_URL: index_html()}
        r = self.run_op(MockHttp(pages), now="2026-12-16T18:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        state = self.load("onepiece-new-set-state.json")
        self.assertEqual(state["products"]["OP19"]["milestones_done"], [],
                         "未掲載で節目完了にしない")
        item = state["pending"]["card_list:OP19:OP19:series"]
        self.assertEqual(item["reason"], "series_not_listed")
        self.assertTrue(item["next_retry_at"] > "2026-12-16T18:20")
        self.assertEqual(r["pending_summary"]["by_kind"], {"card_list": 1})
        self.assertEqual(len(r["pending_milestones"]), 2)
        http = MockHttp(pages)
        r = self.run_op(http, now="2026-12-16T18:20:00+09:00")
        self.assertEqual(r["status"], "no_change")
        self.assertEqual(http.calls, [("GET", I.PRODUCTS_URL)],
                         "期限前は20分ごとに重く取り直さない")

    def test_series_fetch_failure_keeps_snapshot_plus_queue_only(self):
        self.state["last_inventory_at"] = "2027-02-19"
        self.save()
        op20 = OP19_NAME.replace("応答せよ、世界", "テスト").replace("19", "20")
        before_state = self.load("onepiece-new-set-state.json")
        before_master = (self.root / "data/onepiece-master.json").read_bytes()
        http = MockHttp({
            I.PRODUCTS_URL: products_html(
                [(op20, "2027.02.27", "240", "550120"),
                 (OP19_NAME, "2027.02.27", "240", "550119"), OP01_PRODUCT]),
            I.CARDLIST_URL: index_html([("550119", OP19_NAME),
                                        ("550120", op20)]),
            I.CARDLIST_URL + "?series=550119": self.op19_page(),
            I.CARDLIST_URL + "?series=550120": (500, "")})
        r = self.run_op(http, now="2027-02-20T12:00:00+09:00")
        self.assertEqual((r["status"], r["error_kind"]),
                         ("aborted", "fetch_error"))
        self.assertEqual(before_master,
                         (self.root / "data/onepiece-master.json").read_bytes())
        state = self.load("onepiece-new-set-state.json")
        for k in ("products", "series", "rows", "last_inventory_at"):
            self.assertEqual(state[k], before_state[k],
                             f"master未反映の{k}を残さない")
        self.assertIn("card_list:OP20:550120:page", state["pending"])
        self.assertTrue(state["audit"])
        self.assertTrue(any(x["status"] == "fetch_error"
                            for x in r["source_results"]))

    def test_fetch_failure_retry_time_prevents_heavy_refetch(self):
        self.state["last_inventory_at"] = "2027-02-19"
        self.save()
        http = self.op19_http()
        http.pages[I.CARDLIST_URL + "?series=550119"] = (500, "")
        r = self.run_op(http, now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["error_kind"], "fetch_error")
        http = self.op19_http()
        r = self.run_op(http, now="2027-02-20T12:20:00+09:00")
        self.assertEqual(r["status"], "no_change")
        self.assertEqual(http.calls, [("GET", I.PRODUCTS_URL)])

    def test_image_pending_then_retry_due_fills_from_fresh_response(self):
        self.state["last_inventory_at"] = "2027-02-19"
        self.save()
        r = self.run_op(self.op19_http(), now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(r["pending_summary"]["by_kind"], {"image": 5})
        state = self.load("onepiece-new-set-state.json")
        state["products"]["OP19"]["milestones_done"] = list(ALL_MILESTONES)
        state["last_inventory_at"] = "2027-02-27"
        (self.root / "data/onepiece-new-set-state.json").write_text(
            json.dumps(state, ensure_ascii=False), encoding="utf-8")
        heads = [response_image(x) for x in
                 ("OP19-001", "OP19-001_p1", "OP19-002", "OP01-001_p2",
                  "OP01-002_r1")]
        r = self.run_op(self.op19_http(heads=heads),
                        now="2027-02-28T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        self.assertIn("retry_due", [t["type"] for t in r["triggers"]])
        self.assertEqual((r["images_filled"], r["pending_summary"]["total"]),
                         (5, 0))

    def test_image_name_mismatch_is_pending_not_adopted(self):
        page = self.op19_page().replace('alt="ナミ"', 'alt="別カード"')
        heads = [response_image(x) for x in
                 ("OP19-001", "OP19-001_p1", "OP19-002", "OP01-001_p2",
                  "OP01-002_r1")]
        http = self.op19_http(heads=heads, page=page)
        r = self.run_op(http, now="2027-02-20T12:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        singles = {e["id"]: e
                   for e in self.load("onepiece-master.json")["singles"]}
        self.assertIsNone(singles["op19-002"]["image"])
        self.assertNotIn(("HEAD", response_image("OP19-002")), http.calls)
        pending = self.load("onepiece-new-set-state.json")["pending"]
        self.assertEqual(pending["image:OP19:op19-002:image"]["reason"],
                         "image_identity_unverified")

    def test_st37_st38_measured_shape_dry_run_and_price_queries(self):
        # ライブ実測（2026-12-17）: 各17行・接尾辞なし・画像17/17・
        # L1/SR2/C14・LEADER1/CHARACTER13/EVENT3・発売2026-12-19。
        # フィクスチャ名は実測で判明した行以外は合成名で、実名を主張しない。
        specs = {
            "ST37": ("スタートデッキ 砂漠の王女と海賊たち【ST-37】",
                     "550037", {7, 13},
                     {1: "モンキー・Ｄ・ルフィ", 7: "モンキー・Ｄ・ルフィ",
                      13: "ネフェルタリ・ビビ＆カルー",
                      17: "おれはお前を越えていく!!!!"}),
            "ST38": ("スタートデッキ バロックワークス【ST-38】",
                     "550038", {3, 8},
                     {1: "Mr.0(クロコダイル)", 3: "ミス・オールサンデー",
                      8: "Mr.0(クロコダイル)",
                      17: "勝負ありだ 直 毒が体をめぐる"}),
        }
        pages = {I.PRODUCTS_URL: products_html(
                     [(specs["ST38"][0], "2026.12.19", "1,430", "550038"),
                      (specs["ST37"][0], "2026.12.19", "1,430", "550037"),
                      OP01_PRODUCT]),
                 I.CARDLIST_URL: index_html(
                     [(v[1], v[0]) for v in specs.values()])}
        heads = []
        for code, (name, sid, srs, known) in specs.items():
            rows = []
            for n in range(1, 18):
                rid = f"{code}-{n:03d}"
                rows.append(row_html(
                    rid, rid, known.get(n, f"フィクスチャ{rid}"),
                    "L" if n == 1 else "SR" if n in srs else "C", name,
                    "LEADER" if n == 1 else
                    "EVENT" if n >= 15 else "CHARACTER", query="261124"))
                heads.append(response_image(rid, "261124"))
            pages[I.CARDLIST_URL + "?series=" + sid] = "".join(rows)
        before = {p.name: p.read_bytes()
                  for p in (self.root / "data").iterdir()}
        http = MockHttp(pages, heads=heads)
        r = self.run_op(http, now="2026-12-17T10:00:00+09:00", dry_run=True)
        self.assertEqual(r["status"], "ok", r)
        self.assertEqual(sorted(r["new_sets"]), ["ST37", "ST38"])
        details = r["planned_changes"]["new_singles"]
        self.assertEqual(len(details), 34)
        self.assertEqual({x["variant"] for x in details}, {"standard"})
        self.assertEqual(sum(x["reprint"] for x in details), 0)
        self.assertFalse(any(x["existing_id_collision"] for x in details))
        self.assertEqual(len({x["id"] for x in details}), 34)
        self.assertEqual((r["images_filled"], r["pending_summary"]["total"]),
                         (34, 0))
        self.assertEqual(sorted(x["count"] for x in r["source_results"]
                                if x["source"] == "official_cardlist"
                                and x["status"] == "ok"), [17, 17])
        self.assertFalse(any("limitless" in u for _, u in http.calls))
        self.assertEqual(before, {p.name: p.read_bytes()
                                  for p in (self.root / "data").iterdir()},
                         "dry_run書き込みなし")
        # 一時ディレクトリ内だけ反映し、sets入りで価格対象化される契約を確認
        r = self.run_op(MockHttp(pages, heads=heads),
                        now="2026-12-17T10:00:00+09:00")
        self.assertEqual(r["status"], "ok", r)
        master = self.load("onepiece-master.json")
        self.assertTrue({"ST37", "ST38"} <= set(F.build_queries(master)))
        st = [e for e in master["singles"] if e["printing"] in specs]
        self.assertEqual(len(st), 34)
        self.assertTrue(all(e["image"].endswith("?261124") for e in st))
        prices, _ = F.match([{"name": "モンキー・Ｄ・ルフィ",
                              "seriesCode": "ST37",
                              "modelNumber": "ST37-001",
                              "highestPriceYen": 100,
                              "comparisonKey": "x",
                              "gameKey": "one_piece_card_game"}], master)
        self.assertEqual(list(prices), ["st37-001"])

    def test_price_queries_and_page_limit_is_partial(self):
        queries = F.build_queries({"sets": [{"id": x} for x in
                                            ("st37", "st38", "peb01")]})
        self.assertTrue({"ST37", "ST38", "PEB01"} <= set(queries))

        def api(q, offset):
            return {"hasMore": True, "items": [{
                "name": "モンキー・Ｄ・ルフィ", "seriesCode": "ST37",
                "modelNumber": "ST37-001", "highestPriceYen": 100,
                "comparisonKey": f"{q}-{offset}",
                "gameKey": "one_piece_card_game"}]}

        with mock.patch.object(F, "api_get", api), \
                mock.patch.object(F, "MAX_PAGES", 2), \
                mock.patch.object(F.time, "sleep", lambda *_: None):
            _, failed = F.collect(["ST37"], F.time.monotonic() + 60)
        self.assertEqual(failed, ["ST37 (page limit, hasMore)"])
        # 部分取得では updated_at を進めない（main契約）
        self.master["sets"].append({"id": "st37"})
        self.master["singles"].append(single(
            "st37-001", "モンキー・Ｄ・ルフィ", "ST37", "ST37-001", "L",
            "standard", "ST37"))
        self.save()
        prices_path = self.root / "data/onepiece-prices.json"
        prices_path.write_text(json.dumps(
            {"updated_at": "2026-12-01", "items": {}}), encoding="utf-8")
        with mock.patch.multiple(
                F, MASTER_PATH=self.root / "data/onepiece-master.json",
                PRICES_PATH=prices_path,
                REPORT_PATH=self.root / "data/report.json",
                MAX_PAGES=1, api_get=api,
                build_queries=lambda master: ["ST37"]), \
                mock.patch.object(F.time, "sleep", lambda *_: None):
            self.assertEqual(F.main([]), 0)
        out = json.loads(prices_path.read_text(encoding="utf-8"))
        self.assertEqual(out["updated_at"], "2026-12-01")
        self.assertIn("st37-001", out["items"])
        report = json.loads((self.root / "data/report.json")
                            .read_text(encoding="utf-8"))
        self.assertEqual(report["run"]["mode"], "partial")

    def test_real_state_and_master_validate(self):
        pkg = Path(__file__).resolve().parent.parent
        master = json.loads((pkg / "data/onepiece-master.json")
                            .read_text(encoding="utf-8"))
        state = json.loads((pkg / "data/onepiece-new-set-state.json")
                           .read_text(encoding="utf-8"))
        I._validate(master, state)      # 例外が出なければ整合
        self.assertEqual(len(state["rows"]), len(master["singles"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
