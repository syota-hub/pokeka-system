#!/usr/bin/env python3
"""Fetch PSA10 buyback prices from 買取ホムラ (kaitori-homura.com) and match
them to the Pokémon card master.

Source structure (investigated 2026-11-27):
  - The PSA10 buyback table is a single "hub" article page, updated daily
    in place: /column/2026/10/27/pokemon-psa10-buyback-price-list/
    (~120 high-value cards, sorted by price desc, static HTML tables).
  - Each row (<tr class="hmr-hublist__r1">) carries:
      hmr-hublist__ttl   card display name (may include rarity suffix)
      hmr-hublist__sub   "<CODE> <NNN/TTT>・<set type>「<set name>」" for
                         regular cards; promos appear as "<CODE> <NNN>" or
                         "<NNN> <CODE>" (master promo numbers are "NNN/CODE")
      hmr-hublist__price the PSA10 buyback price in yen
  - The bare domain occasionally fails to connect from some networks;
    the www host serves identical content, so both are tried.

Matching (keys are the master's "<set name>|<number>", as in prices-singles):
  1. Primary (high confidence): set code + number. The master card id
     prefix (TCGdex code, e.g. "sv7a") uppercased equals the table's code.
     Homura writes plus-sets with "+" (SM3+) where the master uses "P"
     (sm3p), so a trailing "+" is normalised to "P". Numbers are compared
     as (int numerator, uppercased denominator) so zero-padding and promo
     denominators ("290/SM-P") line up.
  2. Fallback (medium confidence): number + name. Used only when the row
     has no usable code; the Homura display name is stripped of rarity
     tokens (SR/SAR/HR/UR/MUR/SA/H/P/プロモ …) and parentheticals, and the
     match is accepted only when exactly one master card has that number
     and normalised name.
  Rows that match nothing are NOT priced (never invented); they are listed
  in data/psa10-match-report.json with the reason (promo set not in master,
  set not yet ingested, ambiguous, ...).

Master source resolution (for GitHub Actions portability):
  --master-dir DIR | $POKEKA_MASTER_DIR | package/data/master.json when it
  contains singles | ../master-build/cards-*.json (local build tree).

Output: data/psa10-prices.json
  { "<set name>|<number>": {"price": int, "source": "買取ホムラPSA10",
                            "as_of": "YYYY-MM-DD"} }
  plus data/psa10-match-report.json (audit detail).

Usage: python3 fetch_psa10.py [--url URL] [--master-dir DIR]
Python stdlib only.
"""

import argparse
import glob
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

PKG = Path(__file__).resolve().parent.parent
DATA_DIR = PKG / "data"
DEFAULT_URL = ("https://kaitori-homura.com/column/2026/10/27/"
               "pokemon-psa10-buyback-price-list/")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
JST = timezone(timedelta(hours=9))

RARITY_TOKENS = {
    "SR", "SAR", "HR", "UR", "MUR", "AR", "RR", "R", "U", "C", "H", "P",
    "SA", "CSR", "CHR", "A", "K", "PR", "ex", "GX", "V", "VMAX", "VSTAR",
}


def fetch(url: str) -> str:
    variants = [url]
    if "://www." in url:
        variants.append(url.replace("://www.", "://", 1))
    elif "://" in url:
        variants.append(url.replace("://", "://www.", 1))
    last = None
    for u in variants:
        try:
            req = urllib.request.Request(u, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, OSError) as e:  # try the other host
            last = e
    raise SystemExit(f"fetch failed for {url}: {last}")


def load_master(master_dir: str | None) -> list[dict]:
    """Return master single cards from an explicit dir, the package
    master.json, or the local master-build tree (in that order)."""
    candidates: list[Path] = []
    if master_dir:
        candidates.append(Path(master_dir))
    elif os.environ.get("POKEKA_MASTER_DIR"):
        candidates.append(Path(os.environ["POKEKA_MASTER_DIR"]))
    candidates.append(DATA_DIR)                       # package/data/master.json
    candidates.append(PKG.parent / "master-build")
    for d in candidates:
        if not d.exists():
            continue
        mj = d / "master.json"
        if mj.exists():
            data = json.loads(mj.read_text(encoding="utf-8"))
            singles = data.get("singles") or []
            if singles:
                return singles
        files = sorted(glob.glob(str(d / "cards-*.json")))
        if files:
            cards: list[dict] = []
            for f in files:
                data = json.loads(Path(f).read_text(encoding="utf-8"))
                cards.extend(data.get("singles") or [])
            if cards:
                return cards
    raise SystemExit("no master card data found (tried --master-dir, "
                     "$POKEKA_MASTER_DIR, package/data/master.json, "
                     "../master-build/cards-*.json)")


def num_key(number: str):
    """'057/072' -> (57, '072'); '290/SM-P' -> (290, 'SM-P'); else None."""
    m = re.match(r"^\s*(\d+)\s*/\s*(.+?)\s*$", number or "")
    if not m:
        return None
    return (int(m.group(1)), m.group(2).upper())


def norm_code(code: str) -> str:
    code = code.strip().upper()
    if code.endswith("+"):
        code = code[:-1] + "P"          # SM3+ (Homura) == sm3p (master)
    return code


def norm_name(name: str) -> str:
    """Strip rarity/variant decorations for the fallback name match."""
    s = re.sub(r"[（(][^）)]*[）)]", "", name or "")
    s = s.replace(":", " ").replace("：", " ")
    toks = [t for t in re.split(r"[\s　]+", s) if t and t not in RARITY_TOKENS]
    return "".join(toks).strip()


def parse_rows(html: str) -> list[dict]:
    rows = []
    for block in re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.S):
        if "hmr-hublist__price" not in block:
            continue
        ttl = re.search(r'hmr-hublist__ttl">(.*?)</a>', block, re.S)
        sub = re.search(r'hmr-hublist__sub">(.*?)</td>', block, re.S)
        price = re.search(r'hmr-hublist__price"[^>]*>([\d,]+)円', block)
        href = re.search(r'href="(https://kaitori-homura\.com/products/\d+)"',
                         block)
        if not (ttl and sub and price):
            continue
        clean = lambda x: re.sub(r"\s+", " ",
                                 re.sub(r"<[^>]+>", "", x)).strip()
        rows.append({
            "name": clean(ttl.group(1)),
            "sub": clean(sub.group(1)),
            "price": int(price.group(1).replace(",", "")),
            "product_url": href.group(1) if href else None,
        })
    return rows


def parse_sub(sub: str):
    """Return (code, num_key) from the sub line's head, or (None, None)."""
    head = sub.split("・")[0].strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9\-\+]*)\s+(\d{1,3})/(\d{1,3})$", head)
    if m:  # CODE NNN/TTT
        return norm_code(m.group(1)), (int(m.group(2)), m.group(3).upper())
    m = re.match(r"^([A-Za-z][A-Za-z0-9\-]*)\s+(\d{1,3})$", head)
    if m:  # CODE NNN  (promo: master number is NNN/CODE)
        code = norm_code(m.group(1))
        return code, (int(m.group(2)), code)
    m = re.match(r"^(\d{1,3})\s+([A-Za-z][A-Za-z0-9\-]*)$", head)
    if m:  # NNN CODE  (promo, reversed)
        code = norm_code(m.group(2))
        return code, (int(m.group(1)), code)
    m = re.match(r"^(\d{1,3})/(\d{1,3})$", head)
    if m:  # bare NNN/TTT, no code -> fallback matching only
        return None, (int(m.group(1)), m.group(2).upper())
    return None, None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--master-dir", default=None)
    args = ap.parse_args()

    as_of = datetime.now(JST).strftime("%Y-%m-%d")
    cards = load_master(args.master_dir)
    by_code_num: dict = {}
    by_num_name: dict = {}
    for c in cards:
        code = c["id"].rsplit("-", 1)[0].upper() if "-" in c.get("id", "") \
            else ""
        nk = num_key(c.get("number", ""))
        if nk:
            by_code_num.setdefault((code, nk), []).append(c)
            by_num_name.setdefault((nk, norm_name(c["name"])), []).append(c)

    rows = parse_rows(fetch(args.url))
    out: dict = {}
    report = {"as_of": as_of, "source_url": args.url, "rows": len(rows),
              "matched": [], "unmatched": []}
    for row in rows:
        code, nk = parse_sub(row["sub"])
        hit, how = None, None
        if code and nk:
            got = by_code_num.get((code, nk), [])
            if len(got) == 1:
                hit, how = got[0], "code+number"
        if hit is None and nk:
            got = by_num_name.get((nk, norm_name(row["name"])), [])
            if len(got) == 1:
                hit, how = got[0], "number+name (fallback)"
        if hit is None:
            reason = ("no code/number parsed" if nk is None else
                      "not in master (set/promo not ingested yet)")
            report["unmatched"].append({**row, "reason": reason})
            continue
        key = f"{hit['set']}|{hit['number']}"
        prev = out.get(key)
        if prev and prev["price"] != row["price"]:
            report["unmatched"].append(
                {**row, "reason": f"conflicting duplicate for {key}"})
            continue
        out[key] = {"price": row["price"], "source": "買取ホムラPSA10",
                    "as_of": as_of}
        report["matched"].append({"key": key, "price": row["price"],
                                  "via": how, "homura_name": row["name"]})

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "psa10-prices.json").write_text(
        json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8")
    (DATA_DIR / "psa10-match-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"master cards: {len(cards)}")
    print(f"homura PSA10 rows: {len(rows)}")
    print(f"matched: {len(out)} (report: data/psa10-match-report.json)")
    print(f"unmatched rows: {len(report['unmatched'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
