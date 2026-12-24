#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""fetch_prices の soubapro 照合テスト（ネットワーク不使用）。

item 形は 2026-12-17 の api.soubapro.com 実応答で確認したもの:
M7 行はトップレベル seriesCode/modelNumber、cardMaster:null で、
素の名前と "メガルカリオZex (MUR) {114/078} [M7/ハドウシーカー] [MEGA]"
形の両方があった。q=M7 には SM7 等も混ざる。
"""
import datetime as dt
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fetch_prices as fp  # noqa: E402
import new_set_ingestion as nsi  # noqa: E402
import price_parser_regression_dryrun as regression  # noqa: E402


def master():
    rows = {"m7-095": "メガキラフロルex", "m7-114": "メガルカリオZex",
            "sm7-114": "メガルカリオZex", "m8-001": "テストモン"}
    return {mid: {"name": name, "series": fp.series_of(mid),
                  "num": int(mid.rsplit("-", 1)[1]), "rarity": ""}
            for mid, name in rows.items()}


def resolve(item, series="M7"):
    m = master()
    return fp.resolve_item(fp.parse_soubapro_item(item), series,
                           fp.build_index(m), m,
                           {x["series"] for x in m.values()})


class TopLevelKeyTest(unittest.TestCase):
    def test_cardmaster_null_plain_name(self):
        mid, tier, why = resolve({
            "name": "メガキラフロルex", "highestPriceYen": 100,
            "seriesCode": "M7", "modelNumber": "095/078", "cardMaster": None})
        self.assertEqual((mid, tier, why), ("m7-095", fp.TIER_TOP, "ok"))

    def test_cardmaster_null_tagged_name_mur_is_rarity(self):
        mid, tier, why = resolve({
            "name": "メガルカリオZex (MUR) {114/078} [M7/ハドウシーカー] [MEGA]",
            "highestPriceYen": 34000, "seriesCode": "M7",
            "modelNumber": "114/078", "cardMaster": None})
        self.assertEqual((mid, tier, why), ("m7-114", fp.TIER_TOP, "ok"))

    def test_sm7_never_lands_in_m7(self):
        mid, _, why = resolve({
            "name": "メガルカリオZex", "highestPriceYen": 500,
            "seriesCode": "SM7", "modelNumber": "114/078", "cardMaster": None})
        self.assertEqual((mid, why), (None, "other_series"))

    def test_name_check_and_variant_guard_still_apply(self):
        mid, _, why = resolve({
            "name": "べつのモン", "highestPriceYen": 100, "seriesCode": "M7",
            "modelNumber": "095/078", "cardMaster": None})
        self.assertEqual((mid, why), (None, "name_check_fail"))
        mid, _, why = resolve({  # バリアント修飾は通常版へ付けない
            "name": "メガキラフロルex (ミラー)", "highestPriceYen": 100,
            "seriesCode": "M7", "modelNumber": "095/078", "cardMaster": None})
        self.assertEqual((mid, why), (None, "name_check_fail"))

    def test_top_conflicting_cardmaster_is_dropped(self):
        mid, _, why = resolve({
            "name": "メガキラフロルex", "highestPriceYen": 100,
            "seriesCode": "M7", "modelNumber": "095/078",
            "cardMaster": {"seriesCode": "SM7", "modelNumber": "095/078"}})
        self.assertEqual((mid, why), (None, "key_conflict"))

    def test_existing_name_tag_path_unchanged(self):
        mid, tier, _ = resolve({
            "name": "テストモン C [テストシーカー] M8 001/002",
            "highestPriceYen": 50, "cardMaster": None}, series="M8")
        self.assertEqual((mid, tier), ("m8-001", fp.TIER_NAME))

    def test_one_yen_existing_price_rules(self):
        # 1円行は実在する。初回はAPI値のまま、前回1,000円以上からの
        # 10倍超の急変は未適用で前回保持（捏造扱いも美化もしない）。
        row = fp.parse_soubapro_item({
            "name": "メガキラフロルex", "highestPriceYen": 1,
            "seriesCode": "M7", "modelNumber": "095/078", "cardMaster": None})
        self.assertEqual(row["price"], 1)
        today = dt.date(2026, 12, 17)
        items, _ = fp.merge({}, {"m7-095": 1}, {}, {}, today)
        self.assertEqual(items["m7-095"]["buyback"], 1)
        items, st = fp.merge({"m7-095": {"buyback": 5000}},
                             {"m7-095": 1}, {}, {}, today)
        self.assertEqual(items["m7-095"]["buyback"], 5000)
        self.assertEqual(st["suspicious"], 1)

    def test_new_set_id_series_index_resolve_contract(self):
        # 新弾取り込みのIDが日次価格の series/index/resolve に自然に乗る。
        cid = nsi.card_id("M8", "003/002")
        self.assertEqual(cid, "m8-003")
        self.assertEqual(fp.series_of(cid), "M8")
        m = {cid: {"name": "テストモン", "series": fp.series_of(cid),
                   "num": fp.card_num("003/002"), "rarity": "AR"}}
        self.assertEqual(fp.build_index(m), {("M8", 3): [cid]})
        mid, tier, why = fp.resolve_item(fp.parse_soubapro_item({
            "name": "テストモン (AR) {003/002} [M8/テストシーカー] [MEGA]",
            "highestPriceYen": 300, "seriesCode": "M8",
            "modelNumber": "003/002", "cardMaster": None}),
            "M8", fp.build_index(m), m, {"M8"})
        self.assertEqual((mid, tier, why), (cid, fp.TIER_TOP, "ok"))


class SuspiciousGuardBoundaryTest(unittest.TestCase):
    def test_previous_under_1000_is_never_the_basis(self):
        # 1円等の仮置き・極低価格から本来価格へ戻る動きを止めない。
        for old, new in [(None, 34000), (0, 34000), (1, 34000), (1, 1),
                         (10, 50000), (999, 999999), (999, 1)]:
            with self.subTest(old=old, new=new):
                self.assertFalse(fp.is_suspicious(old, new))

    def test_previous_1000_or_more_boundaries(self):
        # 前回1,000円以上は通常価格。10倍超・1/10未満だけ止め、
        # ちょうど10倍・ちょうど1/10は従来どおり通す。
        for old, new, expected in [
                (1000, 1, True), (1000, 99, True), (1000, 100, False),
                (1000, 10000, False), (1000, 10001, True),
                (5000, 499, True), (5000, 500, False),
                (5000, 50000, False), (5000, 50001, True),
                (34000, 1, True)]:
            with self.subTest(old=old, new=new):
                self.assertIs(fp.is_suspicious(old, new), expected)

    def test_merge_applies_placeholder_recovery_and_keeps_normal_price(self):
        today = dt.date(2026, 12, 17)
        for old, new in [(1, 34000), (999, 50000), (1000, 100), (1000, 10000)]:
            with self.subTest(old=old, new=new, applied=True):
                items, st = fp.merge({"m7-114": {"buyback": old}},
                                     {"m7-114": new}, {}, {}, today)
                self.assertEqual(items["m7-114"]["buyback"], new)
                self.assertEqual(st["suspicious"], 0)
        for old, new in [(1000, 1), (1000, 99), (1000, 10001), (34000, 1)]:
            with self.subTest(old=old, new=new, applied=False):
                items, st = fp.merge({"m7-114": {"buyback": old}},
                                     {"m7-114": new}, {}, {}, today)
                self.assertEqual(items["m7-114"]["buyback"], old)
                self.assertEqual(st["suspicious"], 1)


class ParserRegressionCompareTest(unittest.TestCase):
    """同じ応答で旧（トップレベル無効）vs 新を比べる回帰ロジック自体の検証。"""

    def _master(self):
        rows = {"m7-001": "アルファ", "m7-002": "ベータ", "m7-003": "ガンマ",
                "m7-004": "デルタ", "m7-005": "イプシロン", "m7-006": "ゼータ",
                "sm7-001": "エスエム"}
        return {mid: {"name": name, "series": fp.series_of(mid),
                      "num": int(mid.rsplit("-", 1)[1]), "rarity": ""}
                for mid, name in rows.items()}

    def test_detects_new_changed_lost_and_conflicts_from_same_rows(self):
        def item(name, price, top=None, cm=None):
            doc = {"name": name, "highestPriceYen": price, "cardMaster": cm}
            if top:
                doc["seriesCode"], doc["modelNumber"] = top
            return fp.parse_soubapro_item(doc)

        rows = [
            # 既存の名前表記照合。トップレベル行が別価格でも信頼度が低く不変
            item("アルファ C [テスト] M7 001/078", 500),
            item("アルファ", 999, top=("M7", "001/078")),
            # cardMaster:null トップレベルによる新規照合
            item("ベータ", 34000, top=("M7", "002/078")),
            # CM のみ(旧) を TIER_TOP が上回る既存価格変化の検出
            item("ガンマ", 1000, cm={"seriesCode": "M7", "modelNumber": "003/078"}),
            item("ガンマ", 2000, top=("M7", "003/078")),
            # top/cm 矛盾で新だけ落ちる喪失の検出
            item("デルタ", 400, top=("SM7", "004/078"),
                 cm={"seriesCode": "M7", "modelNumber": "004/078"}),
            # トップレベル同士の価格食い違い = 新規 conflict
            item("イプシロン", 100, top=("M7", "005/078")),
            item("イプシロン", 200, top=("M7", "005/078")),
            # 旧新共通の conflict
            item("ゼータ", 100, cm={"seriesCode": "M7", "modelNumber": "006/078"}),
            item("ゼータ", 200, cm={"seriesCode": "M7", "modelNumber": "006/078"}),
        ]
        m = self._master()
        r = regression.compare_series(
            rows, "M7", fp.build_index(m), m,
            {x["series"] for x in m.values()}, prev_matched=20)
        self.assertEqual((r["old_matched"], r["new_matched"]), (3, 3))
        self.assertEqual(r["new_matches"]["ids"], ["m7-002"])
        self.assertEqual(r["new_matches"]["top_cardmaster_null_ids"], ["m7-002"])
        self.assertEqual(r["new_matches"]["examples"][0]["price_yen"], 34000)
        self.assertEqual(r["existing_price_changed"]["ids"], ["m7-003"])
        self.assertEqual(
            (r["existing_price_changed"]["examples"][0]["old_price_yen"],
             r["existing_price_changed"]["examples"][0]["new_price_yen"]),
            (1000, 2000))
        self.assertEqual(r["lost_matches"]["ids"], ["m7-004"])
        self.assertEqual(r["conflict"]["old_cards"], 1)
        self.assertEqual(r["conflict"]["new_cards"], 2)
        self.assertEqual(r["conflict"]["newly_conflicted_ids"], ["m7-005"])
        self.assertEqual(r["conflict"]["resolved_count"], 0)
        self.assertTrue(r["coverage_guard"]["new_would_drop"])

    def test_report_splits_m7_and_non_m7(self):
        m = self._master()
        known = {x["series"] for x in m.values()}
        results = [
            regression.compare_series([], "M7", fp.build_index(m), m, known),
            {"series": "SM7", "status": "failed_or_page_limit"},
        ]
        report = regression.build_report(
            selected=["M7", "SM7"], all_series=sorted(known), results=results,
            stop_reason=None, started_at="2026-12-17T00:00:00+09:00",
            elapsed_sec=1.0, http_stats={}, source="fixture", note=None)
        self.assertEqual(report["scope"]["fetch_success_series"], ["M7"])
        self.assertEqual(report["scope"]["failed_series"], ["SM7"])
        self.assertEqual(report["scope"]["unverified_master_series"], ["SM7"])
        self.assertEqual(report["totals"]["non_m7"]["existing_price_changed"], 0)
        self.assertFalse(report["definitions"]["saved_prices_compared"])

    def test_merge_prefers_success_over_failure(self):
        m = self._master()
        known = {x["series"] for x in m.values()}
        failed = regression.build_report(
            selected=["M7"], all_series=sorted(known),
            results=[{"series": "M7", "status": "failed_or_page_limit"}],
            stop_reason=None, started_at="2026-12-17T00:00:00+09:00",
            elapsed_sec=1.0, http_stats={}, source="fixture", note="first")
        ok = regression.build_report(
            selected=["M7"], all_series=sorted(known),
            results=[regression.compare_series(
                [], "M7", fp.build_index(m), m, known)],
            stop_reason=None, started_at="2026-12-17T01:00:00+09:00",
            elapsed_sec=2.0, http_stats={}, source="fixture", note="retry")
        merged = regression.merge_reports([failed, ok], sorted(known),
                                          labels=["a.json", "b.json"])
        self.assertEqual(merged["scope"]["fetch_success_series"], ["M7"])
        self.assertEqual(merged["scope"]["failed_series"], [])
        self.assertEqual([p["label"] for p in merged["provenance"]],
                         ["a.json", "b.json"])
        # 後の失敗で成功を上書きしない
        self.assertEqual(regression.merge_reports(
            [ok, failed], sorted(known))["scope"]["failed_series"], [])

    def test_429_and_403_stop_without_retry_path(self):
        http = regression.GuardedHttp(deadline=10 ** 12)
        for code in (429, 403):
            with self.subTest(code=code), mock.patch.object(
                    fp.Http, "_raw_get", return_value=(code, "", {})):
                with self.assertRaises(regression.RateLimitStop):
                    http._raw_get("https://api.soubapro.com/cards/search",
                                  "application/json")
        # Http.get の except Exception に捕まって再試行されない形であること
        self.assertTrue(issubclass(regression.RateLimitStop, BaseException))
        self.assertFalse(issubclass(regression.RateLimitStop, Exception))
        with mock.patch.object(fp.Http, "_raw_get", return_value=(200, "{}", {})):
            self.assertEqual(http._raw_get("https://api.soubapro.com/x",
                                           "application/json")[0], 200)


if __name__ == "__main__":
    unittest.main()
