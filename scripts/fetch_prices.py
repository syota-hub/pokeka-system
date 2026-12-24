#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fetch_prices.py — ポケカ資産管理システム 価格の自動取得（日次バッチ） v1.2.6

daily-update.yml から毎日 JST 07:00 に実行される想定。
Python 標準ライブラリのみ。リポジトリ相対パス。冪等（同じ入力なら同じ出力、変化なしなら書き込まない）。

■ v1.2 の変更（照合の誤爆修正）
- API は q=<series> に対し、cardMaster が他セットの同名カードを指す「比較用 item」を返す。
  v1.1 は cardMaster の番号で照合していたため、番号が衝突した別カードの価格が混入した（sv8a-079 など）。
- 照合キーを item.name 末尾の型番表記（"SV8a 191/187"）から取る (series, 番号) に変更。
  表記と cardMaster が一致する item を最優先し、一致しない item・表記のない item はカード名の検算が通ったときだけ採用。
- 同じカードに複数 item がある場合の「高いほうを採用」を廃止。信頼度の高い item を採用し、
  同じ信頼度で価格が食い違ったら、そのカードは前回値を保持する。
- --dump 時に、item ごとの照合結果を soubapro_resolve.jsonl に書き出す。

■ Codex レビュー対応（2026-12-02、v1.2.1）
- ドライランで GITHUB_STEP_SUMMARY へ追記しない。--dump の照合ログはドライラン時に
  soubapro_resolve.dryrun.jsonl へ出し、本番の照合ログ（soubapro_resolve.jsonl）を上書きしない。
  （prices.json / prices-meta.json は従来どおりドライランでは書かない）
- fetch_soubapro_series：2ページ目以降の取得に失敗した場合も部分データを採用せず、
  None を返してセット失敗として扱う（そのセットは前回値を保持）。

■ バリアント誤採用ガード（2026-12-02、v1.2.4、狭い版＋プロモ免除）
- sv8a のマスターボールミラー item（例：「ブラッキー(マスターボールミラー)」）が、名前検算の
  括弧除去で通常版と同一視され、通常版マスターにミラー価格が入る誤爆への恒久対策。
- v1.2.3 の厳格版（Codex 案：item の生の名前とマスター名の完全一致を必須にする matches_standard_name）は、
  保存済み実データ（v1.2.2 全セットドライランのダンプ）のオフライン再生で matched 8,327 → 1,978
  （−76%）と判明し、不採用とした。API の item 名には型番表記・[セット名]・レアリティ括弧などの
  修飾が付くのが通常であり、完全一致の必須化は正規の照合までほぼ全て落としてしまうため。
- 狭い版（variant_blocked）：item 名から型番表記・[セット名]・{番号} を除いた残りとマスター名について、
  括弧書きを全て除いた「核」が一致するのに、item 側にだけマスター名に無い（）修飾（レアリティ括弧は除く）が
  付いている場合に限り、その item を通常版の候補から弾く。核自体が違う item は対象外（従来の照合に任せる）。
  狭い版のみの実測（同ダンプで再生）：matched 8,327 → 8,185（−142、1.7%）。内訳はミラー誤爆のブロック
  （SV2A 21件。SV8A 9件は実 API で別途確認）と、プロモ系マスターの巻き添え 121 件。
- プロモ免除：次のどちらかに当たるマスターには括弧ガードを適用しない。item 側の（プロモ）等の修飾は
  そのマスター自身の識別要素であって、バリアント違いではないため。
  (1) マスター名自体に（）修飾が含まれる（バリアント／プロモ名義のマスター）。
  (2) マスターのシリーズ（ID 接頭辞）がプロモシリーズ：series が "P"、または "-P" で終わる
      （SV-P、SM-P、L-P、DP-P、ADV-P 等）。判定はマスター名とシリーズからのみ機械的に行い、
      個別のカード名リストは使わない。
  免除により巻き添え 121 件のうちプロモ系 119 件は照合を維持する。残る巻き添えは MC（スタートデッキ100
  バトルコレクション）の（AR仕様）2件のみで、前回値のまま更新が止まるだけ（誤った値は入らない）ため許容する。
  v1.2.4 の実測（同ダンプで再生＋SV8A は実データ再生と実 API で確認）：matched 8,327 → 8,304
  （−23＝SV2A ミラー 21 件＋MC（AR仕様）2 件）。価格の変化・新規追加は 0 件で、落ちた項目は
  前回値のまま更新が止まるだけ。ティア構成は by_agree 278／by_name 5,454 が不変、by_cm のみ −23。

■ Claude 条件付きOKへの対応（2026-12-02、v1.2.5：実行順と時間上限のみ。ガード仕様は v1.2.4 から不変）
- 背景：全セット実行の実測が 43 分で、スクリプト内の時間上限 45 分（TIME_BUDGET_SEC）との余裕が
  ほぼ無かった。API が遅い日に上限へ達すると、処理順の後ろのセットが毎回取り残され、
  そのセットの価格が古いまま固まる恐れがある（Claude の公開前必須条件）。
- 対策a：セットの処理順を名前順から「前回取得日が古い順」に変更した。最終取得日は
  prices-meta.json の sources.tcgpro.series.<code>.at（日付文字列）で判定し、at が無いセットは
  最古扱いで先頭に置く。時間上限で打ち切られても、翌日は未取得の古いセットから続きを取れる。
- 対策b：TIME_BUDGET_SEC を 45 分 → 55 分（3,300 秒）に延長した。yml 側はジョブ全体
  timeout-minutes: 90／このステップ 60 分＋continue-on-error が前提（Claude 提案どおり別途整備）。

■ robots.txt 取得のリトライ（2026-12-02、v1.2.6：信頼性修正のみ。他のロジックは不変）
- 2026-12-02 夜の検証中、api.soubapro.com の robots.txt 取得が RemoteDisconnected /
  IncompleteRead で断続的に失敗した（curl では全て 200。サイト側ポリシー変更ではなく一時的な接続不安定）。
- 単発試行のままだと本番（毎朝の自動実行）で「その日まるごと取得ゼロ」になり得るため、
  robots.txt 取得に最大3回試行（バックオフ 5秒→15秒）のリトライを追加した。
  3回とも失敗した場合の挙動は従来どおり（安全側に倒してそのホストは今回スキップ）。

■ Claude レビュー対応（2026-12-02、v1.2.2）
- fetch_soubapro_series：ページ上限（MAX_PAGES_PER_SET=30）に達したのに終わらなかった場合も、
  部分データを破棄して None を返す（上限到達を完了扱いにしない）。
- --dump の保存先が data/ 配下の場合、取得開始前にエラーで停止する。

■ v1.1 の変更（組み込み側の実測を反映）
- トレカプロ相場：HTML スクレイプをやめ、公開 JSON API に切り替え。
  GET https://api.soubapro.com/cards/search?q=<seriesCode>&limit=100&offset=<n>&qualificationKind=ungraded_unknown
  （soubapro.com 本体は robots.txt で全面 Disallow のため、本体ページには一切アクセスしない）
  買取価格は item.highestPriceYen（主要ショップ横断の当日最高買取。既存 prices.json と同じ系列）。
  照合キーは (seriesCode, modelNumber の '/' より前の番号)。
  seriesCode はマスター ID の接頭辞を大文字にしたもの（"sv2a-025" → "SV2A"）。set-map.json は不要になった。
  全セットを毎日取得する（前例で全98セット約15分。セットのローテーションは廃止）。
- master.json の実際の形 {"singles": [...], "boxes": [...]} に対応（boxes は対象外）。
- 買取ホムラは v1 から外した（SPA で HTML から価格を取れないうえ、highestPriceYen がショップ横断の値のため）。
- スニダンの商品 URL を https://snkrdunk.com/apparels/{id} に変更。snidan-map の値は ID でも URL でもよい。
- 動作確認用に --series（セット限定）と --dump（API の生レスポンス保存）を追加。
  dry-run でも、既存価格との一致・変化の件数と、変化の例を表示する。

■ 安全装置（v1 と同じ）
- 取得できなかったカード・項目は前回の値を保持する（削除しない）。
- 1件も取得できなかったら prices.json を書き換えない（tmp に書いて os.replace で差し替え）。
- セット単位で一致件数が前回の半分未満なら、API の仕様変更を疑ってそのセットの結果を捨てる。
- 前回が1,000円以上で、前回比10倍超・1/10未満の急変は適用せず、ログに出す。
  前回1,000円未満（1円等の仮置き・極低価格を含む）は急変の基準にしない。さもないと
  仮置き価格で一度入ったカードが、本来価格へ二度と戻れなくなる（2026-12-17 監査 must-fix）。
  逆に通常価格（前回1,000円以上）から1円等への急落は従来どおり未適用・前回保持。
- robots.txt を守る。ホストごとに最小間隔＋ゆらぎ。429/5xx は Retry-After と指数バックオフ。
- "psa" と "flea" には触れない（PSA10 は fetch_psa10.py の担当）。

■ 出力契約（変更不可）
data/prices.json = {"items": {masterId: {"buyback": n, "flea": n, "sale": n,
"psa": {"10": n}, "cond": {"A": {"p": n, "n": 件数}}}}}
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import gzip
import hashlib
import html as htmllib
import json
import os
import random
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from pathlib import Path

# ============================================================================
# 設定
# ============================================================================

# package/scripts/fetch_prices.py → package/ をルートとみなす（要確認：data/ の実際の位置）
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"

PRICES_PATH = DATA / "prices.json"  # 出力（アプリ契約）
META_PATH = DATA / "prices-meta.json"  # 取得日・セット別一致件数（アプリは読まない）
MASTER_PATH = DATA / "master.json"  # {"singles": [...], "boxes": [...]}
SNIDAN_MAP_PATH = DATA / "snidan-map.json"  # {masterId: product_id または product_url}
WATCHLIST_PATH = DATA / "watchlist.json"  # 毎日取得したい masterId の配列（任意）

JST = dt.timezone(dt.timedelta(hours=9))

USER_AGENT = "pokeca-asset-bot/1.2 (+personal use; 1 run/day)"
MIN_INTERVAL_SEC = 2.5  # 同一ホストへの最小間隔
JITTER_SEC = 1.0  # 間隔に足すゆらぎ（0〜この値）
TIMEOUT_SEC = 20
MAX_RETRIES = 3
HOST_FAIL_LIMIT = 8  # 連続失敗がこれに達したら、そのホストは今回打ち切り
TIME_BUDGET_SEC = 55 * 60  # 全体の時間上限 55分（v1.2.5 で 45→55分。yml 側はジョブ90分／このステップ60分が前提）

# --- トレカプロ相場 API ---
SOUBAPRO_API = "https://api.soubapro.com/cards/search"
SOUBAPRO_LIMIT = 100
SOUBAPRO_QUALIFICATION = "ungraded_unknown"
SOUBAPRO_QUERY = "{series}"  # q= に入れる文字列。前例の検索語が seriesCode と違うなら、ここを直す
MAX_PAGES_PER_SET = 30  # 1セットあたりのページ上限（30 × 100 = 3,000枚。無限ページング防止）

# ID 接頭辞を大文字にしても seriesCode にならないセットの例外表（実測で見つかったら追加）
# 例: {"m7": "M7"}。値に None を入れると、そのセットは取得しない
SERIES_OVERRIDE: dict[str, str | None] = {}

# --- スニダン ---
SNIDAN_ITEM_URL = "https://snkrdunk.com/apparels/{pid}"
MAX_SNIDAN_REQ = 400  # 1回あたりのリクエスト上限
SNIDAN_LOWEST_FIELD = "sale"  # 確定：priceOf() は buyback と flea を平均するため、販売最安は sale に入れる
COND_GRADES = ["A", "B", "C", "D"]
SNIDAN_RULES = {  # 要実測：ページの作りを見て確定させる
    "lowest": r'"lowPrice"\s*:\s*"?([\d.]+)',
    "cond_block": r'状態\s*([ABCD])\b(.*?)(?=状態\s*[ABCD]\b|$)',
    "cond_price": r'([\d,]{2,9})\s*円',
    "cond_count": r'(\d+)\s*件',
}

HIGH_VALUE = 3000  # スニダンで毎日取得する価格帯（円）
SUSPICIOUS_RATIO = 10.0  # 前回比でこれを超える急変は適用しない
SUSPICIOUS_MIN_YEN = 1000  # 急変の判定は、前回値がこの額以上のときだけ（前回が未満なら仮置き扱いで基準にしない）
COVERAGE_DROP = 0.5  # セットの一致件数が前回の50%未満なら、そのセットの結果は捨てる
COVERAGE_MIN_PREV = 10  # 前回の一致件数がこの件数以上のときだけ、上の判定を行う

# ============================================================================
# 共通ユーティリティ
# ============================================================================

T0 = time.monotonic()


def log(msg: str) -> None:
    el = time.monotonic() - T0
    print(f"[{el:7.1f}s] {msg}", flush=True)


def today_jst(override: str | None = None) -> dt.date:
    if override:
        return dt.date.fromisoformat(override)
    return dt.datetime.now(JST).date()


def stable_shard(key: str, n: int = 7) -> int:
    """実行のたびに変わらない分割番号（Python の hash() は実行ごとに変わるので使わない）"""
    return int(hashlib.md5(key.encode("utf-8")).hexdigest()[:8], 16) % n


def load_json(path: Path, default):
    try:
        with path.open(encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def atomic_write_json(path: Path, obj) -> None:
    """同じディレクトリの tmp に書き、fsync してから os.replace で差し替える（途中で落ちても元ファイルは壊れない）"""
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
        os.replace(tmp, path)


def parse_yen(s) -> int | None:
    if s is None or isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        v = int(s)
    else:
        m = re.search(r"[\d,]+(?:\.\d+)?", str(s))
        if not m:
            return None
        v = int(float(m.group(0).replace(",", "")))
    return v if 0 < v < 100_000_000 else None


def norm_name(s: str) -> str:
    """名前照合用：全角半角を統一し、空白と括弧書き（【SAR】(ミラー) など）を除く"""
    s = unicodedata.normalize("NFKC", htmllib.unescape(s or ""))
    s = re.sub(r"[【\[(（].*?[】\])）]", "", s)
    s = re.sub(r"\s+", "", s)
    return s.lower()


def card_num(number) -> int | None:
    """'025/165' → 25、'095' → 95。数字で始まらない番号（'SV-P' 等）は None"""
    if number is None:
        return None
    m = re.match(r"\s*0*(\d+)", str(number).split("/")[0])
    return int(m.group(1)) if m else None


def strip_tags(s: str) -> str:
    return re.sub(r"<[^>]+>", " ", s)


# ============================================================================
# HTTP（礼儀正しいクライアント）
# ============================================================================

class Http:
    def __init__(self, deadline: float):
        self.deadline = deadline
        self.last_access: dict[str, float] = {}
        self.robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}
        self.fail_streak: dict[str, int] = {}
        self.dead_hosts: set[str] = set()
        self.stats: dict[str, dict[str, int]] = {}

    def _st(self, host):
        return self.stats.setdefault(host, {"req": 0, "ok": 0, "fail": 0, "blocked": 0})

    def out_of_time(self) -> bool:
        return time.monotonic() > self.deadline

    def _wait(self, host: str, extra: float = 0.0):
        rp = self.robots.get(host)
        delay = MIN_INTERVAL_SEC
        if rp is not None:
            cd = rp.crawl_delay(USER_AGENT)
            if cd:
                delay = max(delay, float(cd))
        nxt = self.last_access.get(host, 0) + delay + random.uniform(0, JITTER_SEC) + extra
        now = time.monotonic()
        if nxt > now:
            time.sleep(nxt - now)

    def _raw_get(self, url: str, accept: str) -> tuple[int, str, dict]:
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT,
            "Accept": accept,
            "Accept-Language": "ja,en;q=0.5",
            "Accept-Encoding": "gzip",
        })
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                charset = resp.headers.get_content_charset()
                if not charset:
                    m = re.search(rb'<meta[^>]+charset=["\']?([\w\-]+)', raw[:4096], re.I)
                    charset = m.group(1).decode() if m else "utf-8"
                try:
                    text = raw.decode(charset, errors="replace")
                except LookupError:
                    text = raw.decode("utf-8", errors="replace")
                return resp.status, text, dict(resp.headers)
        except urllib.error.HTTPError as e:
            return e.code, "", dict(e.headers or {})

    def _robots_ok(self, url: str) -> bool:
        p = urllib.parse.urlsplit(url)
        host = p.netloc
        if host not in self.robots:
            rurl = f"{p.scheme}://{host}/robots.txt"
            # 最大3回試行（バックオフ 5秒→15秒）。一時的な接続不安定で
            # その回の全取得が止まるのを防ぐ（v1.2.6）。3回とも失敗したら
            # 従来どおり安全側に倒してこのホストは今回スキップする。
            backoffs = [0.0, 5.0, 15.0]
            last_detail = ""
            for attempt, backoff in enumerate(backoffs):
                try:
                    self._wait(host, backoff)
                    self.last_access[host] = time.monotonic()
                    code, text, _ = self._raw_get(rurl, "text/plain,*/*")
                    if code == 200:
                        rp = urllib.robotparser.RobotFileParser()
                        rp.parse(text.splitlines())  # コメントだけの robots.txt は「制限なし」になる
                        self.robots[host] = rp
                        break
                    elif 400 <= code < 500:
                        self.robots[host] = None  # robots.txt なし → 制限なし
                        break
                    else:
                        last_detail = f"HTTP {code}"
                except Exception as e:  # noqa: BLE001
                    last_detail = repr(e)
                if attempt < len(backoffs) - 1:
                    log(f"robots.txt 取得失敗（{last_detail}、試行 {attempt + 1}/3）→ リトライします")
            if host not in self.robots:
                log(f"robots.txt 取得失敗（{last_detail}、3回試行）→ 安全のため {host} は今回スキップ")
                self.dead_hosts.add(host)
                return False
        rp = self.robots.get(host)
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def get(self, url: str, accept: str = "text/html,application/json;q=0.9,*/*;q=0.8") -> str | None:
        host = urllib.parse.urlsplit(url).netloc
        st = self._st(host)
        if host in self.dead_hosts or self.out_of_time():
            return None
        if not self._robots_ok(url):
            st["blocked"] += 1
            return None
        backoff = 0.0
        for attempt in range(MAX_RETRIES + 1):
            if self.out_of_time():
                return None
            self._wait(host, backoff)
            self.last_access[host] = time.monotonic()
            st["req"] += 1
            try:
                code, text, headers = self._raw_get(url, accept)
            except Exception as e:  # noqa: BLE001  タイムアウト・DNS など
                code, text, headers = -1, "", {}
                log(f"  通信エラー {url} : {e!r}")
            if code == 200:
                st["ok"] += 1
                self.fail_streak[host] = 0
                return text
            if code in (429, 500, 502, 503, 504, -1) and attempt < MAX_RETRIES:
                ra = headers.get("Retry-After")
                backoff = float(ra) if ra and ra.isdigit() else (2**attempt) * 5
                backoff = min(backoff, 120)
                continue
            break
        st["fail"] += 1
        self.fail_streak[host] = self.fail_streak.get(host, 0) + 1
        if self.fail_streak[host] >= HOST_FAIL_LIMIT:
            log(f"!! {host} の連続失敗が {HOST_FAIL_LIMIT} 回に達したため、今回は打ち切ります")
            self.dead_hosts.add(host)
        return None

    def get_json(self, url: str):
        text = self.get(url, accept="application/json")
        if text is None:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            host = urllib.parse.urlsplit(url).netloc
            self._st(host)["fail"] += 1
            log(f"  JSON として読めません: {url}（先頭: {text[:80]!r}）")
            return None


# ============================================================================
# マスター
# ============================================================================

def series_of(master_id: str) -> str | None:
    """'sv2a-025' → 'SV2A'。SERIES_OVERRIDE があればそちらを優先"""
    if "-" not in master_id:
        return None
    prefix = master_id.rsplit("-", 1)[0].lower()
    if prefix in SERIES_OVERRIDE:
        return SERIES_OVERRIDE[prefix]
    return prefix.upper()


def load_master() -> dict[str, dict]:
    """masterId → {name, series, num, rarity}。singles 配列だけを対象にする（boxes は対象外）"""
    raw = load_json(MASTER_PATH, None)
    if raw is None:
        raise SystemExit(f"マスターが見つかりません: {MASTER_PATH}")
    if isinstance(raw, dict) and isinstance(raw.get("singles"), list):
        rows = raw["singles"]
    elif isinstance(raw, dict) and "items" in raw:  # 旧形式への保険
        rows = raw["items"]
    else:
        rows = raw
    if isinstance(rows, dict):
        rows = [dict(v, id=k) for k, v in rows.items() if isinstance(v, dict)]

    out: dict[str, dict] = {}
    no_num = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        mid = str(r.get("id") or r.get("masterId") or "")
        if not mid:
            continue
        # 番号は number 欄を優先し、なければ ID の末尾（'sv2a-025' → 25）を使う
        num = card_num(r.get("number") or r.get("modelNumber") or r.get("no"))
        if num is None:
            num = card_num(mid.rsplit("-", 1)[-1]) if "-" in mid else None
        if num is None:
            no_num += 1
        out[mid] = {
            "name": r.get("name", ""),
            "series": series_of(mid),
            "num": num,
            "rarity": r.get("rarity", ""),
        }
    if not out:
        raise SystemExit(f"マスターの singles が 0 件です（形を確認してください）: {MASTER_PATH}")
    if no_num:
        log(f"  注意: 番号を読み取れないマスター {no_num} 件（照合の対象外）")
    return out


def build_index(master: dict[str, dict]) -> dict[tuple[str, int], list[str]]:
    """(seriesCode, 番号) → [masterId]"""
    idx: dict[tuple[str, int], list[str]] = {}
    for mid, m in master.items():
        if m["series"] and m["num"] is not None:
            idx.setdefault((m["series"], m["num"]), []).append(mid)
    return idx


# ============================================================================
# トレカプロ相場 API
# ============================================================================

def _api_items(doc) -> tuple[list, int | None]:
    """レスポンスから (item 配列, 総件数) を取り出す。トップレベルのキー名の揺れを吸収する"""
    if isinstance(doc, list):
        return doc, None
    if not isinstance(doc, dict):
        return [], None
    items = None
    for k in ("items", "results", "data", "cards"):
        v = doc.get(k)
        if isinstance(v, list):
            items = v
            break
        if isinstance(v, dict):  # {"data": {"items": [...], "total": n}} 形
            for k2 in ("items", "results", "cards"):
                if isinstance(v.get(k2), list):
                    items = v[k2]
                    doc = v
                    break
            if items is not None:
                break
    total = None
    for k in ("total", "totalCount", "count", "total_count"):
        if isinstance(doc.get(k), int):
            total = doc[k]
            break
    return items or [], total


# item.name 末尾の型番表記。例: "タマタマ C [ポケモンカード151] SV2a 102/165" → ("SV2A", 102)
# 表記ゆれ（全角・"SV2a-102/165"・"SV2a102/165"）は NFKC と区切りの省略で吸収する
# セット記号は「英字1〜4＋数字0〜3＋英字0〜2」か「SV-P」型。直前は空白か文字列の先頭
NAME_TAG_RE = re.compile(
    r"(?:^|\s)([A-Za-z]{1,4}\d{0,3}[A-Za-z]{0,2}(?:-[A-Za-z]{1,2})?)\s*-?\s*(\d{1,3})\s*/\s*[A-Za-z0-9\-]+\s*$"
)

# 名前表記のセット記号が seriesCode と違う場合の読み替え表（実測で見つかったら追加）。例: {"SVP": "SV-P"}
SERIES_TAG_ALIAS: dict[str, str] = {}

# 照合の信頼度。小さいほど信頼できる。同じカードに複数 item があるときは、信頼度が高いほうを採用する
TIER_AGREE = 0  # 名前表記と cardMaster の (series, 番号) が一致
TIER_NAME = 1  # 名前表記だけで決定（cardMaster は他セットを指す比較用 item）。カード名の検算が必須
TIER_TOP = 2   # トップレベル seriesCode/modelNumber（M7 の cardMaster:null 行）。完全一致＋名前検算が必須
TIER_CM = 3    # 名前表記がなく cardMaster だけで決定。カード名の検算が必須


def parse_name_tag(name: str) -> tuple[str, int] | None:
    s = unicodedata.normalize("NFKC", name or "").strip()
    m = NAME_TAG_RE.search(s)
    if not m:
        return None
    series = m.group(1).upper()
    series = SERIES_TAG_ALIAS.get(series, series)
    return series, int(m.group(2))


def parse_soubapro_item(item: dict) -> dict | None:
    """API の item 1件 → 照合に必要な項目。価格がなければ None。
    tag_* は item.name 末尾の表記、top_* はトップレベル seriesCode/modelNumber
    （2026-12-17 実応答: M7 行は cardMaster:null で素の名前や
    "メガルカリオZex (MUR) {114/078} [M7/ハドウシーカー] [MEGA]" 形のため、
    ここを捨てると no_key になる）、cm_* は cardMaster の (series, 番号)。
    1円等の極低価格行も実在する。捏造扱いも無条件の美化もせず、API値の
    まま既存規則で扱う: 初回はそのまま入り、前回1,000円未満は急変基準に
    ならないので後日の本来価格も止まらない。前回1,000円以上からの
    10倍超の急変だけ is_suspicious で未適用・前回保持になる。"""
    if not isinstance(item, dict):
        return None
    price = parse_yen(item.get("highestPriceYen"))
    if price is None:
        return None
    cm = item.get("cardMaster") or {}
    name = str(item.get("name") or "")
    tag = parse_name_tag(name)
    return {
        "name": name,
        "price": price,
        "tag_series": tag[0] if tag else None,
        "tag_num": tag[1] if tag else None,
        "top_series": str(item.get("seriesCode") or "").upper() or None,
        "top_num": card_num(item.get("modelNumber")),
        "cm_series": str(cm.get("seriesCode") or "").upper() or None,
        "cm_num": card_num(cm.get("modelNumber")),
    }


def fetch_soubapro_series(http: Http, series: str, dump_dir: Path | None) -> list[dict] | None:
    """1セット分を offset でページングして取得。通信失敗なら None（そのセットは前回値を保持）。
    v1.2：ここではセットで絞り込まない（比較用 item の判定は resolve_item で行う）"""
    out: list[dict] = []
    offset = 0
    for page in range(MAX_PAGES_PER_SET):
        qs = urllib.parse.urlencode({
            "q": SOUBAPRO_QUERY.format(series=series),
            "limit": SOUBAPRO_LIMIT,
            "offset": offset,
            "qualificationKind": SOUBAPRO_QUALIFICATION,
        })
        doc = http.get_json(f"{SOUBAPRO_API}?{qs}")
        if doc is None:
            # ページ途中（2ページ目以降）の失敗でも部分データは採用しない。
            # セット失敗として扱い、そのセットは前回値を保持する（Codexレビュー対応）
            if page > 0:
                log(f"  {series}: {page + 1}ページ目の取得に失敗 → 部分データを破棄し、セット失敗として扱います")
            return None
        if dump_dir is not None:
            dump_dir.mkdir(parents=True, exist_ok=True)
            (dump_dir / f"soubapro_{series}_{offset:05d}.json").write_text(
                json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        items, total = _api_items(doc)
        for it in items:
            p = parse_soubapro_item(it)
            if p:
                out.append(p)
        offset += len(items)
        if len(items) < SOUBAPRO_LIMIT or (total is not None and offset >= total):
            break
    else:
        # ページ上限（30）に達したのに終わらなかった → 全部取れていないので完了扱いにしない。
        # 部分データを破棄して None を返し、セット失敗として扱う（Claudeレビュー対応、2026-12-02、v1.2.2）
        log(f"  {series}: ページ上限 {MAX_PAGES_PER_SET} に達 → 部分データを破棄し、セット失敗として扱います")
        return None
    return out


def _name_ok(master_name: str, item_name: str) -> bool:
    """カード名の検算：item.name（"タマタマ C [ポケモンカード151] SV2a 102/165"）がマスター名で始まるか"""
    mn, inn = norm_name(master_name), norm_name(item_name)
    return bool(mn) and inn.startswith(mn)


# バリアント誤採用ガード（狭い版、v1.2.4）で「レアリティ表記」として扱い、
# バリアント修飾とみなさない（）括弧の中身
RARITY_PARENS = {"SAR", "SR", "UR", "HR", "RRR", "RR", "R", "U", "C", "AR", "SEC", "SSR",
                 "CSR", "CHR", "SSP", "SP", "H", "SA", "SR仕様", "HR仕様",
                 "MUR"}  # MEGA期 "(MUR)" はバリアント修飾ではなくレアリティ


def _item_base_name(name: str) -> str:
    """item 名から型番表記・[セット名]・{番号} を除いた残り（NFKC 済み）"""
    s = unicodedata.normalize("NFKC", name or "").strip()
    m = NAME_TAG_RE.search(s)
    if m:
        s = s[:m.start()]
    s = re.sub(r"\[[^\]]*\]", "", s)
    s = re.sub(r"\{[^}]*\}", "", s)
    return s


def _paren_contents(s: str) -> list[str]:
    """（）括弧書きの中身の一覧"""
    s = unicodedata.normalize("NFKC", s or "")
    return re.findall(r"[(（]([^()（）]*)[)）]", s)


def _name_core(s: str) -> str:
    """（）括弧書きを全て除いた名前の核（空白は圧縮）"""
    s = re.sub(r"[(（][^()（）]*[)）]", "", s or "")
    return " ".join(s.split())


def _is_promo_series(series: str | None) -> bool:
    """プロモシリーズか（ID 接頭辞から機械的に判定："P"、または "-P" で終わる。例：SV-P、SM-P、L-P）"""
    return bool(series) and (series == "P" or series.endswith("-P"))


def variant_blocked(item_name: str, m: dict) -> bool:
    """バリアント誤採用ガード（狭い版）：item が「通常版マスターに対するバリアント違い」と
    判断できる場合だけ True を返す。
    判定：item 名（型番表記・[セット名]・{番号} を除いた残り）とマスター名について、
    括弧書きを除いた核が一致するのに、item 側にだけマスター名に無い（）修飾
    （レアリティ括弧は除く）が付いている場合に True。
    名前の核自体が違う item はこのガードの対象外（従来の照合ロジックに任せる）。
    プロモ免除（マスター名とシリーズからのみ機械的に判定し、個別リストは使わない）：
    マスター名自体に（）修飾が含まれる場合、またはプロモシリーズのマスターには適用しない"""
    if _paren_contents(m["name"]) or _is_promo_series(m["series"]):
        return False
    base = _item_base_name(item_name)
    t = " ".join(unicodedata.normalize("NFKC", m["name"] or "").split())
    if _name_core(base) != _name_core(t):
        return False
    master_parens = _paren_contents(t)
    extra = [p for p in _paren_contents(base)
             if p not in master_parens and p not in RARITY_PARENS]
    return bool(extra)


def resolve_item(r: dict, series: str, idx, master,
                 known_series: set[str]) -> tuple[str | None, int | None, str]:
    """item 1件 → (masterId, 信頼度, 理由)。
    決め方：
    1) 名前表記あり ＆ cardMaster と一致            → TIER_AGREE（カード名の検算なし）
    2) 名前表記あり ＆ cardMaster が別カードを指す   → TIER_NAME（カード名の検算が通ったときだけ）
    3) 名前表記なし・トップレベル seriesCode/modelNumber あり
                                                     → TIER_TOP（シリーズ完全一致＋名前検算）
    4) それもなし                                    → cardMaster で TIER_CM（カード名の検算が通ったときだけ）
    名前表記のセット記号がマスターに存在しない場合は、読み違いとみなして 3) 以降に回す。
    名前表記がある item の既存判定は変えない。表記が無くトップレベルと
    cardMaster が矛盾する item は key_conflict で捨てる（比較用 item の
    混入を新キーで増やさない）。
    いずれも、決まった series が検索中のセットと完全一致しなければ採用しない
    （SM7 を M7 に入れない。他セットの価格は、そのセットの回で取る）"""
    if r["tag_series"] is not None and r["tag_series"] not in known_series:
        r = dict(r, tag_series=None, tag_num=None)  # マスターにないセット記号 = 表記の読み違い → 表記なし扱い
    top = (r.get("top_series"), r.get("top_num"))
    top = top if top[0] is not None and top[1] is not None else None
    cm = (r["cm_series"], r["cm_num"])
    cm = cm if cm[0] is not None and cm[1] is not None else None
    if r["tag_series"] is not None:
        key_series, key_num = r["tag_series"], r["tag_num"]
        tier = TIER_AGREE if cm == (key_series, key_num) else TIER_NAME
    elif top is not None:
        if cm is not None and cm != top:
            return None, None, "key_conflict"
        (key_series, key_num), tier = top, TIER_TOP
    elif cm is not None:
        (key_series, key_num), tier = cm, TIER_CM
    else:
        return None, None, "no_key"
    if key_series != series:
        return None, None, "other_series"
    cands = idx.get((key_series, key_num), [])
    if not cands:
        return None, None, "unmatched"
    # バリアント誤採用ガード（狭い版、v1.2.4）：バリアント違いと判断できる item だけを
    # 候補から弾く。候補の順位付け・フォールバックより前に適用する。
    # 弾かれた結果、候補が無ければ未一致として扱う
    cands = [c for c in cands if not variant_blocked(r["name"], master[c])]
    if not cands:
        return None, None, "name_check_fail"
    if tier != TIER_AGREE or len(cands) > 1:
        hit = [c for c in cands if _name_ok(master[c]["name"], r["name"])]
        if len(hit) != 1:
            return None, None, "name_check_fail" if len(cands) == 1 else "ambiguous"
        return hit[0], tier, "ok"
    return cands[0], tier, "ok"


def fetch_tcgpro(http: Http, idx, master, meta, today: dt.date,
                 only_series: set[str] | None, dump_dir: Path | None,
                 dry_run: bool = False) -> tuple[dict[str, int], dict]:
    """全セットを取得 → ({masterId: 買取価格}, 集計)"""
    prices: dict[str, int] = {}
    st = {"series": 0, "series_failed": 0, "series_empty": 0, "api_items": 0, "matched": 0,
          "by_agree": 0, "by_name": 0, "by_top": 0, "by_cm": 0,
          "other_series": 0, "unmatched": 0, "name_check_fail": 0, "ambiguous": 0, "no_key": 0, "key_conflict": 0,
          "dup_same": 0, "dup_lower_tier": 0, "conflict": 0, "coverage_drop": 0,
          "master_not_found": 0}
    samples: dict[str, list[str]] = {}

    def sample(kind: str, text: str):
        lst = samples.setdefault(kind, [])
        if len(lst) < 8:
            lst.append(text)

    known_series = {m["series"] for m in master.values() if m["series"]}
    sm = meta.setdefault("sources", {}).setdefault("tcgpro", {}).setdefault("series", {})
    # 処理順は「前回取得日が古い順」（v1.2.5、Claude 条件）。最終取得日は prices-meta の
    # sources.tcgpro.series.<code>.at（日付文字列、辞書順＝時系列順）。at が無いセットは
    # 最古扱いで先頭。同日のセット間はシリーズ名順で決定的に並べる。時間上限で打ち切られても、
    # 翌日は未取得の古いセットから続きを取れる（従来の名前順では後ろのセットが毎回残り得た）。
    all_series = sorted(known_series, key=lambda s: (sm.get(s, {}).get("at") or "", s))
    if only_series:
        all_series = [s for s in all_series if s in only_series]
    audit = None
    if dump_dir is not None:
        dump_dir.mkdir(parents=True, exist_ok=True)
        # ドライランでは本番の照合ログを上書きしない（Codexレビュー対応）
        audit_name = "soubapro_resolve.dryrun.jsonl" if dry_run else "soubapro_resolve.jsonl"
        audit = (dump_dir / audit_name).open("w", encoding="utf-8")

    for n, series in enumerate(all_series, 1):
        if http.out_of_time():
            log(f"  tcgpro: 時間上限のため残り {len(all_series) - n + 1} セットは見送り")
            break
        rows = fetch_soubapro_series(http, series, dump_dir)
        st["series"] += 1
        if rows is None:
            st["series_failed"] += 1
            continue
        if not rows:
            st["series_empty"] += 1  # API 未収録のセット（例: M7 ハドウシーカー）
            continue
        st["api_items"] += len(rows)
        best: dict[str, tuple[int, int]] = {}  # masterId → (信頼度, 価格)
        conflicted: set[str] = set()
        for r in rows:
            mid, tier, why = resolve_item(r, series, idx, master, known_series)
            if audit:
                audit.write(json.dumps({"series": series, "name": r["name"], "price": r["price"],
                                       "tag": [r["tag_series"], r["tag_num"]],
                                       "top": [r.get("top_series"), r.get("top_num")],
                                       "cm": [r["cm_series"], r["cm_num"]],
                                       "mid": mid, "tier": tier, "why": why}, ensure_ascii=False) + "\n")
            if mid is None:
                st[why] += 1
                if why in ("name_check_fail", "unmatched", "no_key", "ambiguous"):
                    sample(why, f"{r['name']}（tag={r['tag_series']} {r['tag_num']} / cm={r['cm_series']} {r['cm_num']}）")
                continue
            if mid in best:
                bt, bp = best[mid]
                if tier > bt:  # 既に信頼度の高い item がある → こちらは捨てる
                    st["dup_lower_tier"] += 1
                    continue
                if tier == bt:
                    if bp == r["price"]:
                        st["dup_same"] += 1
                    else:  # 同じ信頼度で価格が違う → どちらも信じない
                        st["conflict"] += 1
                        conflicted.add(mid)
                        sample("conflict", f"{mid}: {bp} / {r['price']}（{r['name']}）")
                    continue
                st["dup_lower_tier"] += 1  # 新しい item のほうが信頼度が高い → 置き換え
                conflicted.discard(mid)
            best[mid] = (tier, r["price"])
        got: dict[str, int] = {}
        for mid, (tier, price) in best.items():
            if mid in conflicted:
                continue  # 価格が食い違ったカードは前回値を保持
            got[mid] = price
            st[("by_agree", "by_name", "by_top", "by_cm")[tier]] += 1
        # マスターにあるのに API から1件も取れなかったカード（未収録 or 照合漏れ）
        missing = [mid for mid, m in master.items() if m["series"] == series and mid not in got
                   and mid not in conflicted]
        st["master_not_found"] += len(missing)
        for mid in missing[:3]:
            sample("master_not_found", f"{mid} {master[mid]['name']}")

        prev = sm.get(series, {}).get("matched", 0)
        if prev >= COVERAGE_MIN_PREV and len(got) < prev * COVERAGE_DROP:
            log(f"  !! tcgpro/{series}: 一致 {len(got)} 件（前回 {prev}）→ API の仕様変更を疑い、このセットは不採用")
            st["coverage_drop"] += 1
            continue
        sm[series] = {"matched": len(got), "at": today.isoformat()}
        prices.update(got)
        st["matched"] += len(got)
        n_master = sum(1 for m in master.values() if m["series"] == series)
        if n % 10 == 0 or only_series:
            log(f"  tcgpro: {n}/{len(all_series)} {series} 一致 {len(got)}/{n_master} 件")

    if audit:
        audit.close()
    for kind, lst in samples.items():
        for s in lst:
            log(f"  [{kind}] {s}")
    return prices, st


# ============================================================================
# スニダン（要実測：ページの作りを確認してから本番で有効にする）
# ============================================================================

def _find_json_blobs(text: str) -> list:
    blobs = []
    m = re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.S)
    if m:
        try:
            blobs.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            pass
    for m in re.finditer(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', text, re.S):
        try:
            blobs.append(json.loads(m.group(1)))
        except json.JSONDecodeError:
            pass
    return blobs


def parse_snidan_item(text: str) -> dict:
    """スニダン商品ページ → {"lowest": n|None, "cond": {"A": {"p": n, "n": k}}}"""
    res: dict = {"lowest": None, "cond": {}}
    for blob in _find_json_blobs(text):  # 1) JSON-LD の offers.lowPrice
        stack = [blob]
        while stack:
            o = stack.pop()
            if isinstance(o, dict):
                if "lowPrice" in o and res["lowest"] is None:
                    res["lowest"] = parse_yen(o["lowPrice"])
                stack.extend(o.values())
            elif isinstance(o, list):
                stack.extend(o)
    if res["lowest"] is None:
        m = re.search(SNIDAN_RULES["lowest"], text)
        if m:
            res["lowest"] = parse_yen(m.group(1))
    plain = strip_tags(text)  # 2) 状態別（別 API で読み込まれている可能性が高い）
    for m in re.finditer(SNIDAN_RULES["cond_block"], plain, re.S):
        g, body = m.group(1), m.group(2)[:400]
        pm = re.search(SNIDAN_RULES["cond_price"], body)
        cm = re.search(SNIDAN_RULES["cond_count"], body)
        if pm:
            res["cond"][g] = {"p": parse_yen(pm.group(1)), "n": int(cm.group(1)) if cm else 0}
    res["cond"] = {g: v for g, v in res["cond"].items() if g in COND_GRADES and v["p"]}
    return res


def snidan_pid(v) -> str | None:
    """snidan-map の値（ID または https://snkrdunk.com/apparels/{id} 形式の URL）→ ID"""
    if v is None:
        return None
    if isinstance(v, dict):
        v = v.get("product_id") or v.get("product_url")
    m = re.search(r"(\d+)\s*/?\s*$", str(v))
    return m.group(1) if m else None


def snidan_targets(snidan_map: dict, old_items: dict, watch: set, today: dt.date) -> list[str]:
    """watchlist・高額・未価格は毎日、それ以外は7日で一巡。上限 MAX_SNIDAN_REQ 件"""
    shard = today.toordinal() % 7
    daily, rot = [], []
    for mid in snidan_map:
        cur = old_items.get(mid, {})
        val = max(cur.get("buyback") or 0, cur.get(SNIDAN_LOWEST_FIELD) or 0)
        if mid in watch or val >= HIGH_VALUE or not cur:
            daily.append((val, mid))
        elif stable_shard(f"snidan:{mid}") == shard:
            rot.append((val, mid))
    daily.sort(reverse=True)
    rot.sort(reverse=True)
    return [m for _, m in daily + rot][:MAX_SNIDAN_REQ]


def fetch_snidan(http: Http, targets: list[str], snidan_map: dict,
                 dump_dir: Path | None) -> tuple[dict, dict]:
    res: dict[str, dict] = {}
    st = {"targets": len(targets), "ok": 0, "fail": 0, "empty": 0}
    for i, mid in enumerate(targets):
        if http.out_of_time():
            log(f"  snidan: 時間上限のため残り {len(targets) - i} 件は見送り")
            break
        pid = snidan_map[mid]
        text = http.get(SNIDAN_ITEM_URL.format(pid=pid))
        if text is None:
            st["fail"] += 1
            continue
        if dump_dir is not None and i < 5:
            dump_dir.mkdir(parents=True, exist_ok=True)
            (dump_dir / f"snidan_{pid}.html").write_text(text, encoding="utf-8")
        p = parse_snidan_item(text)
        if p["lowest"] is None and not p["cond"]:
            st["empty"] += 1
            continue
        res[mid] = p
        st["ok"] += 1
    return res, st


# ============================================================================
# マージ（前回値を保持する）
# ============================================================================

def is_suspicious(old: int | None, new: int) -> bool:
    """前回1,000円以上のときだけ10倍超・1/10未満を急変とする。

    前回なし／1,000円未満は基準にしない。1円等の仮置き・極低価格が一度
    入ると本来価格が「10倍超」になって永久に適用されなくなるためで、
    新値の大きさは判定条件に入れない。逆向き（前回1,000円以上→1円等）は
    1/10未満として止まり、前回値が保持される。ちょうど10倍・ちょうど1/10は
    従来どおり急変ではない（「超」／「未満」）。"""
    if not old or old < SUSPICIOUS_MIN_YEN:
        return False
    r = new / old
    return r > SUSPICIOUS_RATIO or r < 1 / SUSPICIOUS_RATIO


def merge(old_items: dict, buyback: dict[str, int], snidan: dict[str, dict],
         meta_items: dict, today: dt.date) -> tuple[dict, dict]:
    items = copy.deepcopy(old_items)
    st = {"changed_cards": 0, "fields_updated": 0, "suspicious": 0,
          "buyback_same": 0, "buyback_changed": 0, "buyback_new": 0}
    d = today.isoformat()
    suspicious_log: list[str] = []
    change_log: list[tuple[int, str]] = []
    touched: set[str] = set()

    def setf(mid, key, new) -> bool:
        cur = items.setdefault(mid, {})
        old = cur.get(key)
        if is_suspicious(old, new):
            st["suspicious"] += 1
            suspicious_log.append(f"{mid}.{key}: {old} → {new}")
            return False
        meta_items.setdefault(mid, {})[key] = d
        if old == new:
            if key == "buyback":
                st["buyback_same"] += 1
            return False
        if key == "buyback":
            st["buyback_new" if old is None else "buyback_changed"] += 1
        if old is not None:
            change_log.append((abs(new - old), f"{mid}: {old:,} → {new:,}"))
        cur[key] = new
        st["fields_updated"] += 1
        touched.add(mid)
        return True

    for mid, v in buyback.items():
        setf(mid, "buyback", v)

    for mid, p in snidan.items():
        if p["lowest"]:
            setf(mid, SNIDAN_LOWEST_FIELD, p["lowest"])
        if p["cond"]:  # 取れたグレードだけ上書きし、ほかは前回値を残す
            cur = items.setdefault(mid, {})
            cond = dict(cur.get("cond") or {})
            before = json.dumps(cond, sort_keys=True)
            for g, v in p["cond"].items():
                old_p = (cond.get(g) or {}).get("p")
                if is_suspicious(old_p, v["p"]):
                    st["suspicious"] += 1
                    suspicious_log.append(f"{mid}.cond.{g}: {old_p} → {v['p']}")
                    continue
                cond[g] = {"p": v["p"], "n": v["n"]}
            if json.dumps(cond, sort_keys=True) != before:
                cur["cond"] = cond
                st["fields_updated"] += 1
                touched.add(mid)
            meta_items.setdefault(mid, {})["cond"] = d

    # 中身が空のまま残ったエントリ（急変で弾かれた新規など）は作らない
    for mid in [m for m, v in items.items() if not v and m not in old_items]:
        del items[mid]

    st["changed_cards"] = len(touched)
    for line in suspicious_log[:30]:
        log(f"  要確認（未適用）: {line}")
    if len(suspicious_log) > 30:
        log(f"  …ほか {len(suspicious_log) - 30} 件")
    for _, line in sorted(change_log, reverse=True)[:10]:
        log(f"  買取の変化（差の大きい順）: {line}")
    return items, st


# ============================================================================
# メイン
# ============================================================================

def write_step_summary(lines: list[str]) -> None:
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="価格の自動取得（日次）")
    ap.add_argument("--dry-run", action="store_true", help="取得とマージはするが書き込まない")
    ap.add_argument("--only", choices=["tcgpro", "snidan"], action="append",
                    help="指定した取得元だけ実行（複数指定可。既定は tcgpro のみ）")
    ap.add_argument("--series", help="取得するセットを限定（例: SV2A,SV8A）")
    ap.add_argument("--limit-snidan", type=int, help="スニダン件数の上限（動作確認用）")
    ap.add_argument("--dump", help="API／ページの生レスポンスを保存するディレクトリ（動作確認用）")
    ap.add_argument("--date", help="ローテーション計算に使う日付 YYYY-MM-DD（テスト用）")
    ap.add_argument("--strict", action="store_true", help="全体失敗時に exit 1（既定は exit 0 + ::error::）")
    a = ap.parse_args(argv)

    today = today_jst(a.date)
    # スニダンはパーサ未確定のため、明示しない限り動かさない
    sources = a.only or ["tcgpro"]
    only_series = {s.strip().upper() for s in a.series.split(",")} if a.series else None
    dump_dir = Path(a.dump) if a.dump else None
    if dump_dir is not None:
        # --dump の保存先が data/ 配下なら、取得開始前にエラーで停止する（Claudeレビュー対応、v1.2.2）。
        # 生ダンプや照合ログが data/ に紛れ込んでコミットされるのを防ぐ。
        try:
            _dump_resolved = dump_dir.resolve()
            _data_resolved = DATA.resolve()
        except OSError:
            _dump_resolved = dump_dir.absolute()
            _data_resolved = DATA.absolute()
        if _dump_resolved == _data_resolved or _data_resolved in _dump_resolved.parents:
            print(f"::error::--dump の保存先が data/ 配下です: {a.dump}", flush=True)
            return 1
    log(f"開始 date={today} sources={sources} series={sorted(only_series) if only_series else '全セット'} "
        f"dry_run={a.dry_run}")

    prices_doc = load_json(PRICES_PATH, {"items": {}})
    old_items = prices_doc.get("items", {})
    meta = load_json(META_PATH, {"version": 1, "sources": {}, "items": {}})
    master = load_master()
    idx = build_index(master)
    snidan_map = {}
    for k, v in load_json(SNIDAN_MAP_PATH, {}).items():
        pid = snidan_pid(v)
        if pid and str(k) in master:
            snidan_map[str(k)] = pid
    watch = set(map(str, load_json(WATCHLIST_PATH, [])))
    n_series = len({m["series"] for m in master.values() if m["series"]})
    log(f"マスター singles {len(master)} 件（{n_series} セット）/ 既存価格 {len(old_items)} 件 / "
        f"snidan-map {len(snidan_map)} 件 / watchlist {len(watch)} 件")

    http = Http(deadline=time.monotonic() + TIME_BUDGET_SEC)
    stats: dict[str, dict] = {}
    buyback: dict[str, int] = {}
    snidan_res: dict = {}

    if "tcgpro" in sources:
        log("--- tcgpro（api.soubapro.com）---")
        buyback, stats["tcgpro"] = fetch_tcgpro(http, idx, master, meta, today, only_series, dump_dir,
                                                 a.dry_run)
        log(f"  tcgpro: {stats['tcgpro']}")

    if "snidan" in sources:
        log("--- snidan ---")
        tg = snidan_targets(snidan_map, old_items, watch, today)
        if a.limit_snidan:
            tg = tg[:a.limit_snidan]
        snidan_res, stats["snidan"] = fetch_snidan(http, tg, snidan_map, dump_dir)
        log(f"  snidan: {stats['snidan']}")

    new_items, mst = merge(old_items, buyback, snidan_res, meta.setdefault("items", {}), today)

    total_ok = sum(h["ok"] for h in http.stats.values())
    got = len(buyback) + len(snidan_res)
    elapsed = time.monotonic() - T0
    summary = [
        "### fetch_prices",
        f"- 日付: {today}  所要時間: {elapsed / 60:.1f} 分",
        f"- 取得できたカード（延べ）: {got} 件 / 値が変わったカード: {mst['changed_cards']} 件 / "
        f"更新項目: {mst['fields_updated']} / 急変で未適用: {mst['suspicious']}",
        f"- 買取: 前回と同じ {mst['buyback_same']} / 変化 {mst['buyback_changed']} / 新規 {mst['buyback_new']}",
    ]
    for host, h in http.stats.items():
        summary.append(f"- {host}: リクエスト {h['req']} / 成功 {h['ok']} / 失敗 {h['fail']} / robots拒否 {h['blocked']}")
    for k, v in stats.items():
        summary.append(f"- {k}: {json.dumps(v, ensure_ascii=False)}")
    for line in summary:
        log(line)
    if not a.dry_run:
        write_step_summary(summary)  # ドライランでは GITHUB_STEP_SUMMARY へ追記しない（Codexレビュー対応）

    if total_ok == 0 or got == 0:
        print("::error::fetch_prices: 1件も取得できませんでした。prices.json は書き換えていません。", flush=True)
        return 1 if a.strict else 0

    if a.dry_run:
        log("dry-run のため書き込みません")
        return 0

    prices_doc["items"] = new_items  # items 以外のトップレベルキーはそのまま残す
    if new_items != old_items:
        atomic_write_json(PRICES_PATH, prices_doc)
        log(f"書き込み: {PRICES_PATH.relative_to(ROOT)}")
    else:
        log("価格に変化なし（prices.json は書き換えません）")
    meta["last_run"] = dt.datetime.now(JST).isoformat(timespec="seconds")
    atomic_write_json(META_PATH, meta)
    return 0


if __name__ == "__main__":
    sys.exit(main())
