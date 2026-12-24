#!/usr/bin/env python3
"""Claude監査必須修正: 状態/異常検知/未武装/暫定ID保全のテスト。"""
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import fetch_announcements as fa  # noqa: E402
import ingest_status as st  # noqa: E402
import new_set_ingestion as nsi  # noqa: E402
import onepiece_new_set_ingestion as op  # noqa: E402


def result(status, at, **kw):
    return {"status": status, "at": at, **kw}


class StatusTest(unittest.TestCase):
    def test_milestone_skips_and_seven_days_raise_alert(self):
        s = st.default_status()
        st.record_result(s, "pokemon", result(
            "skipped_safety", "2027-01-01T09:00:00+09:00",
            errors=["bad"], pending_milestones=[{"code": "m8", "kind": "release"}]),
            armed=True)
        self.assertFalse(s["titles"]["pokemon"]["alert_needed"])
        st.record_result(s, "pokemon", result(
            "skipped_safety", "2027-01-04T09:00:00+09:00",
            errors=["bad"], pending_milestones=[
                {"code": "m8", "kind": "release"},
                {"code": "m8", "kind": "release_plus_3d"}]), armed=True)
        self.assertTrue(s["titles"]["pokemon"]["alert_needed"])
        self.assertIn("milestone_skips_consecutive_2_or_more",
                      s["titles"]["pokemon"]["alert_reasons"])

        s = st.default_status()
        st.record_result(s, "onepiece", result(
            "aborted", "2027-01-01T09:00:00+09:00", error="bad"), armed=True)
        st.record_result(s, "onepiece", result(
            "aborted", "2027-01-08T09:00:00+09:00", error="bad"), armed=True)
        self.assertIn("skip_continuing_7_days_or_more",
                      s["titles"]["onepiece"]["alert_reasons"])
        st.record_result(s, "onepiece", result(
            "ok", "2027-01-08T10:00:00+09:00", official_product_count=20),
            armed=True)
        self.assertFalse(s["titles"]["onepiece"]["alert_needed"])
        self.assertEqual(s["titles"]["onepiece"]["skip"]["consecutive_count"], 0)

    def test_count_baseline_not_lowered_and_logs_capped(self):
        s = st.default_status()
        st.record_result(s, "pokemon", result(
            "no_change", "2027-01-01T09:00:00+09:00",
            official_product_count=20), armed=True)
        for i in range(80):
            st.record_result(s, "pokemon", result(
                "skipped_safety", f"2027-01-01T{10 + i % 10:02d}:00:00+09:00",
                errors=["drop"], official_product_count=2), armed=True)
        self.assertEqual(s["titles"]["pokemon"]["official_product_count"], 20)
        self.assertEqual(len(s["titles"]["pokemon"]["recent_runs"]), st.RECENT_RUNS_KEEP)

    def test_last_updated_only_on_real_data_change(self):
        # アプリの「更新した日付と時間」は実データが変わった回だけ進む。
        s = st.default_status()
        st.record_result(s, "pokemon", result(
            "observed_no_change", "2027-01-01T09:00:00+09:00"), armed=True)
        st.record_result(s, "onepiece", result(
            "ok", "2027-01-01T09:00:00+09:00",
            new_sets=[], new_singles=0, images_filled=0), armed=True)
        st.record_result(s, "pokemon", result(
            "dry_run", "2027-01-01T10:00:00+09:00",
            added=["m8-001"]), armed=False)
        self.assertIsNone(s["titles"]["pokemon"]["last_updated_at"])
        self.assertIsNone(s["titles"]["onepiece"]["last_updated_at"])
        st.record_result(s, "pokemon", result(
            "updated", "2027-01-02T10:13:00+09:00",
            added=["m8-001"]), armed=True)
        st.record_result(s, "onepiece", result(
            "ok", "2027-01-02T11:00:00+09:00",
            new_sets=["ST-37"], new_singles=10), armed=True)
        self.assertEqual(s["titles"]["pokemon"]["last_updated_at"],
                         "2027-01-02T10:13:00+09:00")
        self.assertEqual(s["titles"]["onepiece"]["last_updated_at"],
                         "2027-01-02T11:00:00+09:00")
        # 後日の変更なし観測で更新日時を進めない
        st.record_result(s, "pokemon", result(
            "no_change", "2027-01-03T09:00:00+09:00"), armed=True)
        self.assertEqual(s["titles"]["pokemon"]["last_updated_at"],
                         "2027-01-02T10:13:00+09:00")
        self.assertEqual(s["titles"]["pokemon"]["last_observed_at"],
                         "2027-01-03T09:00:00+09:00")
        st.mark_data_updated(s, "pokemon", "2027-01-04T09:30:00+09:00")
        self.assertEqual(s["titles"]["pokemon"]["last_updated_at"],
                         "2027-01-04T09:30:00+09:00")

    def test_daily_heartbeat_and_no_routine_churn(self):
        s = st.default_status()
        self.assertTrue(st.mark_checked_daily(s, "2027-01-01T09:00:00+09:00"))
        self.assertFalse(st.mark_checked_daily(s, "2027-01-01T23:40:00+09:00"))
        self.assertEqual(s["last_checked_at"], "2027-01-01T09:00:00+09:00")
        self.assertTrue(st.mark_checked_daily(s, "2027-01-02T00:20:00+09:00"))
        before = st.default_status(); before["last_checked_at"] = s["last_checked_at"]
        after = __import__("copy").deepcopy(before)
        st.record_result(after, "pokemon", result("no_change", "2027-01-02T09:20:00+09:00"), armed=True)
        self.assertFalse(st.status_write_needed(before, after, False))
        self.assertTrue(st.status_write_needed(before, after, True))

    def test_unlicensed_fuji_image_never_refills(self):
        card={"number":"079/078","name":"マダツボミ","rarity":"AR","image":"https://www.fujicardshop.com/x-079.jpg"}
        accepted,_=nsi.consensus_cards([source("fuji","unofficial",card),source("cardstop","unofficial",{**card,"image":None})])
        self.assertIsNone(accepted["079/078"]["image"])

    def test_product_count_anomalies(self):
        self.assertTrue(nsi.product_count_anomaly(0, None))
        self.assertTrue(nsi.product_count_anomaly(5, 20))
        self.assertIsNone(nsi.product_count_anomaly(19, 20))
        self.assertTrue(op.product_count_anomaly(0, None))
        self.assertTrue(op.product_count_anomaly(5, 20))

    def test_pokemon_count_drop_is_skip_not_no_change(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            (root / "data/master.json").write_text(json.dumps(
                {"singles": [], "boxes": [], "packs": [], "sets": []}))
            class Http:
                def get_text(self, url):
                    if url == nsi.OFFICIAL_INDEX_URL:
                        return ('<a href="/rules/regulation/mega.html">'
                                '「ポケモンカードゲーム MEGA」 シリーズ</a>')
                    return '<a href="/ex/m8/">拡張パック「テスト」</a>'
            out = nsi.run_pokemon(root=root, http=Http(), dry_run=True,
                                  known_product_count=20)
            self.assertEqual(out["status"], "skipped_safety")
            self.assertEqual(out["official_product_count"], 1)
            self.assertIn("dropped 20 -> 1", out["errors"][0])
            self.assertTrue(out["degraded"])

    def test_degraded_real_change_updates_time_but_not_official_baseline(self):
        s = st.default_status()
        st.record_result(s, "pokemon", result(
            "no_change", "2027-01-01T09:00:00+09:00",
            official_product_count=10), armed=True)
        st.record_result(s, "pokemon", result(
            "skipped_safety", "2027-01-02T10:00:00+09:00",
            official_product_count=0, degraded=True, data_changed=True,
            filled=["m7-079:image"], errors=["official 0"]), armed=True)
        title = s["titles"]["pokemon"]
        self.assertEqual(title["last_updated_at"], "2027-01-02T10:00:00+09:00")
        self.assertEqual(title["official_product_count"], 10)
        self.assertEqual(title["last_observed_product_count"], 0)
        self.assertEqual(title["skip"]["consecutive_count"], 1)
        self.assertTrue(title["recent_runs"][-1]["degraded"])

    def test_unarmed_is_dry_run_and_not_repeated_heavily(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data").mkdir()
            calls = []
            def fake(title):
                def run(root=None, now=None, **kw):
                    calls.append((title, kw))
                    return {"title": title, "status": "dry_run",
                            "at": "2027-01-01T09:00:00+09:00",
                            "official_product_count": 10,
                            "planned_changes": {"applied": False}}
                return run
            with mock.patch.object(fa, "run_pokemon", fake("pokemon")), \
                    mock.patch.object(fa, "run_onepiece", fake("onepiece")), \
                    mock.patch("builtins.print"):
                self.assertEqual(fa.main(root=root, now="2027-01-01T09:00:00+09:00"), 0)
                self.assertEqual(fa.main(root=root, now="2027-01-01T09:20:00+09:00"), 0)
            self.assertEqual(len(calls), 2, "未武装の重いドライランは24時間に1回")
            self.assertTrue(all(kw["dry_run"] for _, kw in calls))
            status = json.loads((root / "data/ingest-status.json").read_text())
            self.assertFalse(status["titles"]["pokemon"]["armed"])
            self.assertIsNotNone(status["titles"]["onepiece"]["last_dry_run"])
            self.assertFalse((root / "data/products.json").exists())


def master():
    return {"singles": [{"id": "m8-003", "image": None, "jan": None,
                         "name": "旧名", "number": "003/002", "rarity": "SR",
                         "set": "テスト"}],
            "boxes": [{"id": "m8-box", "name": "テスト"}],
            "packs": [{"id": "m8-box-pack", "name": "テスト"}], "sets": []}


def info():
    return {"code": "M8", "name": "テスト", "official_total": 2,
            "source_counts": {}, "product": {},
            "cards": {"m8-003": {"status": "provisional", "number": "003/002",
                                 "sources": ["cardstop", "fuji"]}}}


def source(name, kind, card):
    return {"source": name, "kind": kind, "cards": [card], "official_total": 2}


class ProvisionalTest(unittest.TestCase):
    def test_same_number_correction_keeps_id(self):
        plan = nsi.plan_ingestion(master(), None, info(), [source(
            "tcgdex", "structured",
            {"number": "003/002", "name": "正式名", "rarity": "SAR", "image": None})])
        row = plan["master"]["singles"][0]
        self.assertEqual((row["id"], row["name"], row["rarity"]),
                         ("m8-003", "正式名", "SAR"))
        self.assertEqual(len(plan["corrections"]), 2)

    def test_number_mismatch_keeps_ledger_id_and_alerts(self):
        plan = nsi.plan_ingestion(master(), None, info(), [source(
            "tcgdex", "structured",
            {"number": "004/002", "name": "旧名", "rarity": "SR", "image": None})])
        rows = {x["id"]: x for x in plan["master"]["singles"]}
        ledger_master_id = "m8-003"
        self.assertIn(ledger_master_id, rows, "既存台帳のmasterIdが宙に浮かない")
        self.assertTrue(rows["m8-003"]["provisional_old"])
        self.assertEqual(rows["m8-003"]["proposed_new_id"], "m8-004")
        self.assertTrue(rows["m8-004"]["provisional_number_mismatch"])
        self.assertEqual(plan["card_state"]["m8-004"]["status"],
                         "alert_number_mismatch")
        self.assertEqual(plan["id_mappings"][0]["old_id"], "m8-003")
        self.assertEqual(plan["alerts"][0]["type"],
                         "provisional_number_mismatch")

    def test_same_leak_family_is_not_two_sources(self):
        card = {"number": "003/002", "name": "旧名", "rarity": "SR", "image": None}
        accepted, rejected = nsi.consensus_cards([
            source("fuji", "unofficial", card),
            source("serebii", "unofficial", dict(card))])
        self.assertEqual(accepted, {})
        self.assertEqual(rejected[0]["reason"], "no_two_source_consensus")


if __name__ == "__main__":
    unittest.main()
