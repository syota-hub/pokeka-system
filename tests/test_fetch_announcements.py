#!/usr/bin/env python3
"""fetch_announcements のタイトル分離と商品マージのテスト（ネットワーク不使用）。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import fetch_announcements as fa  # noqa: E402


class FetchAnnouncementsTest(unittest.TestCase):
    def test_title_failure_does_not_stop_other_title(self):
        with tempfile.TemporaryDirectory() as td:
            products = Path(td) / "products.json"
            products.write_text('{"items":[],"updated_at":null}', encoding="utf-8")
            with mock.patch.object(fa, "PRODUCTS_PATH", products), \
                    mock.patch.object(fa, "run_pokemon", side_effect=RuntimeError("boom")), \
                    mock.patch.object(fa, "run_onepiece", return_value={
                        "title": "onepiece", "status": "no_change"}) as op, \
                    mock.patch("builtins.print"):
                self.assertEqual(fa.main(root=Path(td)), 0)
            op.assert_called_once()

    def test_products_merge_is_idempotent_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "products.json"
            path.write_text(json.dumps({
                "updated_at": "2026-01-01",
                "items": [{"id": "m8", "code": "M8", "name": "手修正"}],
            }, ensure_ascii=False), encoding="utf-8")
            audit = {
                "status": "updated",
                "at": "2026-12-16T18:30:00+09:00",
                "products": [
                    {"id": "m8", "code": "M8", "kind": "拡張パック",
                     "name": "上書き禁止", "pack_list_price": 200},
                    {"id": "m9", "code": "M9", "kind": "拡張パック",
                     "name": "新弾", "pack_list_price": 200,
                     "cards_per_pack": 5, "release": "2027-01-01",
                     "series": "MEGA", "url": "https://example.invalid/m9/"},
                ],
            }
            self.assertEqual(fa.merge_pokemon_products(audit, path), 1)
            self.assertEqual(fa.merge_pokemon_products(audit, path), 0)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(data["items"][0]["name"], "手修正")
            self.assertEqual(data["items"][1]["name"], "拡張パック「新弾」")
            self.assertEqual(data["items"][1]["pack_list_price"], 200)

    def test_skipped_run_does_not_merge_products(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "products.json"
            original = '{"items":[],"updated_at":null}'
            path.write_text(original, encoding="utf-8")
            audit = {"status": "skipped_safety", "products": [
                {"id": "m9", "code": "M9", "name": "新弾"}]}
            self.assertEqual(fa.merge_pokemon_products(audit, path), 0)
            self.assertEqual(path.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
