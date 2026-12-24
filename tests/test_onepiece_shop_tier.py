#!/usr/bin/env python3
"""fetch_onepiece_prices.py 第2ティア（ショップ表記名パース層）のガードテスト。

実行: python3 package/tests/test_onepiece_shop_tier.py
全件 PASS で exit 0。特に「スーパー」「金」等の付く item が通常パラレルに
誤着地しないことを先に保証する（2026-12-10 OP parity 作業）。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fetch_onepiece_prices as F  # noqa: E402

MASTER = {"singles": [
    {"id": "op01-003", "name": "モンキー・D・ルフィ", "card_key": "OP01-003",
     "variant": "standard", "printing": "OP01", "rarity": "L"},
    {"id": "op01-003~op01~parallel~art-a", "name": "モンキー・D・ルフィ", "card_key": "OP01-003",
     "variant": "parallel", "printing": "OP01", "rarity": "L"},
    {"id": "op01-094", "name": "カイドウ", "card_key": "OP01-094",
     "variant": "standard", "printing": "OP01", "rarity": "SR"},
    {"id": "op01-016", "name": "ナミ", "card_key": "OP01-016",
     "variant": "standard", "printing": "OP01", "rarity": "R"},
    {"id": "op01-016~op05~sp~art-a", "name": "ナミ", "card_key": "OP01-016",
     "variant": "sp", "printing": "OP05", "rarity": "R"},
    {"id": "eb01-006", "name": "トニートニー・チョッパー", "card_key": "EB01-006",
     "variant": "standard", "printing": "EB01", "rarity": "SR"},
    {"id": "eb01-006~eb01~parallel~art-a", "name": "トニートニー・チョッパー", "card_key": "EB01-006",
     "variant": "parallel", "printing": "EB01", "rarity": "SR"},
    {"id": "peb01-001", "name": "モンキー・D・ルフィ", "card_key": "PEB01-001",
     "variant": "standard", "printing": "PEB01", "rarity": "SR"},
    {"id": "peb01-001~peb01~parallel~art-a", "name": "モンキー・D・ルフィ",
     "card_key": "PEB01-001", "variant": "parallel", "printing": "PEB01",
     "rarity": "SR"},
]}


def item(name, series, number, price):
    return {"name": name, "seriesCode": series, "modelNumber": number,
            "highestPriceYen": price, "comparisonKey": name + str(price),
            "gameKey": "one_piece_card_game"}


CASES = []


def case(label, items, expect_ids, forbid_ids=()):
    CASES.append((label, items, set(expect_ids), set(forbid_ids)))


# --- ガード：スーパー/金は通常パラレルに絶対に付けない ---
case("guard: 【スーパーパラレル】は通常パラレルに付けない",
     [item("【スーパーパラレル】EB01-006 トニートニー・チョッパー SR", "EB01", "EB01-006", 180000)],
     expect_ids=[], forbid_ids=["eb01-006~eb01~parallel~art-a", "eb01-006"])
case("guard: (パラレル)(スーパーパラレル) 刻印あり は付けない",
     [item("トニートニー・チョッパー(パラレル)(スーパーパラレル)(刻印あり)", "EB01", "EB01-006", 170000)],
     expect_ids=[], forbid_ids=["eb01-006~eb01~parallel~art-a", "eb01-006"])
case("guard: 【金パラレル】は付けない",
     [item("【金パラレル】EB01-006 トニートニー・チョッパー SR", "EB01", "EB01-006", 99999)],
     expect_ids=[], forbid_ids=["eb01-006~eb01~parallel~art-a", "eb01-006"])
case("guard: スーパーパラレル語が本文トークンにあっても付けない",
     [item("トニートニー・チョッパー スーパーパラレル {EB01-006}", "EB01", "EB01-006", 88888)],
     expect_ids=[], forbid_ids=["eb01-006~eb01~parallel~art-a", "eb01-006"])

# --- 正常系：ショップ表記から正しい版へ ---
case("shop: 【パラレル】型番 名前 レアリティ → パラレル",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 26000)],
     expect_ids=["op01-003~op01~parallel~art-a"])
case("shop: パラレル item は通常版に付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 26000)],
     expect_ids=["op01-003~op01~parallel~art-a"], forbid_ids=["op01-003"])
case("shop: 名前 (パラレル) [L] {型番} → パラレル",
     [item("モンキー・D・ルフィ (パラレル) [L] {OP01-003}", "OP01", "OP01-003", 3000)],
     expect_ids=["op01-003~op01~parallel~art-a"])
case("shop: SP パラレル {型番} [収録先] → SP（収録先は [] を優先）",
     [item("ナミ SP パラレル {OP01-016} [OP05]", "OP01", "OP01-016", 22000)],
     expect_ids=["op01-016~op05~sp~art-a"], forbid_ids=["op01-016"])
case("shop: 装飾なし 型番 名前 レアリティ → 通常版のみ",
     [item("OP01-094 カイドウ SR", "OP01", "OP01-094", 600)],
     expect_ids=["op01-094"])
case("shop: レアリティ不一致は付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ SR", "OP01", "OP01-003", 26000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a"])
case("shop: 未知の装飾（商品名ブラケット）は付けない",
     [item("OP01-003 モンキー・D・ルフィ L【スタンダードバトルパック2022 Vol.1】(NOT FOR SALE)",
           "OP01", "OP01-003", 50)],
     expect_ids=[], forbid_ids=["op01-003", "op01-003~op01~parallel~art-a"])
case("shop: 型番ヒントと modelNumber の不一致は付けない",
     [item("【パラレル】OP01-094 カイドウ SR", "OP01", "OP01-003", 500)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-094"])
case("shop: 同一バケットに価格の違う2件 → どちらも付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 26000),
      item("モンキー・D・ルフィ (パラレル) [L] {OP01-003}", "OP01", "OP01-003", 25000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a"])

# --- 完全一致ティアの回帰（従来動作の不変確認） ---
case("exact: クリーン形式の通常版は従来どおり",
     [item("カイドウ", "OP01", "OP01-094", 105000)],
     expect_ids=["op01-094"])
case("exact: クリーン形式のパラレルは従来どおり",
     [item("モンキー・D・ルフィ(パラレル)", "OP01", "OP01-003", 12000)],
     expect_ids=["op01-003~op01~parallel~art-a"])
case("tier off: shop_tier=False ではショップ表記は付かない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 26000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a"])

# --- 追加ケース（Claude 監査 2026-12-10 対応）: テスト本体の CASES へ後付け登録 ---
case("guard: PSA10 表記は付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L (PSA10)", "OP01", "OP01-003", 50000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-003"])
case("guard: 英語版表記は付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L【英語版】", "OP01", "OP01-003", 40000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-003"])
case("guard: 状態表記（傷あり）は付けない",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L (傷あり)", "OP01", "OP01-003", 3000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-003"])
case("guard: ダブルパラレルは通常パラレルに付けない",
     [item("【ダブルパラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 45000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-003"])
case("guard: トレジャーレア語は付けない",
     [item("モンキー・D・ルフィ トレジャーレア {OP01-003}", "OP01", "OP01-003", 60000)],
     expect_ids=[], forbid_ids=["op01-003~op01~parallel~art-a", "op01-003"])
case("priority: 完全一致がショップ表記より優先される（並び順に依らない）",
     [item("【パラレル】OP01-003 モンキー・D・ルフィ L", "OP01", "OP01-003", 26000),
      item("モンキー・D・ルフィ(パラレル)", "OP01", "OP01-003", 12000)],
     expect_ids=["op01-003~op01~parallel~art-a"])

# --- PEB（クエリだけでなくショップ表記ティアでも型番/収録先を認識） ---
case("shop: 【パラレル】PEB01-001 → PEBパラレル",
     [item("【パラレル】PEB01-001 モンキー・D・ルフィ SR", "PEB01", "PEB01-001", 26000)],
     expect_ids=["peb01-001~peb01~parallel~art-a"], forbid_ids=["peb01-001"])
case("shop: PEB {型番} [収録先] → 通常版",
     [item("モンキー・D・ルフィ [SR] {PEB01-001/PEB01}", "PEB01", "PEB01-001", 600)],
     expect_ids=["peb01-001"])
case("guard: PEBスーパーパラレルは付けない",
     [item("【スーパーパラレル】PEB01-001 モンキー・D・ルフィ SR", "PEB01", "PEB01-001", 99999)],
     expect_ids=[], forbid_ids=["peb01-001~peb01~parallel~art-a", "peb01-001"])


def main():
    fails = 0
    for label, items, expect, forbid in CASES:
        use_shop = not label.startswith("tier off")
        prices, report = F.match([dict(i) for i in items], MASTER, shop_tier=use_shop)
        got = set(prices)
        ok = expect <= got and not (forbid & got)
        if label.startswith("priority:"):
            tgt = "op01-003~op01~parallel~art-a"
            ok = ok and prices.get(tgt, {}).get("buyback") == 12000
        print(("PASS " if ok else "FAIL ") + label +
              ("" if ok else f"  got={sorted(got)} expect>={sorted(expect)} forbid={sorted(forbid)}"))
        if not ok:
            fails += 1
    print(f"\n{len(CASES) - fails}/{len(CASES)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
