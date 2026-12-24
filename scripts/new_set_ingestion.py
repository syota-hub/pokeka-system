#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ポケカ新弾のイベント駆動取り込み。

主方式は定期的な重い巡回ではない。既存 watch（抽選監視のため短間隔）から
呼ばれても、通常は公式レギュレーション索引と、その先頭（最新）
シリーズページだけを取得してリンク差分を見る。商品検索UI
``/products/`` は静的HTMLに商品リンクが無く（2026-12-17実実行で0件）、
公式API/JSONも特定できなかったため検知経路に使わない。全シリーズを
20分ごとに取得せず、索引の先頭が未見シリーズへ変われば次シリーズとして
扱う。対象弾の
重い観測（TCGdex / カードリスト / 画像実在確認）は、次のときだけ起動する。

* 公式一覧に未知の拡張パックが現れた（発表イベント）
* 既知の未完了セットの公式リンク表示が変わった
* 発表時に登録した節目が来た（カードリスト公開見込み=発売7日前、発売日、
  発売+3日、+7日、+30日、+90日）
* 30日ごとの低頻度棚卸しで、未完了セットだけを再観測する

何もない期間は全件取得も対象弾取得も繰り返さない。変化なしの回は
状態ファイルも書かない（20分ごとの無意味な commit を作らない）。
公式索引／最新シリーズが取得不能・0件・急減・パース不能でも、既知
セットの期限到来キューだけは degraded 経路で処理する。ただし新規発表・
商品登録・公式基準更新・節目消費・棚卸しはせず、status は skipped_* の
ままにする。カード側の安全異常／取得失敗で計画が成立しなければ、その回の
カード変更は全体ロールバックする。

安全弁:
* 単一の非公式ソースでは収録しない。公式／構造化ソース（TCGdex）、または
  名前・番号・レアリティが一致する非公式2ソース以上の合意だけを採用する。
  公式未掲載シークレットの2ソース合意は provisional として状態に残し、
  後日公式／構造化ソースと一致したら confirmed へ昇格する。
* 既存の非空フィールドは上書きしない。ID衝突、番号／セット矛盾、重複、
  スキーマ異常、ソース件数の急減、系統的とみなせる多数の名前／
  レアリティ矛盾は、その回のポケカ変更を丸ごと見送る。少数の名前／
  レアリティ矛盾だけは該当行を隔離し（既存行・状態・画像に触らない）、
  他行を進める。公式 confirmed の既存行は非公式源より優先し、それ以外
  の隔離は手動確認 alert にする。
* 取得失敗は既存保持。重い観測の失敗は retry_after を置き、短間隔で
  叩き直さない。書き込みは原子的（tmp + os.replace）。ユーザー通知なし。
* 画像は URL を推測生成しない（ソース応答に現れた URL のみ。TCGdex の
  ベースURL + /high.png は同 API の配信仕様）。本体は保存せず URL のみ。
  新規パイプライン画像は、状態のカード行にその URL と完全一致する
  visual_checked 印（{"url": ..., "checked_at": ..., "by": ...}）が
  あり、実在確認（HEAD、不可なら Range GET）も通ったものだけを
  master / images の表示用 URL へ進める。真偽値 True だけの印や、
  別 URL への印は無効（URL が変われば再確認）。未確認候補は状態の
  image_candidate／出典と未充足キューにだけ残し、表示用には入れない。
  すでに表示データにある既存画像（Limitless 等）はこの新規ゲートで
  一斉に消さない（existing_grandfathered として区別して記録する）。
  ただし未許可ショップホストの既存 URL は「表示済み」と数えない。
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

import ingest_pipeline as pipe

ROOT = Path(__file__).resolve().parents[1]
JST = dt.timezone(dt.timedelta(hours=9))

OFFICIAL_INDEX_URL = "https://www.pokemon-card.com/rules/regulation/"
# official_product_count の定義: 最新シリーズページに表示された拡張
# パック／ハイクラスパックの商品行数。M1 のメガブレイブ／
# メガシンフォニアのように同一コードの2商品は2件と数える。一方、
# official_links と official_code_count はコードで一意化する。
OFFICIAL_PRODUCT_COUNT_DEFINITION = (
    "displayed expansion/high-class pack product rows in the latest "
    "regulation series; products sharing one code are counted separately, "
    "while official_links/official_code_count are deduplicated by code")
# 実マスター確認済み（2026-12-17）: 公式 M1 は m1- ではなく
# m1l-（メガブレイブ92件）と m1s-（メガシンフォニア92件）。
OFFICIAL_CODE_MASTER_PREFIXES = {"m1": ("m1l", "m1s")}
TCGDEX_BASE = "https://api.tcgdex.net/v2/ja"
# CardDex 公開API（キー不要、30 req/min・1,000 req/day）。利用時は
# 「Data by CardDex」+ https://carddex.dev の表示が必須（index.html）。
# カタログは TCGdex 派生＋独自追加のため独立系統は tcgdex と同一に数える。
# 規約はカード画像の権利を与えていない（画像採用時もその留保を記録する）。
CARDDEX_BASE = "https://api.carddex.dev/v1"
CARDDEX_ATTRIBUTION = "Data by CardDex https://carddex.dev"
# キー無し制限は 30 req/min・1,000 req/day/IP（2026-12-17 調査）。
# ローカル上限はそれより内側に置く。watch が24時間20分おきでも最大72回/日
# なので、API 10回/回 + robots.txt 最大2ホスト分を足しても 72*12=864 <
# 1,000。武装中は日次カウンタ（UTC日、状態へ永続化）でも 900 で止める。
# 間隔 2.5 秒は 24回/分以下。429 が出たらその回の CardDex は以後叩かない。
CARDDEX_REQUESTS_PER_RUN = 10
CARDDEX_DAILY_LOCAL_CAP = 900
CARDDEX_DAILY_LIMIT = 1000
CARDDEX_MIN_INTERVAL_SEC = 2.5
SCHEDULED_RUNS_PER_DAY_MAX = 72  # 20分おきを24時間回した場合の上限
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
    "carddex": {"family": "carddex", "independence_group": "tcgdex",
                "origin": "TCGdex-derived catalog with CardDex additions; "
                          + CARDDEX_ATTRIBUTION
                          + "; card image rights not granted by its terms"},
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


def _count_anomaly(current: int, known, label: str, noun: str) -> str | None:
    if current == 0:
        return f"{label} parsed 0 {noun}"
    if isinstance(known, int) and known >= 4 and current * 2 <= known:
        return f"{label} count dropped {known} -> {current}"
    return None


def product_count_anomaly(current: int, known) -> str | None:
    return _count_anomaly(current, known, "official product list", "products")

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


class SourceParseError(Exception):
    """200 だが想定構造でない／0件。未掲載（404）と区別して源を隔離する。"""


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

    @staticmethod
    def _throttle_policy(host: str, min_interval=MIN_INTERVAL_SEC):
        """(間隔を共有するキー, 最小間隔秒)。*.carddex.dev は api と画像を
        合わせて 2.5 秒間隔（24回/分以下 < 30回/分）にする。"""
        host = str(host or "").lower()
        if host == "carddex.dev" or host.endswith(".carddex.dev"):
            return "carddex.dev", max(min_interval, CARDDEX_MIN_INTERVAL_SEC)
        return host, min_interval

    def _throttle(self, host: str) -> None:
        key, interval = self._throttle_policy(host, self.min_interval)
        wait = interval - (time.monotonic() - self._last.get(key, 0.0))
        if wait > 0:
            time.sleep(wait)
        self._last[key] = time.monotonic()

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
        self._throttle(urllib.parse.urlparse(url).hostname or "")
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
            except SourceError as e:
                if "HTTP 429" in str(e) or "HTTP 403" in str(e):
                    raise  # 制限／拒否へ Range GET や次の画像で重ねて叩かない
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


_SERIES_LINK_RE = re.compile(r"^/rules/regulation/([a-z0-9-]+)\.html$",
                             re.IGNORECASE)
_OFFICIAL_PRODUCT_PATH_RES = (
    re.compile(r"^/ex/([a-z][a-z0-9]*)(?:/(?:index\.html)?)?$", re.IGNORECASE),
    re.compile(r"^/product/([a-z][a-z0-9]*)(?:/(?:index\.html)?|\.html)?$",
               re.IGNORECASE),
    re.compile(r"^/products/(?:[^/]+/)*([a-z][a-z0-9]*)\.html$", re.IGNORECASE),
)


def _anchors(page: str) -> list[dict]:
    parser = _AnchorParser()
    parser.feed(page)
    parser.close()
    return parser.anchors


def parse_regulation_index(page: str, base=OFFICIAL_INDEX_URL) -> list[dict]:
    """公式レギュレーション索引のシリーズリンクを出現順に一意化する。

    実ページでは同じ一覧が複数節に再掲されるため、最初の出現順だけを
    残す。先頭を最新シリーズとし、他シリーズのページは通常回に取らない。
    """
    out, seen = [], set()
    base_host = (urllib.parse.urlparse(base).hostname or "").lower()
    for a in _anchors(page):
        url = urllib.parse.urljoin(base, a["href"])
        parsed = urllib.parse.urlparse(url)
        if (parsed.hostname or "").lower() != base_host:
            continue
        m = _SERIES_LINK_RE.fullmatch(parsed.path)
        if not m or "シリーズ" not in a["text"] or url in seen:
            continue
        seen.add(url)
        out.append({"slug": m.group(1).lower(), "url": url, "text": a["text"]})
    return out


def parse_official_series(page: str, base=OFFICIAL_INDEX_URL) -> dict:
    """最新シリーズページから拡張パック系の商品行とコード別リンクを抜く。

    ``/ex/m7/``、``/ex/m5/index.html``、公式別ホストの
    ``https://www.30th.pokemon-card.com/product/m6a`` を拾う。ホストは
    pokemon-card.com とそのサブドメインに限り、表示文が拡張パック／
    ハイクラスパックの行だけを採用する（構築デッキ等を混ぜない）。
    商品行数は同一コードでも商品ごとに数え、リンクはコードで一意化する。
    """
    products, seen = [], set()
    for a in _anchors(page):
        url = urllib.parse.urljoin(base, a["href"])
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" or not (
                host == "pokemon-card.com" or host.endswith(".pokemon-card.com")):
            continue
        if not re.search(r"拡張パック|ハイクラスパック", a["text"]):
            continue
        code = None
        for pat in _OFFICIAL_PRODUCT_PATH_RES:
            m = pat.fullmatch(parsed.path)
            if m:
                code = m.group(1).lower()
                break
        if not code:
            continue
        item = {"code": code, "url": url, "text": a["text"]}
        key = (code, url, a["text"])
        if key not in seen:
            seen.add(key)
            products.append(item)
    links: dict[str, dict] = {}
    for item in products:
        link = links.get(item["code"])
        if link is None:
            links[item["code"]] = {"url": item["url"], "text": item["text"]}
        elif item["text"] not in link["text"].split(" / "):
            # コード単位の既存状態形を守りつつ、同コード複数商品の表示
            # 変化も差分材料に残す。商品行そのものは products が正。
            link["text"] += " / " + item["text"]
    return {"links": links, "products": products,
            "product_count": len(products), "code_count": len(links)}


def parse_official_index(page: str, base=OFFICIAL_INDEX_URL) -> dict:
    """互換用: シリーズページ相当HTMLからコード別リンクだけを返す。"""
    return parse_official_series(page, base)["links"]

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
            "url": f"{TCGDEX_BASE}/sets/{used}",
            "official_total": int(official) if official else None}


class CardDexBudget:
    """CardDex API の1回・1日上限と 429 停止を、弾をまたいで共有する。

    armed=false のドライランは状態を書かない契約のため、カウンタは
    読み取り専用として残り枠を尊重し、その回の使用数は監査にだけ出す
    （ドライラン自体は ingest_status が24時間に1回へ制限する）。武装中は
    呼び出し側が usage() を状態へ書く。セット一覧は実行内でのみメモ化し、
    本文を状態やリポジトリへは残さない。
    """

    def __init__(self, used_today=0, date_utc=None,
                 per_run=CARDDEX_REQUESTS_PER_RUN,
                 daily_cap=CARDDEX_DAILY_LOCAL_CAP):
        self.used_today = max(0, int(used_today or 0))
        self.date_utc = date_utc
        self.per_run, self.daily_cap = per_run, daily_cap
        self.run_requests = 0
        self.blocked_429 = False
        self.sets_listing = None

    def get_json(self, http, url: str):
        if self.blocked_429:
            raise SourceError("carddex stopped for this run after HTTP 429")
        if self.run_requests >= self.per_run:
            raise SourceError(
                f"carddex local per-run budget exhausted ({self.per_run})")
        if self.used_today + self.run_requests >= self.daily_cap:
            raise SourceError(
                f"carddex local daily budget exhausted ({self.daily_cap} "
                f"on {self.date_utc})")
        self.run_requests += 1  # 失敗・404 も1リクエストとして数える
        try:
            return http.get_json(url)
        except SourceError as e:
            if "429" in str(e):
                self.blocked_429 = True
            raise

    def usage(self) -> dict:
        return {"date_utc": self.date_utc,
                "requests": self.used_today + self.run_requests,
                "run_requests": self.run_requests,
                "per_run_cap": self.per_run,
                "daily_local_cap": self.daily_cap,
                "daily_limit": CARDDEX_DAILY_LIMIT,
                "blocked_429": self.blocked_429}


def fetch_carddex(http, info: dict, budget: CardDexBudget | None = None):
    """CardDex 公開API（構造化、TCGdex と同一独立系統）。未掲載なら None。

    セットIDは推測せず、sets?catalog=ja 応答から set_code 一致かつ
    名前／発売日が公式商品と矛盾しない行の id を取る。カードは
    pageSize=250 でページングし meta を検査する。番号は official_cards と
    組み、レアリティは既存 TCGDEX_RARITY 対応、画像は応答行の image_url
    のみ（パターン生成なし）。画像権利は規約が付与していないため、
    採用候補にもその留保を image_meta として正直に付ける。
    429 等の取得失敗は SourceError のまま呼び出し側で源別に分離する。
    保持するのは番号・日本語名・レアリティ・image_url と出典メタだけ。
    生応答、価格、name_en、外部マーケットID等は捨てる（バルク再公開や
    無料プランの価格バルク保持にしないため。運用メモ参照）。
    """
    code = str(info["code"])
    budget = budget or CardDexBudget()
    if budget.sets_listing is None:
        budget.sets_listing = budget.get_json(
            http, f"{CARDDEX_BASE}/sets?catalog=ja")
    listing = budget.sets_listing
    rows = listing.get("data") if isinstance(listing, dict) else None
    if not isinstance(rows, list):
        raise SourceParseError("carddex sets response has no data list")
    release = info.get("release") or (info.get("product") or {}).get("release")
    matched, contradicted = [], []
    for row in rows:
        if not isinstance(row, dict) or str(row.get("set_code") or "").upper() != code.upper():
            continue
        bad = (info.get("name") and row.get("name")
               and norm_name(row["name"]) != norm_name(info["name"])) or \
              (release and row.get("release_date")
               and str(row["release_date"])[:10] != str(release)[:10])
        (contradicted if bad else matched).append(row)
    if not matched and not contradicted:
        return None  # 未掲載
    if len(matched) != 1:
        raise SafetyError(
            f"carddex: set_code {code} is ambiguous or contradicts the "
            f"official product (matched={len(matched)}, "
            f"contradicted={len(contradicted)})")
    srow = matched[0]
    set_id, official = srow.get("id"), srow.get("official_cards")
    if not set_id or not isinstance(official, int) or official <= 0:
        raise SourceParseError(f"carddex set row incomplete for {code}: {srow!r}")
    base = f"{CARDDEX_BASE}/sets/{urllib.parse.quote(str(set_id), safe='')}/cards"
    raw, page, total, total_pages = [], 1, None, None
    while True:
        url = f"{base}?pageSize=250" + (f"&page={page}" if page > 1 else "")
        doc = budget.get_json(http, url)
        data = doc.get("data") if isinstance(doc, dict) else None
        meta = doc.get("meta") if isinstance(doc, dict) else None
        if not isinstance(data, list) or not isinstance(meta, dict):
            raise SourceParseError(f"carddex cards response abnormal for {code}")
        if meta.get("page") not in (None, page):
            raise SourceParseError(f"carddex page mismatch for {code}: {meta!r}")
        if total is None:
            total, total_pages = meta.get("total"), meta.get("totalPages")
        elif (meta.get("total"), meta.get("totalPages")) != (total, total_pages):
            raise SourceParseError(f"carddex meta changed mid-paging for {code}")
        raw.extend(data)
        if not isinstance(total_pages, int) or page >= total_pages:
            break
        page += 1
        if page > 20:  # 250件×20 を超える弾は想定外。無限に叩かない
            raise SourceParseError(f"carddex paging too long for {code}")
    if isinstance(total, int) and len(raw) != total:
        raise SourceParseError(
            f"carddex count mismatch for {code}: meta.total={total} rows={len(raw)}")
    if not raw:
        raise SourceParseError(f"carddex returned 0 cards for {code}")
    cards, skipped = [], 0
    for c in raw:
        if not isinstance(c, dict) or not str(c.get("name") or "").strip():
            raise SafetyError(f"carddex card schema abnormal for {code}: {c!r}")
        number = str(c.get("number") or "")
        if not number.isdigit():
            skipped += 1  # 特殊番号は拡張パック自動取り込みの対象外
            continue
        image = c.get("image_url") or None
        card = {"number": f"{int(number):03d}/{official:03d}",
                "name": str(c["name"]).strip(),
                "rarity": tcgdex_rarity(c.get("rarity"), code),
                "image": image if isinstance(image, str) else None}
        if card["image"]:
            card["image_meta"] = {
                "source": "carddex",
                "identity": "api row: set+number+name+rarity",
                "rights": "not_granted_by_carddex_terms",
                "visual": "not_checked",
                "attribution": CARDDEX_ATTRIBUTION}
        cards.append(card)
    return {"source": "carddex", "kind": "structured", "cards": cards,
            "url": f"{base}?pageSize=250", "official_total": official,
            "metadata": {"set_id": set_id, "total_cards": srow.get("total_cards"),
                         "skipped_special_numbers": skipped,
                         "attribution": CARDDEX_ATTRIBUTION,
                         "image_rights": "not_granted_by_carddex_terms"}}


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
    """404 は SourceUnavailable、200 で0件は SourceParseError（未掲載と
    HTML変更を区別する）。源別分離は呼び出し側（_observe）が行う。"""
    page = http.get_text(url)
    cards = parse_cardlist_html(page, url)
    if not cards:
        raise SourceParseError(f"{source}: 200 but 0 cards parsed from {url}")
    totals = {int(c["number"].split("/")[1]) for c in cards}
    return {"source": source, "kind": "unofficial", "cards": cards, "url": url,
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


# Fuji（規約で書面許可なし利用を制限）と、価格・リスト用ショップの画像。
# サブドメイン込みで弾く。CardDex 画像はここには入れない: API応答の
# カード行に直接結び付く一方で権利は未付与であり、その留保を出典メタに
# 残したうえで、既存 Limitless 直リンク運用と同種の扱いにする。
UNLICENSED_IMAGE_HOSTS = {"fujicardshop.com", "cardstophk.com"}


def _publishable_image(url) -> bool:
    """書面許可が確認できないショップホストの画像を自動公開しない。"""
    host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    return bool(url) and not any(
        host == h or host.endswith("." + h) for h in UNLICENSED_IMAGE_HOSTS)


# 画像候補の優先順位。公式が最優先で、源の取得順（CardDex が先）で
# 公式画像が構造化源に負けないように明示する。
IMAGE_KIND_RANK = {"official": 0, "structured": 1, "unofficial": 2}


def _image_candidates(entries, name, rarity) -> list[dict]:
    """同一番号の応答行のうち、名前（と、決まっていればレアリティ）が
    一致する行の画像候補を公式優先で返す。セットは取得対象弾で固定済み。
    URLパターンの推測生成はしない。未許可ショップホストは候補にもしない。"""
    ordered = sorted(enumerate(entries),
                     key=lambda x: (IMAGE_KIND_RANK.get(x[1].get("kind"), 3), x[0]))
    out, seen = [], set()
    for _, e in ordered:
        if not _publishable_image(e.get("image")) or e["image"] in seen:
            continue
        if norm_name(e["name"]) != norm_name(name):
            continue
        if rarity and e.get("rarity") != rarity:
            continue
        seen.add(e["image"])
        meta = dict(e.get("image_meta") or {
            "source": e["source"],
            "identity": "source row: set+number+name"
                        + ("+rarity" if rarity else ""),
            "rights": "unknown", "visual": "not_checked"})
        out.append({"url": e["image"], "source": e["source"],
                    "kind": e.get("kind"), "provenance": meta})
    return out


def _image_candidate(entries, name, rarity):
    cands = _image_candidates(entries, name, rarity)
    return (cands[0]["url"], cands[0]["provenance"]) if cands else (None, None)


def visual_checked_url(prior_card) -> str | None:
    """URL 単位の目視印だけを認める。

    状態のカード行 visual_checked が {"url": <目視した正確なURL>, ...}
    のときだけその URL を返す。True 等の真偽値、URL の無い印は無効なので、
    候補 URL が変われば印は一致せず再確認になる。"""
    mark = (prior_card or {}).get("visual_checked")
    if isinstance(mark, dict) and isinstance(mark.get("url"), str) and mark["url"]:
        return mark["url"]
    return None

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
            for x in trusted[1:]:  # 構造化源同士の矛盾を先着で決めない
                if norm_name(x["name"]) != norm_name(e["name"]) or (
                        x.get("rarity") and e.get("rarity")
                        and x["rarity"] != e["rarity"]):
                    raise SafetyError(
                        f"{number}: trusted sources conflict "
                        f"{e['source']} vs {x['source']}")
            # 名前だけ合う源を合意源に数えない（M7: Cardstop は正しい
            # レアリティで、誤った CardDex 候補の裏付けではない）
            agreeing_entries = [x for x in entries
                                if norm_name(x["name"]) == norm_name(e["name"])
                                and (not x.get("rarity") or not e.get("rarity")
                                     or x["rarity"] == e["rarity"])]
            agreeing = [x["source"] for x in agreeing_entries]
            cands = _image_candidates(entries, e["name"], e.get("rarity"))
            accepted[number] = {
                "number": number, "name": e["name"],
                "rarity": e.get("rarity"),
                "image": cands[0]["url"] if cands else None,
                "image_meta": cands[0]["provenance"] if cands else None,
                "image_candidates": cands,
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
            cands = _image_candidates(g, g[0]["name"], g[0]["rarity"])
            accepted[number] = {
                "number": number, "name": g[0]["name"], "rarity": g[0]["rarity"],
                "image": cands[0]["url"] if cands else None,
                "image_meta": cands[0]["provenance"] if cands else None,
                "image_candidates": cands,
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
    image_gate: dict[str, dict] = {}   # cid -> 候補／目視印／実在確認の結果
    corrected_ids: set[str] = set()
    # --- 既存行矛盾の隔離 -------------------------------------------------
    # 実例（2026-12-17 M7）: 公式 confirmed の m7-032 C／m7-047 U に対し
    # CardDex だけが U／C と誤り、1件目で全体見送りになって画像36件にも
    # 到達しなかった。番号／セット矛盾はID衝突級なので全体見送りのまま。
    # 名前／レアリティの少数矛盾は行単位で隔離するが、多数なら別弾混入等
    # の系統的異常として全体見送りする。隔離行は accepted から外すため、
    # 既存行・カード状態・画像・キュー解決のどれにも触らない。
    quarantined = []
    for number, c in list(accepted.items()):
        cid = card_id(code, number)
        existing = by_id.get(cid)
        if existing is None:
            continue
        prior = prior_cards.get(cid) or {}
        eligible = bool(c["status"] == "confirmed"
                        and prior.get("status") == "provisional")
        conflicts = []
        for field, value in (("name", c["name"]), ("number", number),
                             ("rarity", c.get("rarity")),
                             ("set", set_info["name"])):
            old_value = existing.get(field)
            if old_value and value and norm_name(old_value) != norm_name(value):
                if field in ("number", "set"):
                    raise SafetyError(
                        f"{cid}: existing {field}={old_value!r} "
                        f"conflicts with {value!r}")
                if not eligible:
                    conflicts.append({"field": field, "existing": old_value,
                                      "candidate": value})
        if not conflicts:
            continue
        official_existing = bool(prior.get("status") == "confirmed"
                                 and "official" in (prior.get("sources") or []))
        candidate_official = "official" in (c.get("sources") or [])
        kept_official = official_existing and not candidate_official
        quarantined.append({
            "id": cid, "number": number, "conflicts": conflicts,
            "candidate_sources": c.get("sources") or [],
            "resolution": ("existing_official_kept" if kept_official
                           else "manual_confirmation_required")})
        del accepted[number]
    if len(quarantined) > max(2, (len(accepted) + len(quarantined)) // 20):
        raise SafetyError(
            f"{code}: {len(quarantined)} existing-record conflicts; "
            "systematic mismatch suspected")
    for q in quarantined:
        rejected.append({"number": q["number"],
                         "reason": "existing_record_conflict_quarantined",
                         "id": q["id"], "conflicts": q["conflicts"],
                         "resolution": q["resolution"]})
        if q["resolution"] != "existing_official_kept":
            alerts.append({"type": "existing_record_conflict", **q})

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
        # --- 目視ゲート（新規パイプライン画像だけが対象） -----------------
        # 表示用へ進めるのは、状態の visual_checked 印が URL まで完全一致
        # する候補だけ（候補は公式優先。公式が未確認でも、目視済みの
        # 下位候補があればそちらを出す）。未確認候補へは HEAD もしない。
        # 既存の表示画像は消さず、未許可ショップホストだけ表示済みに数えない。
        cands = c.get("image_candidates") or []
        checked_url = visual_checked_url(prior)
        checked = next((x for x in cands if x["url"] == checked_url), None)
        if isinstance(prior.get("visual_checked"), dict):
            card_state[cid]["visual_checked"] = copy.deepcopy(
                prior["visual_checked"])  # 印は監査として持ち越す
        if cands:
            card_state[cid]["image_candidates"] = [
                {k: x.get(k) for k in ("url", "source", "kind")} for x in cands]
            card_state[cid]["image_candidate"] = {
                **cands[0], "visual_checked": cands[0]["url"] == checked_url}
        existing_image = (new_images or {}).get("items", {}).get(cid) or \
            (existing or {}).get("image")
        have_image = _publishable_image(existing_image)
        image = checked["url"] if checked else None
        unverified = False
        if image and (not have_image or correction_eligible) and http is not None and \
                not http.verify_image(image):
            image, unverified = None, True  # 実在確認できない画像は出さない
            rejected.append({"number": number, "reason": "image_unverified"})
        image_gate[cid] = {"candidates": cands, "checked": checked,
                           "checked_url": checked_url,
                           "unverified": unverified,
                           "existing_image": existing_image if have_image else None}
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
        if corrected:
            corrected_ids.add(cid)
        if image and (not have_image or corrected):
            if split:
                new_images["items"][cid] = image
                existing["image"] = None
            else:
                existing["image"] = image
            filled.append(f"{cid}:image")

    # 未充足キュー材料。時刻と next_retry_at は呼び出し側が節目から決める。
    pending, resolved = [], []
    low = code.lower()
    for number, c in accepted.items():
        cid = card_id(code, number)
        rec = by_id[cid]
        gate = image_gate.get(cid) or {}
        cands = gate.get("candidates") or []
        raw_final = (new_images or {}).get("items", {}).get(cid) or rec.get("image")
        final_image = raw_final if _publishable_image(raw_final) else None
        resolved.append(pipe.queue_key("consensus", low, cid, "card"))
        # 修正でカード内容が変わった行は、既存画像が残っていても未確認
        # 候補をキューに残す（既存が別カードの絵の可能性があるため）。
        needs_check = bool(cands) and not (
            gate.get("checked") and final_image == gate["checked"]["url"]) and \
            (not final_image or cid in corrected_ids)
        if gate.get("checked") and final_image == gate["checked"]["url"]:
            card_state[cid]["image_policy"] = "visual_checked"
            card_state[cid]["image_provenance"] = {
                **gate["checked"]["provenance"], "visual": "checked",
                "visual_checked_url": final_image}
        elif final_image:
            # 新規ゲート以前から表示データにある画像。目視済みとは主張しない。
            card_state[cid]["image_policy"] = "existing_grandfathered"
        elif cands:
            card_state[cid]["image_policy"] = "candidate_only_visual_check_pending"
        else:
            card_state[cid]["image_policy"] = "missing"
        if final_image and not needs_check:
            resolved.append(pipe.queue_key("image", low, cid, "image"))
        else:
            top = cands[0] if cands else None
            pending.append({
                "kind": "image", "code": low, "entity_id": cid, "field": "image",
                "status": "waiting",
                "reason": ("image_unverified" if gate.get("unverified")
                           else "image_visual_check_pending" if top
                           else "image_missing"),
                "source": (top or {}).get("source"),
                "detail": {"number": number,
                           "candidate_url": (top or {}).get("url"),
                           "candidate_source": (top or {}).get("source"),
                           "candidate_kind": (top or {}).get("kind"),
                           "provenance": (top or {}).get("provenance"),
                           "visual_checked": False,
                           "existing_image_kept": bool(final_image)}})
        if rec.get("rarity"):
            resolved.append(pipe.queue_key("card", low, cid, "rarity"))
        else:
            pending.append({
                "kind": "card", "code": low, "entity_id": cid, "field": "rarity",
                "status": "waiting", "reason": "rarity_missing",
                "source": None, "detail": {"number": number}})
    for r in rejected:
        if r.get("reason") in ("no_two_source_consensus", "source_conflict"):
            pending.append({
                "kind": "consensus", "code": low,
                "entity_id": card_id(code, r["number"]), "field": "card",
                "status": "waiting", "reason": r["reason"], "source": None,
                "detail": {"number": r["number"], "sources": r.get("sources") or []}})
    for a in alerts:  # 番号違い・隔離矛盾は短期再試行せず要手動確認に残す
        if a["type"] == "existing_record_conflict":
            pending.append({
                "kind": "manual", "code": low, "entity_id": a["id"],
                "field": "card", "status": "manual", "reason": a["type"],
                "source": None, "detail": {"conflicts": a["conflicts"]}})
        else:
            pending.append({
                "kind": "manual", "code": low, "entity_id": a["new_id"],
                "field": "number", "status": "manual", "reason": a["type"],
                "source": None, "detail": {"old_id": a["old_id"]}})

    # 商品（BOX / パック）。箱定価は推測しない。
    # 実データ確認（2026-12-17）: master["sets"] 300件はデッキ／セット商品
    # （category="set"、BOX名との重なり0件）で拡張パック一覧ではない。
    # 拡張パックは boxes+packs が一覧の実体であり、sets へ足すと台帳に
    # 同名の別商品が二重に生まれるため、意図的に触らない。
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
            "alerts": alerts, "quarantined": quarantined,
            "id_mappings": id_mappings,
            "pending_upserts": pending, "pending_resolves": resolved,
            # 名前／レアリティ修正のみの回も実データ変更である。
            "data_changed": bool(added or filled or corrections),
            "set_listing": {"represented_as": "box+pack",
                            "master_sets_touched": False}}


# ---------------------------------------------------------------------------
# イベント駆動の本体
# ---------------------------------------------------------------------------

def _default_state() -> dict:
    return {"official_links": {}, "official_product_count": None,
            "official_products": [], "official_series_url": None,
            "official_series_text": None, "official_series_urls": [],
            "official_series_count": None,
            "sets": {}, "ignored_codes": [], "pending": {},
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
    # 公式コードとマスター接頭辞が一致しない実在例だけを明示対応する。
    # M1 は m1l/m1s の両方がある場合に限り既知とし、片方欠けを隠さない。
    for code, prefixes in OFFICIAL_CODE_MASTER_PREFIXES.items():
        if all(prefix in codes for prefix in prefixes):
            codes.add(code)
    return codes | set(state["sets"]) | set(state["ignored_codes"])


def _due_queue_triggers(state: dict, t: dt.datetime) -> dict[str, str]:
    """既知・未完了セットの期限到来キューだけを retry_due にする。"""
    triggers = {}
    for item in pipe.queue_due(state["pending"], t):
        code = item.get("code")
        info = state["sets"].get(code)
        if not info or _set_complete(info) or code in triggers:
            continue
        retry = _parse_iso(info.get("retry_after"))
        if not retry or retry <= t:
            triggers[code] = "retry_due"
    return triggers


def _official_source_result(t, status, url, *, records=None, error=None,
                            metadata=None) -> dict:
    return {**pipe.source_summary(pipe.source_result(
        "official", "official", status, url=url, fetched_at=t,
        records=records or [], error=error, metadata=metadata or {})),
        "code": None}


def _fetch_official_latest(http, state: dict, known_product_count, t) -> dict:
    """索引＋先頭シリーズだけを読む。失敗は例外でなく degraded 材料で返す。

    次シリーズは、索引先頭が過去に観測したシリーズURL集合に無いURLへ
    変わった場合だけと認める。その場合だけ前シリーズの商品行数を比較
    基準から外す（新シリーズ初日は商品が少ないのが正常）。先頭が既見の
    旧シリーズへ戻る、索引／商品が0件・急減、パース例外は安全異常。
    取得失敗も degraded 対象にする: 期限キューは公式一覧と独立した
    既知セットの別源観測であり、公式依存の発表・基準・節目・棚卸しを
    止めれば、公式障害中に未充足だけを埋めても新規誤登録は生じない。
    """
    out = {"ok": False, "status": None, "error": None, "links": {},
           "products": [], "product_count": None, "code_count": None,
           "series": None, "series_links": [], "new_series": False,
           "effective_known_product_count": known_product_count,
           "source_results": []}
    url = OFFICIAL_INDEX_URL
    try:
        index_page = http.get_text(url)
        series_links = parse_regulation_index(index_page)
        out["series_links"] = series_links
        anomaly = _count_anomaly(len(series_links),
                                 state.get("official_series_count"),
                                 "official regulation index", "series")
        if anomaly:
            out.update(status="skipped_safety", error=anomaly)
            out["source_results"].append(_official_source_result(
                t, "parse_error", url, records=series_links, error=anomaly,
                metadata={"stage": "regulation_index"}))
            return out
        latest = series_links[0]
        out["series"] = latest
        prior_url = state.get("official_series_url")
        seen_urls = list(state.get("official_series_urls") or [])
        if prior_url and latest["url"] != prior_url:
            if latest["url"] in seen_urls:
                error = ("official latest series moved to a previously seen "
                         f"series: {prior_url} -> {latest['url']}")
                out.update(status="skipped_safety", error=error)
                out["source_results"].append(_official_source_result(
                    t, "safety_error", url, records=series_links, error=error,
                    metadata={"stage": "regulation_index"}))
                return out
            out["new_series"] = True
            out["effective_known_product_count"] = None
        url = latest["url"]
        parsed = parse_official_series(http.get_text(url), url)
    except (SourceError, SourceUnavailable) as e:
        out.update(status="skipped_fetch_failure", error=str(e))
        out["source_results"].append(_official_source_result(
            t, "unavailable" if isinstance(e, SourceUnavailable) else "fetch_error",
            url, error=str(e), metadata={"stage": "regulation"}))
        return out
    except Exception as e:  # パース不能を「変化なし」にしない
        error = f"official regulation parse failure: {type(e).__name__}: {e}"
        out.update(status="skipped_safety", error=error)
        out["source_results"].append(_official_source_result(
            t, "parse_error", url, error=error,
            metadata={"stage": "regulation"}))
        return out
    out.update(links=parsed["links"], products=parsed["products"],
               product_count=parsed["product_count"],
               code_count=parsed["code_count"])
    anomaly = product_count_anomaly(
        parsed["product_count"], out["effective_known_product_count"])
    out["source_results"].append(_official_source_result(
        t, "parse_error" if anomaly else "ok", url,
        records=parsed["products"], error=anomaly,
        metadata={"stage": "latest_series",
                  "series_url": out["series"]["url"],
                  "series_count": len(out["series_links"]),
                  "code_count": parsed["code_count"],
                  "product_count_definition": OFFICIAL_PRODUCT_COUNT_DEFINITION,
                  "new_series": out["new_series"]}))
    if anomaly:
        out.update(status="skipped_safety", error=anomaly)
        return out
    out["ok"] = True
    return out


def _set_official_baseline(state: dict, official: dict) -> bool:
    """正常に読めた最新シリーズだけを次回基準にする。変更有無を返す。"""
    values = {
        "official_links": copy.deepcopy(official["links"]),
        "official_products": copy.deepcopy(official["products"]),
        "official_product_count": official["product_count"],
        "official_series_url": official["series"]["url"],
        "official_series_text": official["series"]["text"],
        "official_series_urls": [x["url"] for x in official["series_links"]],
        "official_series_count": len(official["series_links"]),
    }
    changed = any(state.get(k) != v for k, v in values.items())
    state.update(values)
    return changed


def _set_complete(info: dict) -> bool:
    return info.get("status") == "complete"


def _source_attempt(t, source, kind, url, fn):
    """1源の取得を SourceResult に閉じ込める。404=unavailable、
    timeout/5xx/429 等=fetch_error、200で0件・構造異常=parse_error、
    スキーマ／矛盾等の安全異常=safety_error（呼び出し側で全体見送り）。"""
    try:
        src = fn()
    except SourceUnavailable as e:
        return pipe.source_result(source, kind, "unavailable", url=url,
                                  fetched_at=t, error=str(e))
    except SourceParseError as e:
        return pipe.source_result(source, kind, "parse_error", url=url,
                                  fetched_at=t, error=str(e))
    except SafetyError as e:
        return pipe.source_result(source, kind, "safety_error", url=url,
                                  fetched_at=t, error=str(e))
    except SourceError as e:
        return pipe.source_result(source, kind, "fetch_error", url=url,
                                  fetched_at=t, error=str(e))
    if src is None:
        return pipe.source_result(source, kind, "unavailable", url=url,
                                  fetched_at=t, error="not listed")
    if not src.get("cards"):
        return pipe.source_result(source, kind, "parse_error", url=src.get("url") or url,
                                  fetched_at=t, error="200 but 0 cards")
    return pipe.source_result(
        source, kind, "ok", url=src.get("url") or url, fetched_at=t,
        records=src["cards"], official_total=src.get("official_total"),
        metadata=src.get("metadata") or {})


def _observe(http, info: dict, t=None, carddex_budget=None) -> list[dict]:
    """対象弾だけの重い観測を源別 SourceResult で返す（失敗分離）。

    公式検知はレギュレーション索引＋最新シリーズ側の経路。ここは CardDex / TCGdex / Cardstop /
    登録 source_urls を互いに止めずに観測する。"""
    t = _now(t)
    code = info["code"]
    results = [
        _source_attempt(t, "carddex", "structured",
                        f"{CARDDEX_BASE}/sets?catalog=ja",
                        lambda: fetch_carddex(http, info, carddex_budget)),
        _source_attempt(t, "tcgdex", "structured",
                        f"{TCGDEX_BASE}/sets/{code}",
                        lambda: fetch_tcgdex(http, code)),
        _source_attempt(t, "cardstop", "unofficial",
                        CARDSTOP_URL.format(code=code.lower()),
                        lambda: fetch_cardlist(
                            http, "cardstop",
                            CARDSTOP_URL.format(code=code.lower()))),
    ]
    for name, url in (info.get("source_urls") or {}).items():
        results.append(_source_attempt(
            t, name, "unofficial", url,
            lambda name=name, url=url: fetch_cardlist(http, name, url)))
    return results


def _next_observation(info: dict, t: dt.datetime) -> str:
    """未掲載・画像欠け等は短時間で叩かず次の節目へ。節目が無ければ30日後。"""
    future = sorted(_parse_iso(e["at"]) for e in info.get("events") or []
                    if not e.get("done_at") and _parse_iso(e.get("at"))
                    and _parse_iso(e["at"]) > t)
    return _iso(future[0] if future else t + dt.timedelta(days=INVENTORY_DAYS))


def _queue_put(state, item, t, next_retry_at):
    queue = state.setdefault("pending", {})
    key = pipe.queue_key(item["kind"], item["code"], item["entity_id"],
                         item["field"])
    attempts = int((queue.get(key) or {}).get("attempts") or 0) + 1
    if callable(next_retry_at):
        next_retry_at = next_retry_at(attempts)
    return pipe.queue_upsert(queue, {**item, "next_retry_at": next_retry_at}, t)


def _record_source_pending(state, info, results, t):
    """源別失敗／未掲載をキューへ、成功源は解決する。"""
    low = info["code"].lower()
    for r in results:
        key = pipe.queue_key("source", low, r["source"], "cards")
        if r["status"] == "ok":
            pipe.queue_resolve(state.setdefault("pending", {}), key)
            continue
        if r["status"] == "safety_error":
            continue  # 安全異常はキューに握り潰さずタイトル見送りへ
        # 一時失敗だけ 6h->24h->72h。未掲載／構造変化は次の節目まで待つ。
        when = (lambda n: pipe.retry_at(t, attempts=n)) \
            if r["status"] == "fetch_error" else _next_observation(info, t)
        _queue_put(state, {
            "kind": "source", "code": low, "entity_id": r["source"],
            "field": "cards",
            "status": "retry" if r["status"] != "unavailable" else "waiting",
            "reason": r["status"], "source": r["source"],
            "detail": {"error": str(r.get("error") or "")[:200]}}, t, when)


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
             "official_product_count_definition": OFFICIAL_PRODUCT_COUNT_DEFINITION,
             "official_code_count": None, "official_products": [],
             "official_series": None, "official_series_count": None,
             "official_new_series": False, "degraded": False,
             "degraded_reason": None,
             "known_product_count": known_product_count,
             "pending_milestones": [], "alerts": [], "quarantined": [],
             "id_mappings": [],
             "planned_changes": {}, "events": [], "source_results": [],
             "pending_summary": pipe.pending_summary({}),
             "corrections": [], "data_changed": False,
             "carddex_usage": None}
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
    state.setdefault("pending", {})
    snapshot = copy.deepcopy(state)  # 失敗時に途中状態を書かないための原点
    _usage = state.get("carddex_usage") or {}
    _today_utc = t.astimezone(dt.timezone.utc).date().isoformat()
    carddex_budget = CardDexBudget(
        used_today=(_usage.get("requests")
                    if _usage.get("date_utc") == _today_utc
                    and isinstance(_usage.get("requests"), int) else 0),
        date_utc=_today_utc)
    audit["carddex_usage"] = carddex_budget.usage()
    observed = {}  # code -> SourceResult 一覧（失敗時もキュー材料だけ残す）
    audit["pending_summary"] = pipe.pending_summary(state["pending"], t)
    state_dirty = False
    audit["pending_milestones"] = _pending_milestones(state, t)
    if known_product_count is None:
        known_product_count = state.get("official_product_count")
        if known_product_count is None and state.get("official_links"):
            known_product_count = len(state["official_links"])
    audit["known_product_count"] = known_product_count

    # --- 軽い公式差分確認（索引＋最新シリーズのみ） -------------------
    official = _fetch_official_latest(http, state, known_product_count, t)
    links = official["links"] if official["ok"] else {}
    audit["official_product_count"] = official["product_count"]
    audit["official_code_count"] = official["code_count"]
    audit["official_products"] = copy.deepcopy(official["products"])
    audit["official_series"] = copy.deepcopy(official["series"])
    audit["official_series_count"] = len(official["series_links"]) or None
    audit["official_new_series"] = official["new_series"]
    audit["known_product_count"] = official["effective_known_product_count"]
    audit["source_results"].extend(official["source_results"])
    degraded = not official["ok"]
    official_status = official["status"]
    if degraded:
        audit["status"] = official_status
        audit["degraded"] = True
        audit["degraded_reason"] = official["error"]
        audit["errors"].append(str(official["error"]) + "; keeping official baseline")
        # 公式障害中は既知セットの期限キューだけ。新規発表・商品登録・
        # 節目・棚卸しは作らず、公式基準も後段で更新しない。
        triggers = _due_queue_triggers(state, t)
    else:
        known = _known_codes(master, state)
        triggers: dict[str, str] = {}
        for code, link in links.items():
            if code not in known:
                triggers[code] = "announcement"
            elif code in state["sets"] and not _set_complete(state["sets"][code]) \
                    and state["official_links"].get(code) not in (None, link):
                triggers[code] = "official_link_changed"

        # --- 節目と低頻度棚卸し ------------------------------------------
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
        for code, why in _due_queue_triggers(state, t).items():
            triggers.setdefault(code, why)

    if not triggers:
        if degraded:
            return  # 期限キューも無い。公式基準・状態は書かない
        # 変化なし: 重い取得なし。正常に読めた公式基準だけ、変わった
        # 場合に限り保存する（初回移行・既知商品の表示変更を含む）。
        if _set_official_baseline(state, official):
            state_dirty = True
        if state_dirty and not dry_run:
            _write_state(state_path, whole_state, state, audit)
        return

    audit["trigger"] = triggers
    for code, why in sorted(triggers.items()):
        if why.startswith("milestone:"):
            audit["events"].extend(
                pipe.make_event("milestone", code, due_at=t, milestone=k)
                for k in why.split(":", 1)[1].split(","))
        else:
            audit["events"].append(pipe.make_event(why, code, due_at=t))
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
            results = _observe(http, info, t, carddex_budget)
            observed[code] = results
            audit["source_results"].extend(
                {**pipe.source_summary(r), "code": code} for r in results)
            unsafe = [r for r in results if r["status"] == "safety_error"]
            if unsafe:  # 急減・重複矛盾等の安全弁は源分離で緩めない
                raise SafetyError("; ".join(str(r["error"]) for r in unsafe))
            sources = [{"source": r["source"], "kind": r["kind"],
                        "cards": r["records"], "url": r["url"],
                        "official_total": r["official_total"],
                        "metadata": r["metadata"]}
                       for r in results if r["status"] == "ok"]
            if not sources and any(r["status"] == "fetch_error" for r in results):
                raise SourceError("; ".join(
                    str(r["error"]) for r in results
                    if r["status"] == "fetch_error"))
            _record_source_pending(state, info, results, t)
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
            audit["quarantined"] += plan.get("quarantined") or []
            audit["planned_changes"].setdefault("quarantined", []).extend(
                plan.get("quarantined") or [])
            audit["id_mappings"] += plan.get("id_mappings") or []
            audit["corrections"] += plan.get("corrections") or []
            audit["planned_changes"].setdefault("corrections", []).extend(
                plan.get("corrections") or [])
            for key in plan.get("pending_resolves") or []:
                pipe.queue_resolve(state["pending"], key)
            for item in plan.get("pending_upserts") or []:
                _queue_put(state, item, t,
                           None if item["status"] == "manual"
                           else _next_observation(info, t))
            if plan["accepted"]:
                pipe.queue_resolve(state["pending"], pipe.queue_key(
                    "card_list", code, code, "cards"))
            else:  # カードリスト未掲載／合意なし。節目は完了にしない
                _queue_put(state, {
                    "kind": "card_list", "code": code, "entity_id": code,
                    "field": "cards", "status": "waiting",
                    "reason": "card_list_unavailable" if not sources
                    else "no_accepted_cards", "source": None,
                    "detail": {"sources": [r["status"] for r in results]}},
                    t, _next_observation(info, t))
            audit["sets"][code] = {"accepted": plan["accepted"],
                                   "sources": plan["source_counts"]}
            # provisional -> confirmed の昇格を含め、カード状態を更新する。
            for cid, cs in plan["card_state"].items():
                old = info["cards"].get(cid) or {}
                if old.get("status") == "confirmed" and cs["status"] != "confirmed":
                    merged = dict(old)  # 確定は下げないが画像候補は最新にする
                    for k in ("image_candidate", "image_candidates",
                              "image_policy"):
                        if k in cs:
                            merged[k] = cs[k]
                    info["cards"][cid] = merged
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
            if plan["accepted"]:
                info["retry_after"] = None
                if not degraded:  # 公式障害中のキュー処理で節目を消費しない
                    for e in info.get("events") or []:
                        if not e.get("done_at") and _parse_iso(e["at"]) <= t:
                            e["done_at"] = _iso(t)
            else:
                # 未掲載のまま節目を消費しない。次の節目（無ければ棚卸し
                # 間隔）まで短間隔で叩き直さないよう retry_after を置く。
                info["retry_after"] = _next_observation(info, t)
            # 全節目が終わり、暫定も欠けも無ければ完了。以後は観測しない。
            if info.get("events") and all(e.get("done_at") for e in info["events"]) \
                    and info["cards"] and not plan["rejected"] \
                    and not any(i.get("code") == code and i.get("kind") != "source"
                                for i in state["pending"].values()) \
                    and all(c["status"] == "confirmed"
                            for c in info["cards"].values()):
                info["status"] = "complete"
            elif info["cards"]:
                info["status"] = "ingesting"
            state_dirty = True
    except (SourceError, SourceUnavailable, SafetyError) as e:
        # その回のポケカ変更を丸ごと見送る。master / images は書かない。
        card_status = ("skipped_safety" if isinstance(e, SafetyError)
                       else "skipped_fetch_failure")
        # degraded でも成功扱いに戻さない。公式／カードのどちらか一方でも
        # 安全異常なら skipped_safety を優先し、理由は両方 errors に残す。
        audit["status"] = ("skipped_safety" if "skipped_safety" in
                           (official_status, card_status) else card_status)
        audit["errors"].append(str(e))
        audit["added"], audit["filled"], audit["corrections"] = [], [], []
        audit["products"] = []
        audit["data_changed"] = False
        audit["planned_changes"] = {"applied": False}
        # スナップショットへ戻す: 残してよいのはキュー・再試行・監査だけ。
        # 途中まで進んだカード状態／節目／源件数／棚卸し時刻は書かない。
        state = copy.deepcopy(snapshot)
        if carddex_budget.run_requests:  # 実際に叩いた分は見送りでも数える
            state["carddex_usage"] = carddex_budget.usage()
        audit["carddex_usage"] = carddex_budget.usage()
        for code, results in observed.items():
            if code in state["sets"]:
                _record_source_pending(state, state["sets"][code], results, t)
        for code in triggers:
            if code in state["sets"]:
                state["sets"][code]["retry_after"] = _iso(
                    t + dt.timedelta(hours=RETRY_AFTER_HOURS))
        audit["pending_summary"] = pipe.pending_summary(state["pending"], t)
        if not dry_run:
            _write_state(state_path, whole_state, state, audit)
        return

    if carddex_budget.run_requests:
        state["carddex_usage"] = carddex_budget.usage()
        state_dirty = True
    audit["carddex_usage"] = carddex_budget.usage()
    if not degraded and _set_official_baseline(state, official):
        state_dirty = True
    audit["planned_changes"].update({
        "applied": not dry_run, "added_ids": list(audit["added"]),
        "existing_record_changes": list(audit["filled"]),
        "products": copy.deepcopy(audit["products"]),
        "id_mappings": copy.deepcopy(audit["id_mappings"])})
    audit["pending_milestones"] = _pending_milestones(state, t) if not dry_run else audit["pending_milestones"]
    audit["pending_summary"] = pipe.pending_summary(state["pending"], t)
    changed = bool(audit["added"] or audit["filled"] or audit["corrections"])
    audit["planned_changes"]["data_changed"] = changed
    audit["data_changed"] = changed and not dry_run  # 実反映した差分だけ
    audit["status"] = official_status if degraded else (
        "dry_run" if dry_run else
        ("updated" if changed else "observed_no_change"))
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
                              "official_product_count", "official_code_count",
                              "official_products", "official_series",
                              "official_series_count", "official_new_series",
                              "degraded", "degraded_reason",
                              "known_product_count",
                              "pending_milestones", "alerts", "id_mappings",
                              "events", "source_results", "pending_summary",
                              "corrections", "data_changed",
                              "carddex_usage")}]
    whole = {**whole, "pokemon": state}
    atomic_write_json(path, whole, compact=False)


def index_fingerprint(links: dict) -> str:
    """差分確認用の安定ハッシュ（テスト・監査用）。"""
    return hashlib.sha256(json.dumps(
        links, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


if __name__ == "__main__":
    print(json.dumps(run_pokemon(), ensure_ascii=False, indent=1))
