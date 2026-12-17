#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ポケカ新弾のイベント駆動取り込み。

主方式は定期的な重い巡回ではない。既存 watch（抽選監視のため短間隔）から
呼ばれても、通常は公式商品一覧を1回だけ取得してリンク差分を見る。対象弾の
重い観測（TCGdex / カードリスト / 画像実在確認）は、次のときだけ起動する。

* 公式一覧に未知の拡張パックが現れた（発表イベント）
* 既知の未完了セットの公式リンク表示が変わった
* 発表時に登録した節目が来た（カードリスト公開見込み=発売7日前、発売日、
  発売+3日、+7日、+30日、+90日）
* 30日ごとの低頻度棚卸しで、未完了セットだけを再観測する

何もない期間は全件取得も対象弾取得も繰り返さない。変化なしの回は
状態ファイルも書かない（20分ごとの無意味な commit を作らない）。

安全弁:
* 単一の非公式ソースでは収録しない。公式／構造化ソース（TCGdex）、または
  名前・番号・レアリティが一致する非公式2ソース以上の合意だけを採用する。
  公式未掲載シークレットの2ソース合意は provisional として状態に残し、
  後日公式／構造化ソースと一致したら confirmed へ昇格する。
* 既存の非空フィールドは上書きしない。名前・番号・レアリティ・セットの
  矛盾、ID衝突、重複、スキーマ異常、ソース件数の急減は、その回の
  ポケカ変更を丸ごと見送る（master / images は書かない）。
* 取得失敗は既存保持。重い観測の失敗は retry_after を置き、短間隔で
  叩き直さない。書き込みは原子的（tmp + os.replace）。ユーザー通知なし。
* 画像は採用前に実在確認（HEAD、不可なら Range GET）を通ったものだけ。
  URL を推測生成しない（ソース応答に現れた URL のみ。TCGdex の
  ベースURL + /high.png は同 API の配信仕様）。
* robots.txt を守り、同一ホストへ最小間隔を置く。429 はその回を止める。

レイアウト両対応:
* data/images.json があれば remote split とみなし、画像はそちらへ入れ、
  変更レコードの master 側 image は null を維持する。
* なければ local canonical として master に埋め込む。

products.json はこのモジュールの所有外のため書かない。発表で得た商品
レコードは戻り値 ``products`` と状態ファイルに置くので、統合側
（fetch_announcements）が products.json へマージすること。

入口:
    run_pokemon(root=ROOT, now=None, http=None, dry_run=False) -> dict
例外は外へ投げず、監査 dict（status="error" 等）として返す。タイトル単位
（ポケカ／ワンピース）で分離して呼べる。
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import html as htmllib
import json
import os
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JST = dt.timezone(dt.timedelta(hours=9))

OFFICIAL_INDEX_URL = "https://www.pokemon-card.com/products/"
TCGDEX_BASE = "https://api.tcgdex.net/v2/ja"
# セットコードから一意に決まる公開カードリスト。URL が存在しない弾は
# 404 = 未掲載として扱い、推測で別ページを探し回らない。
CARDSTOP_URL = "https://price.cardstophk.com/en/cardlist/pokemon/{code}/"

USER_AGENT = "pokeka-system/1.0 (personal new-set watch; event-driven)"
MIN_INTERVAL_SEC = 1.0
TIMEOUT_SEC = 20
RETRY_AFTER_HOURS = 6
INVENTORY_DAYS = 30
TCGDEX_DETAIL_LIMIT = 140  # 1回の節目観測で詳細を取る上限（1弾分が上限）
AUDIT_KEEP = 50

# 2ソース合意は表示名ではなく独立系統で数える。Fuji のM7画像名は
# Serebii 由来を示すため、Serebii とFujiを別ソースとして二重に数えない。
# Cardstop は別小売リストだが上流は未確認であり、その旨も状態へ残す。
SOURCE_PROVENANCE = {
    "official": {"family": "pokemon-card-official",
                 "independence_group": "pokemon-card-official",
                 "origin": "official"},
    "tcgdex": {"family": "tcgdex", "independence_group": "tcgdex",
               "origin": "structured database"},
    "cardstop": {"family": "cardstop-hk", "independence_group": "cardstop-hk",
                 "origin": "retailer card list; upstream unverified"},
    "cardstophk": {"family": "cardstop-hk", "independence_group": "cardstop-hk",
                   "origin": "retailer card list; upstream unverified"},
    "fuji": {"family": "fuji-card-shop",
             "independence_group": "fuji-serebii-derived",
             "origin": "retailer card list; M7 image filenames indicate Serebii-derived images"},
    "fujicardshop": {"family": "fuji-card-shop",
                     "independence_group": "fuji-serebii-derived",
                     "origin": "retailer card list; M7 image filenames indicate Serebii-derived images"},
    "serebii": {"family": "serebii",
                "independence_group": "fuji-serebii-derived",
                "origin": "fan database"},
}


def source_provenance(source: str, supplied: dict | None = None) -> dict:
    base = SOURCE_PROVENANCE.get(str(source).lower(), {
        "family": str(source), "independence_group": str(source),
        "origin": "unverified"})
    return {**base, **(supplied or {})}


def product_count_anomaly(current: int, known) -> str | None:
    if current == 0:
        return "official product list parsed 0 products"
    if isinstance(known, int) and known >= 4 and current * 2 <= known:
        return f"official product count dropped {known} -> {current}"
    return None

# 発売日を基準にした節目。カードリスト公開・シークレット判明・画像や
# 価格（日次 fetch_prices が ID 接頭辞で拾う）が揃いやすい時点。
MILESTONES = (
    ("card_list_expected", -7),
    ("release", 0),
    ("release_plus_3d", 3),
    ("release_plus_7d", 7),
    ("release_plus_30d", 30),
    ("release_plus_90d", 90),
)

RARITY_TOKENS = (
    "ACE SPEC", "SAR", "MUR", "RRR", "CHR", "CSR", "AR", "SR", "RR",
    "UR", "HR", "PR", "C", "U", "R",
)
# TCGdex JA の英語ラベル -> 日本表記（master-build/card-ingestion-method.md
# の文書化済み対応表のみ。未知ラベルは変換せず None）。
TCGDEX_RARITY = {
    "common": "C",
    "uncommon": "U",
    "rare": "R",
    "double rare": "RR",
    "ultra rare": "SR",
    "illustration rare": "AR",
    "special illustration rare": "SAR",
    "ace spec rare": "ACE SPEC",
    "triple rare": "RRR",
    "character rare": "CHR",
    "character super rare": "CSR",
    "radiant rare": "K",
    "amazing rare": "A",
    # "mega hyper rare" は時代で MUR / UR が変わるため別処理。
}


class SourceUnavailable(Exception):
    """404 等、そのソースにまだ無い。失敗ではなく未掲載。"""


class SourceError(Exception):
    """取得失敗。その回は既存保持で見送る。"""


class SafetyError(Exception):
    """異常データ。その回のポケカ変更を丸ごと見送る。"""


# ---------------------------------------------------------------------------
# 小物
# ---------------------------------------------------------------------------

def _now(now) -> dt.datetime:
    if now is None:
        return dt.datetime.now(JST)
    if isinstance(now, str):
        now = dt.datetime.fromisoformat(now)
    if now.tzinfo is None:
        now = now.replace(tzinfo=JST)
    return now


def _iso(t: dt.datetime) -> str:
    return t.astimezone(JST).isoformat(timespec="seconds")


def _parse_iso(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=JST)


def norm_name(s) -> str:
    s = unicodedata.normalize("NFKC", str(s or ""))
    return re.sub(r"\s+", "", s).lower()


def load_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return copy.deepcopy(default)


def atomic_write_json(path: Path, obj, *, compact=True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        if compact:
            json.dump(obj, f, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, sort_keys=True, indent=1)
            f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def card_id(code: str, number: str) -> str:
    """既存日次価格が接頭辞で拾える ID。例: M7 + 079/078 -> m7-079。"""
    return f"{code.lower()}-{number.split('/')[0]}"


# ---------------------------------------------------------------------------
# HTTP（注入可能。テストは fake を渡す）
# ---------------------------------------------------------------------------

class PoliteHttp:
    """robots.txt 遵守・同一ホスト最小間隔・429 で停止する最小クライアント。"""

    def __init__(self, min_interval=MIN_INTERVAL_SEC):
        self.min_interval = min_interval
        self._last: dict[str, float] = {}
        self._robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def _throttle(self, host: str) -> None:
        wait = self.min_interval - (time.monotonic() - self._last.get(host, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[host] = time.monotonic()

    def _allowed(self, url: str) -> bool:
        p = urllib.parse.urlparse(url)
        host = p.netloc
        if host not in self._robots:
            rp = urllib.robotparser.RobotFileParser()
            robots_url = f"{p.scheme}://{host}/robots.txt"
            try:
                req = urllib.request.Request(
                    robots_url, headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as r:
                    rp.parse(r.read().decode("utf-8", "replace").splitlines())
                self._robots[host] = rp
            except urllib.error.HTTPError as e:
                # 404 = robots なし（許可）。それ以外は安全側に倒す。
                self._robots[host] = None if e.code == 404 else rp
                if e.code != 404:
                    rp.parse(["User-agent: *", "Disallow: /"])
            except Exception:
                rp.parse(["User-agent: *", "Disallow: /"])
                self._robots[host] = rp
        rp = self._robots[host]
        return True if rp is None else rp.can_fetch(USER_AGENT, url)

    def _request(self, url: str, method="GET", headers=None):
        if not self._allowed(url):
            raise SourceError(f"robots.txt disallows {url}")
        self._throttle(urllib.parse.urlparse(url).netloc)
        h = {"User-Agent": USER_AGENT}
        h.update(headers or {})
        req = urllib.request.Request(url, headers=h, method=method)
        try:
            return urllib.request.urlopen(req, timeout=TIMEOUT_SEC)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise SourceUnavailable(f"404 {url}") from e
            raise SourceError(f"HTTP {e.code} {url}") from e
        except Exception as e:  # URLError / timeout 等
            raise SourceError(f"{type(e).__name__} {url}: {e}") from e

    def get_text(self, url: str) -> str:
        with self._request(url) as r:
            raw = r.read()
            charset = r.headers.get_content_charset() or "utf-8"
        return raw.decode(charset, errors="replace")

    def get_json(self, url: str):
        text = self.get_text(url)
        try:
            return json.loads(text)
        except json.JSONDecodeError as e:
            raise SourceError(f"invalid JSON {url}") from e

    def verify_image(self, url: str) -> bool:
        """実在確認。HEAD、弾かれたら Range GET。画像でない応答は不可。"""
        for method, headers in (("HEAD", None),
                                ("GET", {"Range": "bytes=0-0"})):
            try:
                with self._request(url, method=method, headers=headers) as r:
                    ctype = (r.headers.get_content_type() or "")
                    if r.status in (200, 206) and (
                            ctype.startswith("image/") or not ctype):
                        return True
                    return False
            except SourceUnavailable:
                return False
            except SourceError:
                continue
        return False


# ---------------------------------------------------------------------------
# 公式（一次検知）
# ---------------------------------------------------------------------------

class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.anchors: list[dict] = []
        self._cur = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._cur = {"href": a["href"], "text": ""}
        elif tag == "img" and self._cur is not None and a.get("alt"):
            self._cur["text"] += " " + a["alt"]

    def handle_data(self, data):
        if self._cur is not None:
            self._cur["text"] += data

    def handle_endtag(self, tag):
        if tag == "a" and self._cur is not None:
            self._cur["text"] = re.sub(r"\s+", " ", self._cur["text"]).strip()
            self.anchors.append(self._cur)
            self._cur = None


_OFFICIAL_LINK_RE = re.compile(
    r"/(?:ex/([a-z0-9]+)/?|products/[^/]+/([a-z0-9]+)\.html)(?:[?#]|$)",
    re.IGNORECASE)


def parse_official_index(page: str, base=OFFICIAL_INDEX_URL) -> dict:
    """公式商品一覧から {code_lower: {url, text}} を抜く（軽量差分の材料）。

    拡張パック系と分かるリンクだけを残す。表示テキストが空の画像リンクは
    /ex/<code>/ 形式のときだけ候補にし、商品ページ側で種別を確定する。
    """
    parser = _AnchorParser()
    parser.feed(page)
    out: dict[str, dict] = {}
    for a in parser.anchors:
        url = urllib.parse.urljoin(base, a["href"])
        if urllib.parse.urlparse(url).netloc != urllib.parse.urlparse(base).netloc:
            continue
        m = _OFFICIAL_LINK_RE.search(urllib.parse.urlparse(url).path)
        if not m:
            continue
        code = (m.group(1) or m.group(2)).lower()
        text = a["text"]
        if text and not re.search(r"拡張パック|ハイクラスパック", text):
            continue
        if not text and not m.group(1):
            continue
        out.setdefault(code, {"url": url, "text": text})
    return out


def _strip_tags(page: str) -> str:
    page = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", page)
    return htmllib.unescape(re.sub(r"<[^>]+>", " ", page))


def parse_official_product(page: str, code: str, url: str):
    """公式商品ページ -> 商品レコード。拡張パック系でなければ None。

    箱定価はパック価格から推測しない（list_price はパック価格のまま、
    BOX レコードの list_price は None）。
    """
    text = re.sub(r"\s+", " ", _strip_tags(page))
    # ナビや関連商品の弾名を拾わないよう、title / h1 を優先する。
    heads = " ".join(re.findall(r"(?is)<(?:title|h1)\b[^>]*>(.*?)</(?:title|h1)>", page))
    heads = re.sub(r"\s+", " ", _strip_tags(heads))
    pat = r"(強化拡張パック|拡張パック|ハイクラスパック)\s*「([^」]+)」"
    m = re.search(pat, heads) or re.search(pat, text)
    if not m:
        return None
    price = re.search(r"希望小売価格[：:\s]*([\d,]+)\s*円", text)
    rel = re.search(r"発売日[：:\s]*(\d{4})年(\d{1,2})月(\d{1,2})日", text)
    per = re.search(r"カード\s*(\d+)\s*枚入り", text)
    return {
        "id": code.lower(),
        "code": code.upper(),
        "kind": m.group(1),
        "name": m.group(2).strip(),
        "pack_list_price": int(price.group(1).replace(",", "")) if price else None,
        "cards_per_pack": int(per.group(1)) if per else None,
        "release": (f"{int(rel.group(1)):04d}-{int(rel.group(2)):02d}-"
                    f"{int(rel.group(3)):02d}") if rel else None,
        "series": "MEGA" if "MEGA" in text else None,
        "url": url,
    }


def schedule_events(release: str | None, now: dt.datetime) -> list[dict]:
    events = [{"kind": "announcement", "at": _iso(now), "done_at": None}]
    if release:
        base = dt.datetime.fromisoformat(release).replace(
            hour=9, tzinfo=JST)
        for kind, days in MILESTONES:
            events.append({"kind": kind,
                           "at": _iso(base + dt.timedelta(days=days)),
                           "done_at": None})
    return events


# ---------------------------------------------------------------------------
# カードソースのアダプタ
# ---------------------------------------------------------------------------

def tcgdex_rarity(label, code: str):
    if not label:
        return None
    key = str(label).strip().lower()
    if key in ("none", ""):
        return None
    if key == "mega hyper rare":
        return "MUR" if code.lower().startswith("m") else "UR"
    return TCGDEX_RARITY.get(key)


def _tcgdex_candidates(code: str) -> list[str]:
    raw = code.lower()
    cands = [code.upper(), raw]
    if re.search(r"\d[a-z]$", raw):  # sv6a -> SV6a
        cands.insert(0, raw[:-1].upper() + raw[-1])
    return list(dict.fromkeys(cands))


def fetch_tcgdex(http, code: str):
    """TCGdex JA（構造化）。未掲載なら None。レアリティは詳細で補う。"""
    data = used = None
    for cand in _tcgdex_candidates(code):
        try:
            data = http.get_json(f"{TCGDEX_BASE}/sets/{cand}")
            used = cand
            break
        except SourceUnavailable:
            continue
    if data is None:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("cards"), list):
        raise SafetyError(f"tcgdex schema abnormal for {code}")
    official = (data.get("cardCount") or {}).get("official")
    cards = []
    for c in data["cards"]:
        if not isinstance(c, dict) or c.get("localId") is None or not c.get("name"):
            raise SafetyError(f"tcgdex card schema abnormal for {code}: {c!r}")
        local = str(c["localId"])
        if not local.isdigit() or not official:
            # 特殊番号（プロモ等）は拡張パック自動取り込みの対象外。
            continue
        image = c.get("image")
        if image and not re.search(r"\.(png|jpe?g|webp)$", image, re.I):
            image = image.rstrip("/") + "/high.png"  # TCGdex 配信仕様
        cards.append({
            "number": f"{int(local):03d}/{int(official):03d}",
            "name": str(c["name"]).strip(),
            "rarity": tcgdex_rarity(c.get("rarity"), code),
            "image": image or None,
            "_local": local,
        })
    # レアリティ欠けだけ詳細で補う（シークレット優先、1弾分を上限に）。
    missing = sorted((c for c in cards if not c["rarity"]),
                     key=lambda c: -int(c["number"].split("/")[0]))
    for c in missing[:TCGDEX_DETAIL_LIMIT]:
        try:
            d = http.get_json(f"{TCGDEX_BASE}/cards/{used}-{c['_local']}")
        except SourceUnavailable:
            continue
        if isinstance(d, dict):
            c["rarity"] = tcgdex_rarity(d.get("rarity"), code)
    for c in cards:
        c.pop("_local", None)
    return {"source": "tcgdex", "kind": "structured", "cards": cards,
            "official_total": int(official) if official else None}


_JP_NAME_RE = re.compile(
    r"[ぁ-んァ-ヶ一-龥々ー・]+(?:Zex|ex|EX|VSTAR|VMAX|GX|V|\d+(?:\.\d+)?)?")
_NUMBER_RE = re.compile(r"(?<!\d)(\d{3})\s*/\s*(\d{3})(?!\d)")
# 「ジュカインexSR」のように ex の直後に付く表記も拾う。
_RARITY_RE = re.compile(
    r"(?:(?<![A-Za-z])|(?<=ex)|(?<=EX))(" +
    "|".join(re.escape(t) for t in RARITY_TOKENS) + r")(?![A-Za-z])")


def parse_cardlist_html(page: str, base_url: str) -> list[dict]:
    """公開カードリスト HTML の汎用パーサ（Cardstop / Fuji 形式）。

    「079/078 AR Bellsprout マダツボミ」「079/078 BellsproutマダツボミAR」
    のどちらも、番号で区切った区間から日本語名とレアリティを取る。
    画像はページ内に実在し、ファイル名にその番号を含むものだけ結び付ける。
    """
    images = []
    for m in re.finditer(r"""(?:src|href)\s*=\s*["']([^"']+\.(?:jpe?g|png|webp))["']""",
                         page, re.I):
        images.append(urllib.parse.urljoin(base_url, htmllib.unescape(m.group(1))))
    text = re.sub(r"\s+", " ", _strip_tags(page))
    matches = list(_NUMBER_RE.finditer(text))
    cards = []
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        seg = text[m.end():min(end, m.end() + 300)]
        names = _JP_NAME_RE.findall(seg)
        rarity = _RARITY_RE.search(seg)
        if not names:
            continue
        number = f"{m.group(1)}/{m.group(2)}"
        cands = [u for u in dict.fromkeys(images)
                 if re.search(rf"(?<!\d){m.group(1)}(?!\d)",
                              urllib.parse.urlparse(u).path.rsplit("/", 1)[-1])]
        cards.append({
            "number": number,
            "name": names[0],
            "rarity": rarity.group(1) if rarity else None,
            "image": cands[0] if len(cands) == 1 else None,
        })
    return cards


def fetch_cardlist(http, source: str, url: str):
    try:
        page = http.get_text(url)
    except SourceUnavailable:
        return None
    cards = parse_cardlist_html(page, url)
    if not cards:
        return None
    totals = {int(c["number"].split("/")[1]) for c in cards}
    return {"source": source, "kind": "unofficial", "cards": cards,
            "official_total": totals.pop() if len(totals) == 1 else None}


# ---------------------------------------------------------------------------
# 合意と安全な適用計画
# ---------------------------------------------------------------------------

def validate_source(src: dict) -> dict:
    """スキーマ・重複・分母の検査。異常は SafetyError（その回丸ごと見送り）。"""
    seen: dict[str, dict] = {}
    for c in src.get("cards") or []:
        if not isinstance(c, dict) or not re.fullmatch(r"\d{3}/\d{3}", str(c.get("number", ""))) \
                or not str(c.get("name") or "").strip():
            raise SafetyError(f"{src.get('source')}: card schema abnormal {c!r}")
        if c.get("rarity") is not None and c["rarity"] not in RARITY_TOKENS + ("K", "A"):
            raise SafetyError(f"{src.get('source')}: unknown rarity {c['rarity']!r}")
        if c.get("image") is not None and not str(c["image"]).startswith("https://"):
            raise SafetyError(f"{src.get('source')}: image not https {c['image']!r}")
        prev = seen.get(c["number"])
        if prev and (norm_name(prev["name"]), prev.get("rarity")) != \
                (norm_name(c["name"]), c.get("rarity")):
            raise SafetyError(f"{src.get('source')}: duplicate {c['number']} conflicts")
        seen.setdefault(c["number"], c)
    totals = {int(n.split("/")[1]) for n in seen}
    if len(totals) > 1:
        raise SafetyError(f"{src.get('source')}: mixed denominators {sorted(totals)}")
    return {**src, "cards": list(seen.values())}


UNLICENSED_IMAGE_HOSTS = {"fujicardshop.com", "www.fujicardshop.com"}


def _publishable_image(url) -> bool:
    """書面許可が確認できないホストの画像を自動公開しない（2026-12-17）。"""
    return bool(url) and (urllib.parse.urlparse(str(url)).hostname or "").lower() not in UNLICENSED_IMAGE_HOSTS


def consensus_cards(sources: list[dict]):
    """(accepted: {number: card}, rejected: [..]) を返す。

    公式／構造化は単独で confirmed（構造化シークレットはレアリティ必須）。
    それ以外は名前・番号・レアリティ一致の2ソース以上で provisional。
    合意できない番号は収録せず rejected に残す。
    """
    by_number: dict[str, list[dict]] = {}
    for src in sources:
        provenance = source_provenance(src["source"], src.get("provenance"))
        for c in src["cards"]:
            by_number.setdefault(c["number"], []).append(
                {**c, "source": src["source"], "kind": src["kind"],
                 "provenance": provenance})
    accepted, rejected = {}, []
    for number, entries in sorted(by_number.items()):
        n, total = (int(x) for x in number.split("/"))
        secret = n > total
        trusted = [e for e in entries if e["kind"] in ("official", "structured")
                   and (e.get("rarity") or not secret)]
        trusted.sort(key=lambda e: e["kind"] != "official")
        if trusted:
            e = trusted[0]
            agreeing_entries = [x for x in entries
                                if norm_name(x["name"]) == norm_name(e["name"])]
            agreeing = [x["source"] for x in agreeing_entries]
            image = (e.get("image") if _publishable_image(e.get("image")) else None) or next(
                (x.get("image") for x in entries
                 if norm_name(x["name"]) == norm_name(e["name"]) and _publishable_image(x.get("image"))),
                None)
            accepted[number] = {
                "number": number, "name": e["name"],
                "rarity": e.get("rarity"), "image": image,
                "status": "confirmed", "sources": agreeing,
                "source_details": [
                    {"source": x["source"], **x["provenance"]}
                    for x in agreeing_entries]}
            continue
        groups: dict[tuple, list[dict]] = {}
        for e in entries:
            if e.get("rarity"):
                groups.setdefault((norm_name(e["name"]), e["rarity"]), []).append(e)
        winners = [g for g in groups.values()
                   if len({e["provenance"]["independence_group"] for e in g}) >= 2]
        if len(winners) == 1 and len(groups) == 1:
            g = winners[0]
            accepted[number] = {
                "number": number, "name": g[0]["name"], "rarity": g[0]["rarity"],
                "image": next((e.get("image") for e in g if _publishable_image(e.get("image"))), None),
                "status": "provisional",
                "sources": sorted({e["source"] for e in g}),
                "source_details": [
                    {"source": e["source"], **e["provenance"]} for e in g]}
        else:
            rejected.append({"number": number,
                             "reason": "no_two_source_consensus" if not winners
                             else "source_conflict",
                             "sources": sorted({e["source"] for e in entries})})
    return accepted, rejected


def validate_master(master: dict) -> None:
    for key in ("singles", "boxes", "packs", "sets"):
        if not isinstance(master.get(key), list):
            raise SafetyError(f"master.{key} is not a list")
        ids = [x.get("id") for x in master[key] if isinstance(x, dict)]
        if len(ids) != len(master[key]) or None in ids or len(set(ids)) != len(ids):
            raise SafetyError(f"master.{key}: missing/duplicate ids")


def plan_ingestion(master: dict, images: dict | None, set_info: dict,
                   sources: list[dict], http=None) -> dict:
    """1弾分の適用計画を、コピーした master / images 上で作る。

    戻り値の master / images は安全弁を通った場合だけ書き込んでよい。
    矛盾・衝突・急減は SafetyError。画像は http があれば実在確認する。
    """
    validate_master(master)
    sources = [validate_source(s) for s in sources if s]
    code = set_info["code"]
    for src in sources:
        prev = (set_info.get("source_counts") or {}).get(src["source"])
        if prev and prev >= 10 and len(src["cards"]) < prev * 0.5:
            raise SafetyError(
                f"{src['source']}: count dropped {prev} -> {len(src['cards'])}")
        known_total = set_info.get("official_total")
        if known_total and src.get("official_total") and \
                src["official_total"] != known_total:
            raise SafetyError(f"{src['source']}: official_total conflict")

    accepted, rejected = consensus_cards(sources)
    new_master = copy.deepcopy(master)
    new_images = copy.deepcopy(images) if images is not None else None
    split = new_images is not None
    if split and not isinstance(new_images.get("items"), dict):
        raise SafetyError("images.json schema abnormal")
    by_id = {x["id"]: x for x in new_master["singles"]}
    added, filled, card_state = [], [], {}
    corrections, alerts, id_mappings = [], [], []
    prior_cards = set_info.get("cards") or {}

    for number, c in accepted.items():
        cid = card_id(code, number)
        card_state[cid] = {"status": c["status"], "sources": c["sources"],
                           "source_details": c.get("source_details") or [],
                           "number": number}
        existing = by_id.get(cid)
        prior = prior_cards.get(cid) or {}
        correction_eligible = bool(
            existing and c["status"] == "confirmed"
            and prior.get("status") == "provisional")
        mismatch_old = None
        if existing is None and c["status"] == "confirmed":
            candidates = []
            for old_id, old_state in prior_cards.items():
                old = by_id.get(old_id)
                if (old_state.get("status") == "provisional" and old
                        and old.get("set") == set_info["name"]
                        and old.get("number") not in accepted
                        and norm_name(old.get("name")) == norm_name(c["name"])
                        and old.get("rarity") == c.get("rarity")):
                    candidates.append((old_id, old, old_state))
            if len(candidates) > 1:
                raise SafetyError(
                    f"{cid}: provisional number mismatch is ambiguous "
                    f"{[x[0] for x in candidates]}")
            if candidates:
                mismatch_old = candidates[0]
        image = c.get("image")
        have_image = bool((new_images or {}).get("items", {}).get(cid)) or \
            bool(existing and existing.get("image"))
        if image and (not have_image or correction_eligible) and http is not None and \
                not http.verify_image(image):
            image = None  # 実在確認できない画像は採用しない
            rejected.append({"number": number, "reason": "image_unverified"})
        if existing is None:
            rec = {"id": cid, "image": None if split else image, "jan": None,
                   "name": c["name"], "number": number,
                   "rarity": c.get("rarity"), "set": set_info["name"]}
            if mismatch_old:
                old_id, old, old_state = mismatch_old
                # 番号違いは自動確定しない。正しい番号の行は要確認として
                # 作るが、台帳が参照し得る旧IDの行も削除せず対応表を残す。
                rec["provisional_number_mismatch"] = True
                old["provisional_old"] = True
                old["proposed_new_id"] = cid
                card_state[cid]["status"] = "alert_number_mismatch"
                card_state[cid]["proposed_from_old_id"] = old_id
                card_state[old_id] = {
                    **old_state, "status": "provisional_old",
                    "proposed_new_id": cid}
                mapping = {"old_id": old_id, "new_id": cid,
                           "old_number": old.get("number"),
                           "new_number": number, "status": "alert"}
                id_mappings.append(mapping)
                alerts.append({"type": "provisional_number_mismatch",
                               **mapping})
            new_master["singles"].append(rec)
            by_id[cid] = rec
            added.append(cid)
            if split and image:
                new_images["items"][cid] = image
            continue
        corrected = False
        for field, value in (("name", c["name"]), ("number", number),
                             ("rarity", c.get("rarity")),
                             ("set", set_info["name"])):
            old = existing.get(field)
            if old and value and norm_name(old) != norm_name(value):
                if correction_eligible and field in ("name", "rarity"):
                    # 公式／構造化で確定した暫定行は、台帳参照を守るため
                    # 同一IDのまま内容だけ直す。
                    corrections.append({"id": cid, "field": field,
                                        "old": old, "new": value})
                    existing[field] = value
                    corrected = True
                    continue
                raise SafetyError(
                    f"{cid}: existing {field}={old!r} conflicts with {value!r}")
            if not old and value:
                existing[field] = value
                filled.append(f"{cid}:{field}")
        if image and (not have_image or corrected):
            if split:
                new_images["items"][cid] = image
                existing["image"] = None
            else:
                existing["image"] = image
            filled.append(f"{cid}:image")

    # 商品（BOX / パック）。箱定価は推測しない。
    product = set_info.get("product") or {}
    box_id = set_info.get("box_id") or f"{code.lower()}-box"
    if set_info.get("name") and not any(
            x.get("name") == set_info["name"] for x in new_master["boxes"]):
        if any(x["id"] == box_id for x in new_master["boxes"]):
            raise SafetyError(f"box id collision {box_id}")
        new_master["boxes"].append({
            "category": "box", "id": box_id, "jan": None, "list_price": None,
            "name": set_info["name"], "release": product.get("release"),
            "series": product.get("series")})
        added.append(box_id)
    box = next((x for x in new_master["boxes"]
                if x.get("name") == set_info.get("name")), None)
    if box and not any(x["id"] == f"{box['id']}-pack" for x in new_master["packs"]):
        new_master["packs"].append({"id": f"{box['id']}-pack",
                                    "name": set_info["name"]})
        added.append(f"{box['id']}-pack")

    validate_master(new_master)
    for key in ("singles", "boxes", "packs", "sets"):
        if len(new_master[key]) < len(master[key]):
            raise SafetyError(f"master.{key} would shrink")
    return {"master": new_master, "images": new_images, "added": added,
            "filled": filled, "rejected": rejected, "card_state": card_state,
            "source_counts": {s["source"]: len(s["cards"]) for s in sources},
            "accepted": len(accepted), "corrections": corrections,
            "alerts": alerts, "id_mappings": id_mappings}


# ---------------------------------------------------------------------------
# イベント駆動の本体
# ---------------------------------------------------------------------------

def _default_state() -> dict:
    return {"official_links": {}, "official_product_count": None,
            "sets": {}, "ignored_codes": [],
            "last_inventory_at": None, "audit": []}


def _pending_milestones(state: dict, t: dt.datetime) -> list[dict]:
    out = []
    for code, info in sorted((state.get("sets") or {}).items()):
        if _set_complete(info):
            continue
        for e in info.get("events") or []:
            if not e.get("done_at") and _parse_iso(e.get("at")) and _parse_iso(e["at"]) <= t:
                out.append({"code": code, "kind": e.get("kind"), "at": e.get("at")})
    return out


def _known_codes(master: dict, state: dict) -> set[str]:
    codes = {x["id"].rsplit("-", 1)[0] for x in master["singles"]
             if re.search(r"-\d{3}$", x["id"])}
    return codes | set(state["sets"]) | set(state["ignored_codes"])


def _set_complete(info: dict) -> bool:
    return info.get("status") == "complete"


def _observe(http, info: dict) -> list[dict]:
    """対象弾だけの重い観測。未掲載ソースは飛ばし、失敗は例外で止める。"""
    sources = []
    tcg = fetch_tcgdex(http, info["code"])
    if tcg:
        sources.append(tcg)
    cardstop = fetch_cardlist(
        http, "cardstop", CARDSTOP_URL.format(code=info["code"].lower()))
    if cardstop:
        sources.append(cardstop)
    for name, url in (info.get("source_urls") or {}).items():
        src = fetch_cardlist(http, name, url)
        if src:
            sources.append(src)
    return sources


def run_pokemon(root=ROOT, now=None, http=None, dry_run=False,
                known_product_count=None) -> dict:
    """ポケカ新弾処理の入口。例外は監査 dict として返す。

    root: package/ ディレクトリ。now: datetime か ISO 文字列。
    http: get_text / get_json / verify_image を持つオブジェクト（既定 PoliteHttp）。
    dry_run: True なら一切書かない。
    戻り値: {"title","status","trigger","heavy_observations","added","filled",
             "rejected","products","sets","errors","dry_run", ...}
    """
    t = _now(now)
    audit = {"title": "pokemon", "status": "no_change", "at": _iso(t),
             "trigger": None, "heavy_observations": [], "added": [],
             "filled": [], "rejected": [], "products": [], "sets": {},
             "errors": [], "warnings": [], "dry_run": bool(dry_run),
             "official_product_count": None,
             "known_product_count": known_product_count,
             "pending_milestones": [], "alerts": [], "id_mappings": [],
             "planned_changes": {}}
    try:
        _run(Path(root), t, http or PoliteHttp(), dry_run, audit,
             known_product_count)
    except Exception as e:  # タイトル単位分離: 親へは監査結果で返す
        audit["status"] = "error"
        audit["errors"].append(f"{type(e).__name__}: {e}")
    return audit


def _run(root: Path, t: dt.datetime, http, dry_run: bool, audit: dict,
         known_product_count=None) -> None:
    data = root / "data"
    master_path, images_path = data / "master.json", data / "images.json"
    state_path = data / "new-set-state.json"
    master = load_json(master_path, None)
    if master is None:
        raise SafetyError("master.json missing")
    validate_master(master)
    images = load_json(images_path, None) if images_path.exists() else None
    whole_state = load_json(state_path, {})
    state = {**_default_state(), **(whole_state.get("pokemon") or {})}
    state_dirty = False
    audit["pending_milestones"] = _pending_milestones(state, t)
    if known_product_count is None:
        known_product_count = state.get("official_product_count")
        if known_product_count is None and state.get("official_links"):
            known_product_count = len(state["official_links"])
    audit["known_product_count"] = known_product_count

    # --- 軽い公式差分確認（1リクエスト） ---------------------------------
    try:
        page = http.get_text(OFFICIAL_INDEX_URL)
    except (SourceError, SourceUnavailable) as e:
        audit["status"] = "skipped_fetch_failure"
        audit["errors"].append(str(e))
        return  # 既存保持。次の軽い確認で自然に再試行する
    try:
        links = parse_official_index(page)
    except Exception as e:  # パース不能を「変化なし」にしない
        audit["status"] = "skipped_safety"
        audit["errors"].append(
            f"official product list parse failure: {type(e).__name__}: {e}")
        return
    audit["official_product_count"] = len(links)
    anomaly = product_count_anomaly(len(links), known_product_count)
    if anomaly:
        audit["status"] = "skipped_safety"
        audit["errors"].append(anomaly + "; keeping existing")
        return

    known = _known_codes(master, state)
    triggers: dict[str, str] = {}
    for code, link in links.items():
        if code not in known:
            triggers[code] = "announcement"
        elif code in state["sets"] and not _set_complete(state["sets"][code]) \
                and state["official_links"].get(code) not in (None, link):
            triggers[code] = "official_link_changed"

    # --- 節目と低頻度棚卸し ------------------------------------------------
    for code, info in state["sets"].items():
        if _set_complete(info) or code in triggers:
            continue
        retry = _parse_iso(info.get("retry_after"))
        if retry and retry > t:
            continue
        due = [e for e in info.get("events") or []
               if not e.get("done_at") and _parse_iso(e["at"]) <= t]
        if due:
            triggers[code] = "milestone:" + ",".join(e["kind"] for e in due)
    last_inv = _parse_iso(state.get("last_inventory_at"))
    if last_inv is None or t - last_inv >= dt.timedelta(days=INVENTORY_DAYS):
        incomplete = [c for c, i in state["sets"].items() if not _set_complete(i)]
        if incomplete:
            for code in incomplete:
                triggers.setdefault(code, "inventory")
            state["last_inventory_at"] = _iso(t)
            state_dirty = True

    if not triggers:
        # 変化なし: 重い取得なし・書き込みなし。初回だけリンク基準を保存。
        if not state["official_links"] and links:
            state["official_links"] = links
            state_dirty = True
        if state.get("official_product_count") is not None and \
                state["official_product_count"] != len(links):
            state["official_product_count"] = len(links)
            state_dirty = True
        if state_dirty and not dry_run:
            _write_state(state_path, whole_state, state, audit)
        return

    audit["trigger"] = triggers
    new_master, new_images = master, images
    try:
        for code, why in sorted(triggers.items()):
            info = state["sets"].get(code)
            if info is None:  # 発表イベント: 商品ページで種別と発売日を確定
                link = links[code]
                product = parse_official_product(
                    http.get_text(link["url"]), code, link["url"])
                if product is None:
                    state["ignored_codes"] = sorted(
                        set(state["ignored_codes"]) | {code})
                    state_dirty = True
                    continue
                info = {"code": product["code"], "name": product["name"],
                        "release": product["release"], "product": product,
                        "official_total": None, "source_urls": {},
                        "source_counts": {}, "cards": {}, "status": "announced",
                        "events": schedule_events(product["release"], t),
                        "retry_after": None}
                state["sets"][code] = info
                audit["products"].append(product)
                state_dirty = True
            audit["heavy_observations"].append({"code": code, "why": why})
            sources = _observe(http, info)
            totals = {s["official_total"] for s in sources if s.get("official_total")}
            if len(totals) > 1:
                raise SafetyError(f"{code}: official_total differs {sorted(totals)}")
            if totals and not info.get("official_total"):
                info["official_total"] = totals.pop()
            plan = plan_ingestion(new_master, new_images, info, sources, http=http)
            new_master, new_images = plan["master"], plan["images"]
            audit["added"] += plan["added"]
            audit["filled"] += plan["filled"]
            audit["rejected"] += plan["rejected"]
            audit["alerts"] += plan.get("alerts") or []
            audit["id_mappings"] += plan.get("id_mappings") or []
            audit["planned_changes"].setdefault("corrections", []).extend(
                plan.get("corrections") or [])
            audit["sets"][code] = {"accepted": plan["accepted"],
                                   "sources": plan["source_counts"]}
            # provisional -> confirmed の昇格を含め、カード状態を更新する。
            for cid, cs in plan["card_state"].items():
                old = info["cards"].get(cid) or {}
                if old.get("status") == "confirmed" and cs["status"] != "confirmed":
                    continue
                info["cards"][cid] = cs
            info["source_counts"] = {**info.get("source_counts", {}),
                                     **plan["source_counts"]}
            if plan.get("id_mappings"):
                mappings = info.setdefault("id_mappings", [])
                known_maps = {(x.get("old_id"), x.get("new_id")) for x in mappings}
                mappings.extend(x for x in plan["id_mappings"]
                                if (x["old_id"], x["new_id"]) not in known_maps)
            info["last_observed_at"] = _iso(t)
            info["retry_after"] = None
            for e in info.get("events") or []:
                if not e.get("done_at") and _parse_iso(e["at"]) <= t:
                    e["done_at"] = _iso(t)
            # 全節目が終わり、暫定も欠けも無ければ完了。以後は観測しない。
            if info.get("events") and all(e.get("done_at") for e in info["events"]) \
                    and info["cards"] and not plan["rejected"] \
                    and all(c["status"] == "confirmed"
                            for c in info["cards"].values()):
                info["status"] = "complete"
            elif info["cards"]:
                info["status"] = "ingesting"
            state_dirty = True
    except (SourceError, SourceUnavailable, SafetyError) as e:
        # その回のポケカ変更を丸ごと見送る。master / images は書かない。
        audit["status"] = ("skipped_safety" if isinstance(e, SafetyError)
                           else "skipped_fetch_failure")
        audit["errors"].append(str(e))
        audit["added"], audit["filled"] = [], []
        audit["planned_changes"] = {"applied": False}
        for code in triggers:
            if code in state["sets"]:
                state["sets"][code]["retry_after"] = _iso(
                    t + dt.timedelta(hours=RETRY_AFTER_HOURS))
        if not dry_run:
            _write_state(state_path, whole_state, state, audit)
        return

    state["official_links"] = {**state["official_links"], **links}
    state["official_product_count"] = len(links)
    audit["planned_changes"].update({
        "applied": not dry_run, "added_ids": list(audit["added"]),
        "existing_record_changes": list(audit["filled"]),
        "products": copy.deepcopy(audit["products"]),
        "id_mappings": copy.deepcopy(audit["id_mappings"])})
    audit["pending_milestones"] = _pending_milestones(state, t) if not dry_run else audit["pending_milestones"]
    audit["status"] = "dry_run" if dry_run else (
        "updated" if audit["added"] or audit["filled"] else "observed_no_change")
    if dry_run:
        return
    if new_master != master:
        atomic_write_json(master_path, new_master)
    if new_images is not None and new_images != images:
        atomic_write_json(images_path, new_images)
    if state_dirty:
        _write_state(state_path, whole_state, state, audit)


def _write_state(path: Path, whole: dict, state: dict, audit: dict) -> None:
    state["audit"] = (state.get("audit") or [])[-(AUDIT_KEEP - 1):] + [{
        k: audit[k] for k in ("at", "status", "trigger", "heavy_observations",
                              "added", "filled", "rejected", "errors",
                              "official_product_count", "known_product_count",
                              "pending_milestones", "alerts", "id_mappings")}]
    whole = {**whole, "pokemon": state}
    atomic_write_json(path, whole, compact=False)


def index_fingerprint(links: dict) -> str:
    """差分確認用の安定ハッシュ（テスト・監査用）。"""
    return hashlib.sha256(json.dumps(
        links, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


if __name__ == "__main__":
    print(json.dumps(run_pokemon(), ensure_ascii=False, indent=1))
