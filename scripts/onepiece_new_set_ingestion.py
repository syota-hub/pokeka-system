#!/usr/bin/env python3
"""ワンピースカード最新弾の無人・イベント駆動取り込み。

観測方式（ユーザー決定 2026-12-16。20 分おきの重い巡回はしない）:
- 既存 watch（20 分おき）から呼ばれるたびに行うのは、公式商品一覧
  https://www.onepiece-cardgame.com/products/ 1 ページの軽い差分確認だけ。
  商品コード【OP-19】等・発売日・収録カード（カードリスト）リンクの有無を
  状態ファイルと比べ、変化が無く予定イベントも無ければここで終わる
  （カードリストも画像も一切取得しない。状態ファイルも書き換えない）。
- 発表を検知したら商品と発売日を状態へ登録し、発売日基準の節目
  （-14/-7/-2/-1 日、発売日、+1/+3/+7/+14/+30 日）に自動再観測する。
  カードリスト公開・パラレル/SP の後追い追加・画像の後日補完は節目で拾う。
- 取り込みが起動するのは「商品一覧の変化」「節目の到来」
  「低頻度棚卸し（7 日おき、カードリスト一覧＋プロモ/限定/ファミリーの
  3 バケットのみ）」のいずれかの時だけで、対象はその弾（と一覧で見つかった
  未知シリーズ）に限定する。全シリーズの全件取得は決してしない。

正本と ID 規則（既存 onepiece/build_master.py と実データ 5,274 件で確認済み）:
- カード情報は公式カードリスト https://www.onepiece-cardgame.com/cardlist/
  （シリーズ別は ?series=<series_id>。2026-12-02 構築時に全 64 シリーズで実測）。
  公式行 ID（モーダル ID）が版の識別子: 接尾辞なし=通常版、_pN=別絵柄版、
  _rN=再録行。_pN のうちレアリティ「SPカード」が sp、それ以外が parallel。
- 初出通常版 id は型番小文字化のみ（op01-001、p-001）。別版は
  {型番}~{収録先コード}~{版種別}~{版固有キー}
  （op06-101~op07~sp~art-a、op01-001~prb01~standard~reprint-a）。
  版固有キーは art-a…／reprint-a… を状態ファイルの行対応表に固定記録し、
  再実行で振り直さない。
- スーパーパラレル／金パラレル等は公式リストで通常パラレルと区別できない。
  複数ソースで一意に確認できる検証済み経路が無いため、本モジュールは
  それらのレコードを推測で作らない（variant は standard/parallel/sp のみ）。
  価格側の誤着地防止は既存 fetch_onepiece_prices.py のガードが担う
  （スーパー/金/レッド/漫画系の item は通常パラレルに付けない）。
- 画像は公式シリーズページの応答内に実在した data-src/src URL だけを、
  クエリも含めそのまま使う（相対 URL の解決のみ。公式/Limitless とも
  URL パターン生成は新弾採用経路に無い）。行ID・型番・名前が照合でき、
  HEAD で実在確認できたものだけを書く。Limitless は応答実在 URL を
  取れるアダプタが無い現状では補完源として unavailable と記録するだけで、
  件数やパターンから版・画像を推測しない。既存画像は消さない。
  確認できない画像は未充足キューへ残す。価格なし固定 ¥10 はアプリ側仕様であり、
  ここでは価格ファイルに一切触れない。

明示パイプライン（ingest_pipeline.py の共通契約）:
  発表イベント -> 源別取得 -> 正規化 -> 公式行ID照合 -> 信頼度/出典
  （カード・画像とも公式=confirmed） -> 安全弁 -> 反映 -> 未充足キュー。
  結果には events / source_results（本文なし要約）/ pending_summary を含める。
  未掲載・取得失敗・画像欠けは next_retry_at 付きキューにし、未掲載の節目は
  完了にしない。失敗時は開始時スナップショット＋監査/キューだけを書き、
  master 未反映の行対応・シリーズ・商品を残さない。dry_run は一切書かない。

安全弁:
- 取得失敗（fetch_error と分類）・一覧からの既知シリーズ消失・既知行の消失（急減）・ID 衝突・
  重複行・スキーマ異常・未知のコード無しシリーズがあれば、ワンピースの
  変更を丸ごと見送る（マスター無変更。理由は状態の監査ログに残す）。
- 既存レコードは上書きしない。例外は image が null の行への実在確認済み
  画像の補完だけ（手修正の意図しない上書きを避ける）。
- 原子的書き込み（tmp→replace）、冪等、ユーザー通知なし。
- 例外はタイトル単位で監査結果 dict として返す（呼び出し側の他タイトルを
  止めない）。

親（fetch_announcements.py）からの呼び出し:
    from onepiece_new_set_ingestion import run_onepiece
    result = run_onepiece()          # dict。例外は投げない

http 注入（テスト用）: http(url, method="GET") -> (status:int, body:str)
"""
import copy
import html as html_mod
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import ingest_pipeline as P

JST = timezone(timedelta(hours=9))
PKG_ROOT = Path(__file__).resolve().parent.parent

PRODUCTS_URL = "https://www.onepiece-cardgame.com/products/"
CARDLIST_URL = "https://www.onepiece-cardgame.com/cardlist/"
# 公式ホストへ直接つながらない環境向けの実測済みフォールバック
# （2026-12-02 構築時、VM から公式直接接続が切断され r.jina.ai 経由で全64件取得）。
JINA_PREFIX = "https://r.jina.ai/"
UA = "pokeka-asset-bot/1.2 (+personal use; event-driven new-set check)"

BUCKET_CODES = {"PROMO", "LIMITED", "FAMILY"}
BUCKET_BY_NAME = {
    "プロモーションカード": "PROMO",
    "限定商品収録カード": "LIMITED",
    "ファミリーデッキセット": "FAMILY",
}
# 発売日基準の節目（日数オフセット）。カードリストは発売の 1〜2 週間前に
# 出ることが多く（実測: ST-37/38 は発売 2026-12-19 に対し 12-11 に収録カード
# 公開）、パラレル/SP・画像・価格は発売前後〜数週間で揃っていく。
MILESTONE_OFFSETS = (-14, -7, -2, -1, 0, 1, 3, 7, 14, 30)
INVENTORY_INTERVAL_DAYS = 7   # 取りこぼし防止の低頻度棚卸し（主方式ではない）
AUDIT_KEEP = 60


def product_count_anomaly(current, known):
    if current == 0:
        return "products_page_no_coded_products"
    if isinstance(known, int) and known >= 4 and current * 2 <= known:
        return f"official_product_count_dropped:{known}->{current}"
    return None

CODE_RE = re.compile(r"【([A-Z]{2,4})-(\d{2,3})】")
NUMBER_RE = re.compile(r"^([A-Z]{2,4}\d{2,3}-\d{3}|P-\d{3})$")
ROWID_RE = re.compile(r"^(.*?)(?:_([pr])(\d+))?$")
SERIES_LINK_RE = re.compile(r"cardlist/\?series=(\d{6})")
REQUIRED_SINGLE_FIELDS = {
    "id", "name", "set", "number", "rarity", "image", "jan", "title",
    "category", "traits", "text", "card_key", "variant", "printing",
}
VARIANTS = {"standard", "parallel", "sp"}


class IngestionAbort(Exception):
    """ワンピース変更を丸ごと見送る安全異常。理由文字列を監査ログへ残す。"""

    error_kind = "safety_error"


class FetchFailure(IngestionAbort):
    """一時的な取得失敗。安全異常と分け、キューで再試行時刻を管理する。"""

    error_kind = "fetch_error"

    def __init__(self, reason, url=None, status=None):
        super().__init__(reason)
        self.url, self.status = url, status


# ---------------------------------------------------------------- HTTP

class DefaultHttp:
    """GitHub Actions 上で使う既定 HTTP。間隔を空け、公式 GET が直接
    つながらない場合だけ実測済みの r.jina.ai 経由に一度だけ落とす。"""

    def __init__(self):
        self._last = 0.0

    def _throttle(self, method):
        gap = 1.0 if method == "GET" else 0.2
        wait = self._last + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self._last = time.monotonic()

    def _request(self, url, method, headers):
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                body = r.read().decode("utf-8", errors="replace") \
                    if method == "GET" else ""
                return r.status, body
        except urllib.error.HTTPError as e:
            return e.code, ""

    def __call__(self, url, method="GET"):
        self._throttle(method)
        headers = {"User-Agent": UA, "Accept-Language": "ja,en;q=0.5"}
        try:
            status, body = self._request(url, method, headers)
        except Exception:
            status, body = 0, ""
        if method == "GET" and status != 200 and "onepiece-cardgame.com" in url:
            # 直接接続が切れる環境向け。robots.txt は 404（制限宣言なし、
            # 2026-12-02 調査）。再試行はこの 1 回だけ。
            self._throttle(method)
            try:
                status, body = self._request(
                    JINA_PREFIX + url, method,
                    {**headers, "x-respond-with": "html"})
            except Exception:
                status, body = 0, ""
        return status, body


class _TrackedHttp:
    def __init__(self, http):
        self.http = http
        self.fetched = []
        self.rate_limited = False

    def get(self, url):
        self.fetched.append(url)
        status, body = self.http(url, method="GET")
        if status != 200 or not body:
            raise FetchFailure(f"fetch_failed:{url}:status={status}",
                               url=url, status=status)
        return body

    def head_status(self, url):
        if self.rate_limited:
            return 429
        self.fetched.append("HEAD " + url)
        try:
            status, _ = self.http(url, method="HEAD")
        except Exception:
            return 0
        if status == 429:
            self.rate_limited = True   # 画像確認はこの実行では打ち切る
        return status

    def head_ok(self, url):
        return self.head_status(url) == 200


# ---------------------------------------------------------------- 共通

def clean(s):
    if s is None:
        return None
    s = html_mod.unescape(s)
    s = re.sub(r"<br[^>]*>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _letter(i):
    s = ""
    i += 1
    while i > 0:
        i, r = divmod(i - 1, 26)
        s = chr(97 + r) + s
    return s


def _row_sort_key(rid):
    m = ROWID_RE.match(rid)
    base, sk, sn = m.group(1), m.group(2), m.group(3)
    return (base, {None: 0, "p": 1, "r": 2}[sk], int(sn) if sn else 0)


def _home_code(number):
    return "PROMO" if number.startswith("P-") else number.split("-")[0]


def _milestone_label(offset):
    return "release" if offset == 0 else f"release{offset:+d}d"


def _atomic_write_json(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(path)


def _parse_now(now):
    if now is None:
        return datetime.now(JST)
    if isinstance(now, str):
        now = datetime.fromisoformat(now)
    if isinstance(now, date) and not isinstance(now, datetime):
        now = datetime(now.year, now.month, now.day, tzinfo=JST)
    if now.tzinfo is None:
        now = now.replace(tzinfo=JST)
    return now.astimezone(JST)


# ---------------------------------------------------------------- パーサ

_PRODUCT_TYPE_WORDS = (
    "プレミアムエクストラブースター", "プレミアムブースター",
    "エクストラブースター", "ブースターパック", "アルティメットデッキ",
    "スタートデッキEX", "スタートデッキ", "ファミリーデッキ",
)


def _product_name(text, code_match_end):
    head = text[:code_match_end]
    starts = [head.rfind(w) for w in _PRODUCT_TYPE_WORDS]
    start = min([s for s in starts if s >= 0], default=0)  # プレミアムエクストラ…の先頭を落とさない
    return re.sub(r"\s+", " ", head[start:]).strip()


def parse_products(page):
    """公式商品一覧からコード付きカード商品だけを抜く。

    戻り値 {CODE: {name, release(ISO|None), list_price, series_id|None}}
    スリーブ等のコード無し商品は差分判定にも入れない（無関係な変化で
    重い取得を起動しないため）。収録カードリンク（cardlist/?series=）は
    直前のコード付き商品に結び付ける。
    """
    products = {}
    order = []
    for a in re.finditer(r"<a\b[^>]*>(.*?)</a>", page, re.S | re.I):
        block = a.group(0)
        text = re.sub(r"\s+", " ", clean(a.group(1)) or "")
        series_m = SERIES_LINK_RE.search(block)
        code_m = CODE_RE.search(text)
        if code_m:
            code = code_m.group(1) + code_m.group(2)
            date_m = re.search(r"発売日\s*(\d{4})\.(\d{1,2})\.(\d{1,2})", text)
            price_m = re.search(r"([\d,]+)\s*円", text)
            entry = {
                "name": _product_name(text, code_m.end()),
                "release": (f"{date_m.group(1)}-{int(date_m.group(2)):02d}-"
                            f"{int(date_m.group(3)):02d}") if date_m else None,
                "list_price": int(price_m.group(1).replace(",", ""))
                if price_m else None,
                "series_id": series_m.group(1) if series_m else None,
            }
            if code not in products:
                products[code] = entry
            else:   # 同一商品の複数アンカーは欠けだけ埋める
                for k, v in entry.items():
                    if products[code].get(k) in (None, "") and v not in (None, ""):
                        products[code][k] = v
            if not order or order[-1] != code:
                order.append(code)
        elif series_m and order:
            # 「収録カード」リンク単体のアンカー
            products[order[-1]]["series_id"] = series_m.group(1)
    if products:
        return products
    # フォールバック: アンカー構造が想定と違う場合、本文テキストから
    # コードごとに近傍の発売日・価格だけを拾う（series_id は一覧側で解決）。
    text = re.sub(r"\s+", " ", clean(page) or "")
    for m in CODE_RE.finditer(text):
        code = m.group(1) + m.group(2)
        if code in products:
            continue
        window = text[m.end():m.end() + 160]
        date_m = re.search(r"発売日\s*(\d{4})\.(\d{1,2})\.(\d{1,2})", window)
        price_m = re.search(r"([\d,]+)\s*円", window)
        products[code] = {
            "name": _product_name(text[max(0, m.start() - 120):m.end()],
                                  min(120, m.start()) + (m.end() - m.start())),
            "release": (f"{date_m.group(1)}-{int(date_m.group(2)):02d}-"
                        f"{int(date_m.group(3)):02d}") if date_m else None,
            "list_price": int(price_m.group(1).replace(",", ""))
            if price_m else None,
            "series_id": None}
    return products


def parse_series_index(page):
    """カードリストのシリーズ選択肢 {series_id: {name, code}}。"""
    out = {}
    for m in re.finditer(r'<option value="(\d{6})"[^>]*>(.*?)</option>',
                         page, re.S):
        sid, raw = m.group(1), m.group(2)
        name = re.sub(r"\s+", " ", clean(raw) or "").strip()
        code_m = CODE_RE.search(name)
        if code_m:
            code = code_m.group(1) + code_m.group(2)
        elif name in BUCKET_BY_NAME:
            code = BUCKET_BY_NAME[name]
        else:
            code = None
        out[sid] = {"name": name, "code": code}
    return out


def parse_series_page(page, page_url=CARDLIST_URL):
    """公式シリーズページの行（onepiece/build_master.py の実測パーサと同一）。

    画像 URL は応答内の data-src（無ければ src）をクエリ込みでそのまま
    保持する。相対 URL はページ URL 基準で解決するだけで、行ID等から
    パターン生成はしない。
    """
    parts = re.split(r'(?=<dl class="modalCol" id=")', page)
    rows = []
    for b in parts:
        m = re.match(r'<dl class="modalCol" id="([^"]+)">', b)
        if not m:
            continue
        seg = b[:b.find("cardFaqWrap")] if "cardFaqWrap" in b else b[:7000]
        info = re.search(
            r'infoCol">\s*<span>([^<]*)</span>\s*\|\s*<span>([^<]*)</span>'
            r'\s*\|\s*<span>([^<]*)</span>', seg)
        name = re.search(r'cardName">([^<]*)</div>', seg)
        img_tag = re.search(r'frontCol">\s*<img\b([^>]*)>', seg)
        attrs = {}
        if img_tag:
            attrs = {k.lower(): html_mod.unescape(v) for k, v in re.findall(
                r'''([\w-]+)\s*=\s*["']([^"']*)["']''', img_tag.group(1))}
        raw_image = attrs.get("data-src") or attrs.get("src")
        image_url = (urllib.parse.urljoin(page_url, raw_image)
                     if raw_image else None)
        img_stem = (Path(urllib.parse.urlparse(image_url).path).stem
                    if image_url else None)
        feat = re.search(r'class="feature"><h3>特徴</h3>(.*?)</div>', seg, re.S)
        text = re.search(r'class="text"><h3>テキスト</h3>(.*?)</div>', seg, re.S)
        gi = re.search(r'class="getInfo"><h3>入手情報</h3>(.*?)<div class="getInfoBtnCol">',
                       seg, re.S)
        rows.append({
            "rowid": m.group(1),
            "number": info.group(1).strip() if info else None,
            "rarity": info.group(2).strip() if info else None,
            "category": info.group(3).strip() if info else None,
            "name": clean(name.group(1)) if name else None,
            "img_stem": img_stem,
            "image_url": image_url,
            "image_alt": clean(attrs.get("alt")) if attrs.get("alt") else None,
            "traits": clean(feat.group(1)) if feat else None,
            "text": clean(text.group(1)) if text else None,
            "getinfo": clean(gi.group(1)) if gi else None,
        })
    return rows


def _normalize_series(rows, code, sid):
    """正規化＋信頼度/出典。カード情報の正本は公式のみ（confirmed）。"""
    return [P.normalized("card", code, "official_cardlist", r["rowid"],
                         {**r, "series_id": sid, "confidence": "confirmed",
                          "source": "official_cardlist"})
            for r in rows]


def _image_identity_ok(row, entry):
    """応答内画像が行ID・型番・名前に結び付くか。

    画像要素は公式行モーダル内のものだけをパースしている。alt があれば
    名前と完全一致を必須とし、無ければ行への構造的帰属で名前を照合する。
    """
    rid = row["rowid"]
    base = ROWID_RE.match(rid).group(1)
    return bool(row.get("image_url") and row.get("img_stem") == rid
                and base == row["number"] == entry["number"]
                and entry["card_key"] == row["number"]
                and row["name"] == entry["name"]
                and row.get("image_alt") in (None, "", row["name"]))


# ---------------------------------------------------------------- 検証

def _validate(master, state):
    if not isinstance(master, dict) or master.get("title") != "onepiece":
        raise IngestionAbort("schema:master_title")
    singles, sets = master.get("singles"), master.get("sets")
    if not isinstance(singles, list) or not singles or not isinstance(sets, list):
        raise IngestionAbort("schema:master_lists")
    ids = set()
    for e in singles:
        if not isinstance(e, dict) or not REQUIRED_SINGLE_FIELDS <= set(e):
            raise IngestionAbort("schema:single_fields")
        if e["variant"] not in VARIANTS or not NUMBER_RE.match(e["number"] or ""):
            raise IngestionAbort(f"schema:single_value:{e.get('id')}")
        if e["id"] in ids:
            raise IngestionAbort(f"duplicate_id_in_master:{e['id']}")
        ids.add(e["id"])
    if not isinstance(state, dict) or state.get("version") != 1:
        raise IngestionAbort("schema:state_version")
    for key in ("rows", "series", "products", "audit"):
        if not isinstance(state.get(key), (dict, list)):
            raise IngestionAbort(f"schema:state_{key}")
    if not isinstance(state.get("pending", {}), dict):
        raise IngestionAbort("schema:state_pending")
    missing = [r["variant_id"] for r in state["rows"].values()
               if r["variant_id"] not in ids]
    if missing:
        raise IngestionAbort(f"state_rows_missing_in_master:{missing[:3]}")


# ---------------------------------------------------------------- 本体

def run_onepiece(root=None, now=None, http=None, dry_run=False,
                 known_product_count=None):
    """ワンピース新弾のイベント駆動チェックを 1 回行い、監査結果 dict を返す。

    root: package/ ディレクトリ（既定はこのファイルの親の親）
    now:  datetime / ISO 文字列 / None（JST 現在時刻）
    http: http(url, method="GET") -> (status, body)。None で実 HTTP
    dry_run: True ならファイルへ書かない
    例外は投げず {"title": "onepiece", "status": "aborted"|"error", ...}
    として返す（タイトル単位の分離）。
    """
    root = Path(root) if root is not None else PKG_ROOT
    master_path = root / "data" / "onepiece-master.json"
    state_path = root / "data" / "onepiece-new-set-state.json"
    result = {"title": "onepiece", "status": "error", "triggers": [],
              "new_sets": [], "new_singles": 0, "images_filled": 0,
              "warnings": [], "fetched": [], "dry_run": bool(dry_run),
              "official_product_count": None,
              "known_product_count": known_product_count,
              "pending_milestones": [], "alerts": [], "id_mappings": [],
              "planned_changes": {}, "events": [], "source_results": [],
              "pending_summary": P.pending_summary({}),
              "pipeline_stages": list(P.STAGES), "data_changed": False,
              "error_kind": None, "deferred_pending": []}
    tracked = _TrackedHttp(http or DefaultHttp())
    state = None
    snapshot = None
    queue_upserts = []     # 失敗時にスナップショットへ足してよいキューだけ
    try:
        now_dt = _parse_now(now)
        today = now_dt.date()
        result["checked_at"] = now_dt.isoformat()
        master = json.loads(master_path.read_text(encoding="utf-8"))
        if not state_path.exists():
            raise IngestionAbort("state_file_missing")
        state = json.loads(state_path.read_text(encoding="utf-8"))
        _validate(master, state)
        state = copy.deepcopy(state)
        state.setdefault("pending", {})
        snapshot = copy.deepcopy(state)
        master = copy.deepcopy(master)
        state_changed = False
        result["pending_summary"] = P.pending_summary(state["pending"], now_dt)

        # ---- パイプライン共通の記録（源別結果 / 未充足キュー） ----
        def add_source(source, kind, status, url=None, records=None,
                       error=None, metadata=None):
            result["source_results"].append(P.source_summary(P.source_result(
                source, kind, status, url=url, fetched_at=now_dt,
                records=records, error=error, metadata=metadata)))

        def pending_due(item):
            return item in P.queue_due({item.get("key") or "x": item}, now_dt)

        def queue_pending(kind, code, entity_id, field, reason, source,
                          status="retry", unavailable=False, retry_days=None,
                          detail=None):
            nonlocal state_changed
            key = P.queue_key(kind, code, entity_id, field)
            old = state["pending"].get(key)
            if old and old.get("reason") == reason and not pending_due(old):
                return old   # 期限前の再観測で試行回数・時刻を進めない
            attempts = int((old or {}).get("attempts") or 0) + 1
            item = {"key": key, "kind": kind, "code": code,
                    "entity_id": entity_id, "field": field, "status": status,
                    "reason": reason, "source": source,
                    "next_retry_at": (
                        (now_dt + timedelta(days=retry_days)).isoformat()
                        if retry_days else
                        P.retry_at(now_dt, attempts, unavailable=unavailable)),
                    "detail": detail or {}}
            queue_upserts[:] = [x for x in queue_upserts if x["key"] != key]
            queue_upserts.append(copy.deepcopy(item))
            state_changed = True
            return P.queue_upsert(state["pending"], item, now_dt)

        def resolve_pending(key):
            nonlocal state_changed
            if P.queue_resolve(state["pending"], key):
                queue_upserts[:] = [x for x in queue_upserts
                                    if x["key"] != key]
                state_changed = True

        def fetch_official(url, source, kind, code, entity_id, field):
            try:
                return tracked.get(url)
            except FetchFailure as e:
                add_source(source, "official", "fetch_error", url=url,
                           error=str(e),
                           metadata={"code": code, "http_status": e.status})
                queue_pending(kind, code, entity_id, field, "fetch_error",
                              source, detail={"http_status": e.status,
                                              "url": url})
                raise
        if known_product_count is None:
            known_product_count = state.get("official_product_count")
            if known_product_count is None and state.get("products"):
                known_product_count = len(state["products"])
        result["known_product_count"] = known_product_count
        original_single_ids = {e["id"] for e in master["singles"]}
        for code, p in sorted((state.get("products") or {}).items()):
            if not p.get("release"):
                continue
            release = date.fromisoformat(p["release"])
            done = set(p.get("milestones_done", []))
            result["pending_milestones"].extend(
                {"code": code, "kind": _milestone_label(o)}
                for o in MILESTONE_OFFSETS
                if today >= release + timedelta(days=o)
                and _milestone_label(o) not in done)

        # ---- 段階1 発表イベント: 軽い差分確認（公式商品一覧1ページ） ----
        products_page = fetch_official(PRODUCTS_URL, "official_products",
                                       "fetch", "official", "products", "page")
        try:
            seen_products = parse_products(products_page)
        except Exception as e:
            add_source("official_products", "official", "parse_error",
                       url=PRODUCTS_URL, error=f"{type(e).__name__}:{e}")
            raise IngestionAbort(
                f"official_product_list_parse_failure:{type(e).__name__}:{e}")
        result["official_product_count"] = len(seen_products)
        anomaly = product_count_anomaly(len(seen_products), known_product_count)
        if anomaly:
            add_source("official_products", "official", "safety_error",
                       url=PRODUCTS_URL, records=list(seen_products),
                       error=anomaly)
            raise IngestionAbort(anomaly)
        add_source("official_products", "official", "ok", url=PRODUCTS_URL,
                   records=list(seen_products),
                   metadata={"sha256": P.body_sha256(products_page)})
        resolve_pending(P.queue_key("fetch", "official", "products", "page"))
        changed_codes = []
        for code, info in seen_products.items():
            known = state["products"].get(code)
            if known is None:
                state["products"][code] = {
                    **info, "announced_at": today.isoformat(),
                    "milestones_done": []}
                changed_codes.append(code)
                state_changed = True
                continue
            for k in ("name", "release", "list_price", "series_id"):
                if info.get(k) not in (None, "") and known.get(k) != info[k]:
                    known[k] = info[k]
                    if code not in changed_codes:
                        changed_codes.append(code)
                    state_changed = True
        for code in sorted(changed_codes):
            result["events"].append(P.make_event("product_change", code))

        # 節目（発売日基準の予定イベント）
        due_all = {}    # code -> [labels]（期限前キューで先送りする分も含む）
        for code, p in state["products"].items():
            if not p.get("release"):
                continue
            release = date.fromisoformat(p["release"])
            done = set(p.get("milestones_done", []))
            labels = []
            for o in MILESTONE_OFFSETS:
                label = _milestone_label(o)
                if today >= release + timedelta(days=o) and label not in done:
                    labels.append(label)
                    result["events"].append(P.make_event(
                        "milestone", code,
                        due_at=(release + timedelta(days=o)).isoformat(),
                        milestone=label))
            if labels:
                due_all[code] = labels
        result["pending_milestones"] = [
            {"code": code, "kind": label}
            for code in sorted(due_all) for label in due_all[code]]

        # 未充足キューの期限。期限前の弾は20分ごとの watch で重く取り直さない。
        not_due = [x for x in state["pending"].values() if not pending_due(x)
                   and x.get("status") not in ("blocked", "manual")]
        result["deferred_pending"] = sorted(x["key"] for x in not_due
                                            if x.get("key"))
        deferred_codes = {x["code"] for x in not_due
                          if x.get("kind") == "card_list"}
        index_deferred = "official" in deferred_codes
        retry_items = [x for x in P.queue_due(state["pending"], now_dt)
                       if x.get("kind") in ("card_list", "image")
                       and x.get("code") not in deferred_codes]
        retry_codes = {x["code"] for x in retry_items
                       if x.get("code") != "official"}
        for x in retry_items:
            result["events"].append(P.make_event(
                "retry_due", x["code"], due_at=x.get("next_retry_at"),
                reason=x.get("reason") or "retry_due"))

        last_inv = state.get("last_inventory_at")
        inventory_due = (not last_inv or
                         (today - date.fromisoformat(last_inv)).days
                         >= INVENTORY_INTERVAL_DAYS)
        if deferred_codes & BUCKET_CODES:
            inventory_due = False   # バケット取得失敗の期限までは棚卸しも待つ
        if inventory_due:
            result["events"].append(P.make_event("inventory", None))

        active_changed = [c for c in changed_codes if c not in deferred_codes]
        due = {c: v for c, v in due_all.items() if c not in deferred_codes}
        if index_deferred:
            active_changed, due, retry_codes, retry_items = [], {}, set(), []
            inventory_due = False
        if active_changed:
            result["triggers"].append(
                {"type": "product_change", "codes": sorted(active_changed)})
        if due:
            result["triggers"].append(
                {"type": "milestone", "codes": sorted(due),
                 "milestones": {c: due[c] for c in sorted(due)}})
        if retry_items:
            result["triggers"].append(
                {"type": "retry_due", "codes": sorted(retry_codes),
                 "keys": [x["key"] for x in retry_items if x.get("key")]})
        if inventory_due:
            result["triggers"].append({"type": "inventory"})

        if not result["triggers"]:
            result["status"] = "no_change"
            result["fetched"] = tracked.fetched
            result["pending_summary"] = P.pending_summary(
                state["pending"], now_dt)
            return result     # 重い取得もファイル書き換えもしない

        # ---- 段階2 源別取得: イベント時だけカードリスト一覧 ----
        index_page = fetch_official(CARDLIST_URL, "official_cardlist_index",
                                    "card_list", "official", "index", "page")
        index = parse_series_index(index_page)
        if not index:
            add_source("official_cardlist_index", "official", "parse_error",
                       url=CARDLIST_URL, error="cardlist_index_empty")
            raise IngestionAbort("cardlist_index_empty")
        add_source("official_cardlist_index", "official", "ok",
                   url=CARDLIST_URL, records=list(index),
                   metadata={"sha256": P.body_sha256(index_page)})
        resolve_pending(P.queue_key("card_list", "official", "index", "page"))
        # Limitless は静的取得でシリーズ行0件・日本語別版の応答実在URL未確認
        # （2026-12-17実測）。補完源として不可を記録し、推測レコード化しない。
        add_source("limitless", "complement", "unavailable",
                   error="no_response_real_url_adapter;"
                         "pattern_generation_disabled",
                   metadata={"adopted": False})
        known_series = state["series"]
        missing = [sid for sid in known_series if sid not in index]
        if missing:
            raise IngestionAbort(f"known_series_disappeared:{missing[:5]}")
        for sid, info in index.items():
            if info["code"] is None:
                raise IngestionAbort(
                    f"unknown_codeless_series:{sid}:{info['name']}")
            if sid in known_series and known_series[sid]["code"] != info["code"]:
                raise IngestionAbort(f"series_code_changed:{sid}")
        codes_in_index = {}
        for sid, info in index.items():
            if info["code"] in codes_in_index:
                raise IngestionAbort(f"duplicate_series_code:{info['code']}")
            codes_in_index[info["code"]] = sid

        target_sids = set()
        for sid, info in index.items():
            if sid not in known_series and info["code"] not in deferred_codes:
                target_sids.add(sid)          # 一覧で見つかった未知シリーズ
        for code in sorted(set(active_changed) | set(due) | retry_codes):
            sid = codes_in_index.get(code)
            if sid:
                target_sids.add(sid)
                if code in state["products"] and \
                        state["products"][code].get("series_id") != sid:
                    state["products"][code]["series_id"] = sid
                    state_changed = True
            elif code in due_all or code in retry_codes or \
                    (state["products"].get(code) or {}).get("series_id"):
                # 節目が来ても未掲載なら完了にせず未充足として残す。
                # 発表直後で節目前・リンク無しの弾は通常の未公開なので積まない。
                add_source("official_cardlist", "official", "unavailable",
                           url=CARDLIST_URL, error="series_not_listed",
                           metadata={"code": code})
                queue_pending("card_list", code, code, "series",
                              "series_not_listed", "official_cardlist",
                              status="waiting", unavailable=True)
        if inventory_due:
            for sid, info in index.items():
                if info["code"] in BUCKET_CODES:
                    target_sids.add(sid)

        # ---- 段階3-6 正規化/公式行ID照合/信頼度/安全弁（対象弾だけ） ----
        by_id = {e["id"]: e for e in master["singles"]}
        used_keys = {}
        for r in state["rows"].values():
            if r.get("key"):
                used_keys.setdefault(
                    (r["card_key"], r["printing"], r["kind"]), set()).add(r["key"])
        for vid in by_id:                     # 手追加レコードのキーも避ける
            parts = vid.split("~")
            if len(parts) == 4:
                used_keys.setdefault(
                    (parts[0].upper(), parts[1].upper(), parts[2]),
                    set()).add(parts[3])

        def assign_key(card_key, printing, kind, base):
            taken = used_keys.setdefault((card_key, printing, kind), set())
            i = 0
            while base + "-" + _letter(i) in taken:
                i += 1
            taken.add(base + "-" + _letter(i))
            return base + "-" + _letter(i)

        new_singles = []
        new_single_details = []
        seen_rowids = {}
        fetched_codes = set()
        response_rows = {}    # rowid -> 今回応答に実在した行（画像URL含む）
        for sid in sorted(target_sids):
            info = index[sid]
            code, product_name = info["code"], info["name"]
            page_url = CARDLIST_URL + "?series=" + sid
            page = fetch_official(page_url, "official_cardlist",
                                  "card_list", code, sid, "page")
            rows = [x["fields"] for x in _normalize_series(
                parse_series_page(page, page_url), code, sid)]
            if not rows:
                add_source("official_cardlist", "official", "parse_error",
                           url=page_url, error="series_page_empty",
                           metadata={"code": code, "series_id": sid})
                raise IngestionAbort(f"series_page_empty:{sid}:{code}")
            add_source("official_cardlist", "official", "ok", url=page_url,
                       records=rows,
                       metadata={"code": code, "series_id": sid,
                                 "confidence": "confirmed",
                                 "sha256": P.body_sha256(page)})
            fetched_codes.add(code)
            resolve_pending(P.queue_key("card_list", code, code, "series"))
            resolve_pending(P.queue_key("card_list", code, sid, "page"))
            response_rows.update({r["rowid"]: r for r in rows})
            rowids = [r["rowid"] for r in rows]
            if len(set(rowids)) != len(rowids):
                raise IngestionAbort(f"duplicate_rowid_in_series:{sid}")
            known_rowids = {rid for rid, r in state["rows"].items()
                            if r["series_id"] == sid}
            if known_rowids - set(rowids):
                raise IngestionAbort(
                    f"known_rows_disappeared:{code}:"
                    f"{sorted(known_rowids - set(rowids))[:5]}")
            for row in sorted(rows, key=lambda r: _row_sort_key(r["rowid"])):
                rid = row["rowid"]
                if rid in seen_rowids:
                    raise IngestionAbort(f"rowid_in_multiple_series:{rid}")
                seen_rowids[rid] = sid
                if (not row["number"] or not row["name"] or not row["rarity"]
                        or not row["category"]
                        or (row["image_url"] and row["img_stem"] != rid)
                        or not NUMBER_RE.match(row["number"])):
                    # 別行を指す画像は安全異常。画像自体の欠けはキューで扱う。
                    raise IngestionAbort(f"row_parse_incomplete:{rid}")
                m = ROWID_RE.match(rid)
                base_num, suf_kind, suf_num = m.group(1), m.group(2), m.group(3)
                if base_num != row["number"]:
                    raise IngestionAbort(f"rowid_number_mismatch:{rid}")
                if rid in state["rows"]:
                    if state["rows"][rid]["series_id"] != sid:
                        raise IngestionAbort(f"known_row_moved_series:{rid}")
                    existing = by_id[state["rows"][rid]["variant_id"]]
                    if existing["name"] != row["name"]:
                        # 公式側の表記変更でも既存（手修正含む）は上書きしない
                        result["warnings"].append(
                            f"official_name_differs_kept_existing:{rid}")
                    continue
                if code in BUCKET_CODES:
                    set_name = row["getinfo"] or product_name
                else:
                    set_name = product_name
                    gi = CODE_RE.search(row["getinfo"] or "")
                    if gi and gi.group(1) + gi.group(2) != code:
                        raise IngestionAbort(f"getinfo_code_mismatch:{rid}")
                number, home = row["number"], _home_code(row["number"])
                if suf_kind is None and code == home:
                    kind, key, vid = "standard", None, number.lower()
                elif suf_kind == "p":
                    kind = "sp" if row["rarity"] == "SPカード" else "parallel"
                    key = assign_key(number, code, kind, "art")
                    vid = f"{number.lower()}~{code.lower()}~{kind}~{key}"
                else:   # _rN、またはホーム外の接尾辞なし行 = 再録
                    kind = "standard"
                    key = assign_key(number, code, kind, "reprint")
                    vid = f"{number.lower()}~{code.lower()}~standard~{key}"
                if vid in by_id:
                    e = by_id[vid]
                    if (e["number"], e["printing"], e["variant"], e["name"]) != \
                            (number, code, kind, row["name"]):
                        raise IngestionAbort(f"id_collision:{vid}:{rid}")
                    # 内容一致（前回書き込み途中の再開等）は対応表だけ補う
                    state["rows"][rid] = {
                        "variant_id": vid, "card_key": number,
                        "printing": code, "kind": kind, "key": key,
                        "series_id": sid, "set_name": set_name}
                    state_changed = True
                    continue
                entry = {
                    "id": vid, "name": row["name"], "set": set_name,
                    "number": number, "rarity": row["rarity"], "image": None,
                    "jan": None, "title": "onepiece",
                    "category": row["category"], "traits": row["traits"],
                    "text": row["text"], "card_key": number,
                    "variant": kind, "printing": code,
                }
                by_id[vid] = entry
                new_singles.append(entry)
                new_single_details.append({
                    "id": vid, "rowid": rid, "printing": code,
                    "number": number, "variant": kind, "key": key,
                    "reprint": bool(suf_kind == "r" or
                                    (kind == "standard" and code != home)),
                    "existing_id_collision": False,
                    "existing_record_rewritten": False,
                    "source": "official_cardlist",
                    "confidence": "confirmed"})
                state["rows"][rid] = {
                    "variant_id": vid, "card_key": number, "printing": code,
                    "kind": kind, "key": key, "series_id": sid,
                    "set_name": set_name}
                state_changed = True
            if sid not in known_series:
                product = state["products"].get(code, {})
                known_series[sid] = {"code": code, "name": product_name,
                                     "first_seen": today.isoformat()}
                if not any(s["id"] == code.lower() for s in master["sets"]):
                    master["sets"].append({
                        "id": code.lower(), "name": product_name,
                        "category": "set", "series_id": sid, "jan": None,
                        "list_price": product.get("list_price"),
                        "release": product.get("release"),
                        "series": "ワンピースカード"})
                    master["sets"].sort(key=lambda s: s.get("series_id") or "")
                result["new_sets"].append(code)
                state_changed = True
            known_series[sid]["row_count"] = sum(
                1 for r in state["rows"].values() if r["series_id"] == sid)
            known_series[sid]["last_checked"] = today.isoformat()
            state_changed = True

        # 画像: 今回応答に実在した公式URLだけ。パターン生成も
        # Limitless推測もしない。既存画像は上書き・削除しない。
        image_filled_ids = []
        for rid in sorted(response_rows, key=_row_sort_key):
            row = response_rows[rid]
            entry = by_id[state["rows"][rid]["variant_id"]]
            key = P.queue_key("image", entry["printing"], entry["id"], "image")
            if entry.get("image"):
                resolve_pending(key)
                continue
            if not _image_identity_ok(row, entry):
                queue_pending(
                    "image", entry["printing"], entry["id"], "image",
                    "image_missing" if not row.get("image_url")
                    else "image_identity_unverified",
                    "official_cardlist", status="waiting", retry_days=7,
                    detail={"rowid": rid})
                continue
            status = tracked.head_status(row["image_url"])
            if status == 200:
                entry["image"] = row["image_url"]
                result["images_filled"] += 1
                image_filled_ids.append(entry["id"])
                resolve_pending(key)
            else:
                queue_pending(
                    "image", entry["printing"], entry["id"], "image",
                    "image_rate_limited" if status == 429
                    else "image_unverified",
                    "official_cardlist",
                    retry_days=1 if status == 429 else 7,
                    detail={"rowid": rid, "http_status": status})

        master_changed = bool(new_singles or result["new_sets"]
                              or result["images_filled"])
        if new_singles:
            master["singles"].extend(new_singles)
            master["singles"].sort(key=lambda e: (e["card_key"], e["id"]))
            result["new_singles"] = len(new_singles)
            result["new_single_ids"] = [e["id"] for e in new_singles]
        _validate(master, state)      # 反映後も丸ごと検証してから書く

        # ---- 段階7-8 反映準備と未充足キュー確定 ----
        # 節目は対象シリーズを取得・検証できた弾だけ完了にする。
        for code, labels in due.items():
            if code not in fetched_codes:
                continue
            done = state["products"][code].setdefault("milestones_done", [])
            for label in labels:
                if label not in done:
                    done.append(label)
            state_changed = True
        if inventory_due:
            state["last_inventory_at"] = today.isoformat()
            state_changed = True
        result["pending_images"] = sum(
            1 for e in master["singles"] if not e.get("image"))
        state["official_product_count"] = len(seen_products)
        result["planned_changes"] = {
            "applied": not dry_run,
            "new_sets": list(result["new_sets"]),
            "new_singles": new_single_details,
            "reprints": [x for x in new_single_details if x["reprint"]],
            "image_filled_ids": image_filled_ids,
            "existing_record_changes": [
                {"id": vid, "field": "image"}
                for vid in image_filled_ids if vid in original_single_ids],
            "existing_records_rewritten": [
                vid for vid in image_filled_ids if vid in original_single_ids],
            "pending": copy.deepcopy(state["pending"]),
            "provenance": {"cards": {"source": "official_cardlist",
                                     "confidence": "confirmed"},
                           "images": {"source": "official_cardlist",
                                      "confidence": "confirmed",
                                      "url": "response_data_src_or_src"},
                           "limitless": "unavailable"},
        }
        result["pending_summary"] = P.pending_summary(state["pending"], now_dt)
        if not dry_run:
            result["pending_milestones"] = [
                {"code": code, "kind": label}
                for code in sorted(due_all) if code not in fetched_codes
                for label in due_all[code]]
            result["data_changed"] = bool(master_changed)
        result["status"] = "ok"
        result["fetched"] = tracked.fetched
        if not dry_run:
            if master_changed:
                master["updated_at"] = today.isoformat()
                _atomic_write_json(master_path, master)
            if state_changed or master_changed:
                state["audit"] = (state.get("audit", []) + [{
                    "at": now_dt.isoformat(), "status": "ok",
                    "triggers": result["triggers"],
                    "new_sets": result["new_sets"],
                    "new_singles": result["new_singles"],
                    "images_filled": result["images_filled"],
                    "pending_images": result["pending_images"],
                    "official_product_count": result["official_product_count"],
                    "known_product_count": result["known_product_count"],
                    "pending_milestones": result["pending_milestones"],
                    "events": result["events"],
                    "source_results": result["source_results"],
                    "pending_summary": result["pending_summary"],
                    "warnings": result["warnings"][:10]}])[-AUDIT_KEEP:]
                _atomic_write_json(state_path, state)
        return result
    except IngestionAbort as e:
        result["status"] = "aborted"
        result["error"] = str(e)
        result["error_kind"] = e.error_kind
    except Exception as e:   # noqa: BLE001  タイトル単位で分離する
        result["status"] = "error"
        result["error"] = f"{type(e).__name__}: {e}"
        result["error_kind"] = "error"
    result["fetched"] = tracked.fetched
    result["data_changed"] = False
    # 失敗時は開始時スナップショットへ監査とキュー追加だけを足す。
    # 途中まで進んだ商品・シリーズ・行対応・節目・キュー解消は残さない。
    if snapshot is not None:
        state = snapshot
        state.setdefault("pending", {})
        try:
            now_dt = _parse_now(now)
            for item in queue_upserts:
                P.queue_upsert(state["pending"], copy.deepcopy(item), now_dt)
        except Exception:
            pass
        result["pending_summary"] = P.pending_summary(state["pending"])
    # 見送り理由は機械用監査ログへ。同じ理由の連続記録で状態を
    # 20 分おきに書き換え続けない（6 時間以内の同一理由は追記しない）。
    if state is not None and not dry_run:
        try:
            now_dt = _parse_now(now)
            audit = state.get("audit", [])
            last = audit[-1] if audit else {}
            recent_same = (
                last.get("error") == result.get("error") and last.get("at")
                and now_dt - datetime.fromisoformat(last["at"])
                < timedelta(hours=6))
            if not recent_same:
                state["audit"] = (audit + [{
                    "at": now_dt.isoformat(), "status": result["status"],
                    "error": result.get("error"),
                    "error_kind": result.get("error_kind"),
                    "events": result["events"],
                    "source_results": result["source_results"],
                    "pending_summary": result["pending_summary"],
                    "triggers": result["triggers"]}])[-AUDIT_KEEP:]
            if not recent_same or queue_upserts:
                _atomic_write_json(state_path, state)
        except Exception:
            pass
    return result

if __name__ == "__main__":
    print(json.dumps(run_onepiece(), ensure_ascii=False, indent=1))
