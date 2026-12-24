/* ポケカシステム index.html 検証ハーネス（node + DOMスタブ）
 * 使い方: node harness/audit-fix-harness.js [対象index.html]
 * - 対象ファイルに対して全チェック（従来相当＋監査修正ラウンド1・2＋遅延読み込みの新規チェック）を実行する
 * - 2026-12-04: 抽選代行確認タブ（Phase 5）のチェックを追加
 * - 2026-12-10: ワンピ ¥10固定＋OCR写真登録のワンピ対応（Phase 8）を追加
 * - 2026-12-10: Claude監査（追補バッチ）必須5件の確認（Phase 9）を追加：
 *   固定¥10のシングル限定／損益からの除外／価格順ソートでの価格なし扱い／
 *   OCRの端末内処理の静的確認／OCR候補の別版併記と非自動選択
 * - 2026-12-09: デュエマ機能を撤去（ユーザー決定）。DM推定価格（旧Phase 6）のチェックは削除し、
 *   撤去の確認と台帳データ保持のチェック（Phase 7）に置き換えた。DM関連の旧チェック
 *   （タブ・検索・手入力・XSS等）も撤去前提に合わせて削除・変更した
 * - あわせて work-backups/index-backup-20261203-audit-fix.html（修正前）でもポケカ画面だけを
 *   同一フィクスチャで描画し、出力がバイト単位で一致すること（ポケカ回帰なし）を確認する
 */
"use strict";
const fs = require("fs");
const path = require("path");
const vm = require("vm");

/* 配置は2通りに対応する：pokeka-system/harness/（開発用）と package/tests/（リポジトリ同梱用）。
   package/tests/ から実行した場合は package/ 自身を、harness/ から実行した場合は ../package を対象にする */
const PKG = fs.existsSync(path.join(__dirname, "..", "data", "master.json"))
  ? path.join(__dirname, "..")
  : path.join(__dirname, "..", "package");
const TARGET = process.argv[2] || path.join(PKG, "index.html");
const BACKUP = path.join(PKG, "..", "work-backups", "index-backup-20261203-audit-fix.html");

/* ---------- データ読み込み（フィクスチャ決定用） ---------- */
const master = JSON.parse(fs.readFileSync(path.join(PKG, "data/master.json"), "utf8"));
const prices = JSON.parse(fs.readFileSync(path.join(PKG, "data/prices.json"), "utf8"));
const pricedSingle = master.singles.find(s => prices.items[s.id] && prices.items[s.id].buyback != null);
const unpricedSingle = master.singles.find(s => !prices.items[s.id]);
const firstPack = master.packs[0];

/* ---------- DOMスタブ ---------- */
const unesc = s => String(s).replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, "&");
const camel = s => s.replace(/-([a-z])/g, (_, c) => c.toUpperCase());
const stripTags = s => String(s).replace(/<[^>]*>/g, "");

function parseAttrs(attrStr) {
  const attrs = {};
  const re = /([\w-]+)="([^"]*)"/g;
  let m;
  while ((m = re.exec(attrStr))) attrs[m[1]] = unesc(m[2]);
  return attrs;
}
function matchSel(tag, attrs, sel) {
  const dm = sel.match(/^\[data-([\w-]+)\]$/);
  if (dm) return ("data-" + dm[1]) in attrs;
  if (sel === "img.pk-thumb") return tag === "img" && (attrs.class || "").split(/\s+/).includes("pk-thumb");
  return tag === sel.toLowerCase();
}
function queryAll(html, sel) {
  const out = [];
  const re = /<([a-zA-Z0-9]+)((?:[^>"']|"[^"]*")*)>/g;
  let m;
  while ((m = re.exec(html))) {
    const tag = m[1].toLowerCase();
    const attrs = parseAttrs(m[2]);
    if (!matchSel(tag, attrs, sel)) continue;
    const el = new El(tag);
    for (const k in attrs) if (k.startsWith("data-")) el.dataset[camel(k.slice(5))] = attrs[k];
    el._qtyEl = new El("span");
    el._closest = { querySelector: () => el._qtyEl };
    out.push(el);
  }
  return out;
}

class El {
  constructor(tag) {
    this.tagName = (tag || "div").toUpperCase();
    this.id = "";
    this._html = "";
    this._text = null;
    this.value = "";
    this.dataset = {};
    this.style = {};
    this._listeners = {};
    this._classes = new Set();
    this._closest = null;
    this._qtyEl = null;
    const self = this;
    this.classList = {
      add: (...cs) => cs.forEach(c => self._classes.add(c)),
      remove: (...cs) => cs.forEach(c => self._classes.delete(c)),
      toggle: (c, force) => { const f = force === undefined ? !self._classes.has(c) : !!force; f ? self._classes.add(c) : self._classes.delete(c); return f; },
      contains: c => self._classes.has(c)
    };
  }
  set innerHTML(v) { this._html = String(v); this._text = null; }
  get innerHTML() { return this._html; }
  set textContent(v) { this._text = String(v); this._html = ""; }
  get textContent() { return this._text !== null ? this._text : stripTags(this._html); }
  addEventListener(ev, fn) { (this._listeners[ev] ||= []).push(fn); }
  fire(ev) { (this._listeners[ev] || []).slice().forEach(f => f({ target: this })); }
  click() { this.fire("click"); }
  querySelectorAll(sel) {
    /* 同じ innerHTML に対する再クエリでは同一インスタンスを返す（アプリが付けたイベントリスナをハーネス側からも叩けるように） */
    if (!this._qc) this._qc = new Map();
    const key = sel + "\n" + this._html;
    if (!this._qc.has(key)) this._qc.set(key, queryAll(this._html, sel));
    return this._qc.get(key);
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest() { return this._closest; }
  scrollIntoView() {}
  appendChild() {}
  remove() {}
  replaceWith() {}
}

function buildDocument(html) {
  const byId = new Map();
  const re = /<([a-zA-Z0-9]+)((?:[^>"']|"[^"]*")*)>/g;
  let m;
  while ((m = re.exec(html))) {
    const attrs = parseAttrs(m[2]);
    if (!attrs.id || byId.has(attrs.id)) continue;
    const el = new El(m[1]);
    el.id = attrs.id;
    if (attrs.class) attrs.class.split(/\s+/).filter(Boolean).forEach(c => el._classes.add(c));
    if (attrs.value !== undefined) el.value = attrs.value;
    byId.set(attrs.id, el);
  }
  const defaults = { "f-type": "single", "f-condition": "美品", "f-grade": "", "f-shrink": "", "q-type": "", "q-grade": "", "q-pl": "", "f-qty": "1", "op-m-qty": "1", "lot-area": "", "my-area": "" };
  for (const k in defaults) if (byId.has(k) && byId.get(k).value === "") byId.get(k).value = defaults[k];
  const navButtons = ["home", "ledger", "lottery", "packs"].map((v, i) => { const b = new El("button"); b.dataset.view = v; if (i === 0) b._classes.add("active"); return b; });
  const titleTabs = ["pokeka", "onepiece"].map((v, i) => { const b = new El("div"); b.dataset.title = v; if (i === 0) b._classes.add("active"); return b; });
  const periodBtns = ["7", "30", "0"].map((v, i) => { const b = new El("button"); b.dataset.p = v; if (i === 1) b._classes.add("active"); return b; });
  const doc = {
    body: new El("body"),
    getElementById(id) { if (!byId.has(id)) { const el = new El("div"); el.id = id; byId.set(id, el); } return byId.get(id); },
    querySelectorAll(sel) {
      if (sel === "nav button") return navButtons;
      if (sel === ".title-tab") return titleTabs;
      if (sel === "#period-seg button") return periodBtns;
      /* 台帳の削除ボタンは #ledger-list の中にある。アプリが付けたリスナを叩けるよう、
         要素側のキャッシュ済みインスタンスをそのまま返す */
      if (sel === "[data-del]") { const ll = byId.get("ledger-list"); return ll ? ll.querySelectorAll(sel) : []; }
      return [];
    },
    querySelector(sel) {
      if (sel === "nav button.active") return navButtons.find(b => b._classes.has("active")) || null;
      return null;
    },
    createElement(tag) { return new El(tag); },
    _byId: byId, _navButtons: navButtons, _titleTabs: titleTabs
  };
  return doc;
}

/* ---------- アプリ実行環境 ---------- */
async function boot(indexPath, seedAssets) {
  const html = fs.readFileSync(indexPath, "utf8");
  const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(x => x[1]);
  const document = buildDocument(html);
  const lsData = new Map();
  const localStorage = {
    getItem: k => (lsData.has(k) ? lsData.get(k) : null),
    setItem: (k, v) => lsData.set(k, String(v)),
    removeItem: k => lsData.delete(k),
    key: i => [...lsData.keys()][i] ?? null,
    get length() { return lsData.size; }
  };
  const pricedVal = prices.items[pricedSingle.id].buyback;
  localStorage.setItem("pk_assets", JSON.stringify(seedAssets));
  localStorage.setItem("pk_snapshots", JSON.stringify([
    { date: "2026-12-01", total: pricedVal * 2, items: { fix1: pricedVal * 2 } },
    { date: "2026-12-02", total: pricedVal * 2 + 500, items: { fix1: pricedVal * 2 + 500 } }
  ]));
  localStorage.setItem("pk_lottery", JSON.stringify({}));
  localStorage.setItem("pk_packs", JSON.stringify({ [firstPack.id]: 3 }));
  localStorage.setItem("pk_myArea", JSON.stringify(""));
  const sandbox = {
    console, setTimeout, clearTimeout, document, localStorage,
    navigator: {},
    location: { reload() { sandbox.__reloaded = true; } },
    alert(msg) { sandbox.__alerts.push(String(msg)); },
    confirm() { return sandbox.__confirm; },
    __confirm: true, __alerts: [], __reloaded: false, __lastBlob: null, __fetchCounts: {},
    URL: { createObjectURL() { return "blob:stub"; }, revokeObjectURL() {} },
    Blob: class { constructor(parts) { this.text = (parts || []).join(""); sandbox.__lastBlob = this; } },
    FileReader: class {
      readAsText(file) { this.result = file && file.__text; setTimeout(() => this.onload && this.onload(), 0); }
      readAsDataURL() { this.result = "data:stub"; setTimeout(() => this.onload && this.onload(), 0); }
    },
    fetch: async p => {
      const clean = String(p).split("?")[0];   // キャッシュ避けの ?t= は実ファイル解決から外す
      sandbox.__fetchCounts[clean] = (sandbox.__fetchCounts[clean] || 0) + 1;
      const fp = path.join(PKG, clean);
      if (!fs.existsSync(fp)) return { ok: false, json: async () => { throw new Error("404"); } };
      const txt = fs.readFileSync(fp, "utf8");
      return { ok: true, json: async () => JSON.parse(txt) };
    }
  };
  sandbox.window = sandbox;
  const ctx = vm.createContext(sandbox);
  for (const s of scripts) vm.runInContext(s, ctx);
  const ev = code => vm.runInContext(code, ctx);
  /* 起動完了の目印：ポケカマスター取得＋初期化処理の takeSnapshot まで進んだこと。
     OPマスターは遅延読み込みのため起動時点では未取得が正しい（旧版バックアップでも同じ条件で判定できる） */
  for (let i = 0; i < 100; i++) {
    await new Promise(r => setTimeout(r, 50));
    try { if (ev("MASTER.singles.length") > 0 && ev("snaps.length") >= 3) break; } catch (e) {}
  }
  return { ctx, ev, document, sandbox, localStorage, html };
}

/* ---------- チェック基盤 ---------- */
let pass = 0, fail = 0;
const failures = [];
function check(name, cond, extra) {
  if (cond) { pass++; console.log("PASS  " + name); }
  else { fail++; failures.push(name); console.log("FAIL  " + name + (extra ? " :: " + extra : "")); }
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

function pokekaFixture() {
  const base = { type: "single", condition: "美品", grade: "", cert: "", shrink: "", date: "", manual: "" };
  return [
    { ...base, id: "fix1", masterId: pricedSingle.id, name: pricedSingle.name, number: pricedSingle.number || "", rarity: pricedSingle.rarity || "", qty: 2, buy: 100 },
    { ...base, id: "fix2", masterId: unpricedSingle.id, name: unpricedSingle.name, number: unpricedSingle.number || "", rarity: unpricedSingle.rarity || "", qty: 1, buy: 0 }
  ];
}

/* ---------- ポケカ画面の出力キャプチャ（回帰比較用） ---------- */
function capturePokeka(app) {
  const d = app.document;
  d.getElementById("f-master-search").value = "ピカチュウ";
  app.ev("renderPicker()");
  return {
    totalValue: d.getElementById("total-value").textContent,
    totalPl: d.getElementById("total-pl").textContent,
    priceUpdated: d.getElementById("price-updated").textContent,
    ledgerHtml: d.getElementById("ledger-list").innerHTML,
    ledgerSummary: d.getElementById("ledger-summary").textContent,
    chartHtml: d.getElementById("chart").innerHTML,
    packHtml: d.getElementById("pack-list").innerHTML,
    pickerHtml: d.getElementById("f-picker").innerHTML
  };
}
const rowChunk = (html, marker) => (html.split('<div class="pk-row">').find(c => c.includes(marker)) || "");
const itemChunk = (html, marker) => (html.split('<div class="item">').find(c => c.includes(marker)) || "");

async function main() {
  const opPrices = JSON.parse(fs.readFileSync(path.join(PKG, "data/onepiece-prices.json"), "utf8"));
  const opItems = opPrices.items || opPrices;
  const opMaster = JSON.parse(fs.readFileSync(path.join(PKG, "data/onepiece-master.json"), "utf8"));
  const opUnpriced = opMaster.singles.find(s => !opItems[s.id]);
  /* OP価格まわりの期待値はデータ連動にする（毎朝の自動更新で価格・採用件数が動くため、
     固定値では検証しない。検証対象は「アプリがデータの値を正しく引いて表示する」配管） */
  const opPricedCount = Object.values(opItems).filter(p => p && (p.buyback != null || p.sale != null)).length;
  const opLuffyVal = opItems["op05-119"] && opItems["op05-119"].buyback;
  const opAsofRaw = opPrices.updated_at || "2026-12-03";
  const opAsofM = String(opAsofRaw).match(/^(\d{4})-(\d{2})-(\d{2})/);
  const opAsofLabel = opAsofM ? (opAsofM[1] + "年" + Number(opAsofM[2]) + "月" + Number(opAsofM[3]) + "日") : String(opAsofRaw);
  /* デュエマは撤去済みだが、マスターデータ（duel-master.json）は保持されている。
     台帳フィクスチャのID・名前を決めるためだけに読み込む（アプリはもう取得しない） */
  const dmMaster = JSON.parse(fs.readFileSync(path.join(PKG, "data/duel-master.json"), "utf8"));
  const promoNumbers = ["P-081", "P-082", "P-110", ...Array.from({ length: 14 }, (_, i) => "P-" + (136 + i))];

  /* ===== Phase 1: 対象ファイル・従来相当チェック ===== */
  const app = await boot(TARGET, pokekaFixture());
  const { ev, document: doc, sandbox } = app;
  const pricedVal = prices.items[pricedSingle.id].buyback;
  const yenF = n => "¥" + Math.round(n).toLocaleString("ja-JP");

  check("初期化: ポケカマスター読み込み完了", ev("MASTER.singles.length") === master.singles.length);
  check("遅延: 起動直後はOPマスター未取得", ev("OP_MASTER.singles.length") === 0);
  check("遅延: 起動時にOPマスター・DMデータを取得していない", (sandbox.__fetchCounts["data/onepiece-master.json"] || 0) === 0 && (sandbox.__fetchCounts["data/duel-master.json"] || 0) === 0 && (sandbox.__fetchCounts["data/duel-prices.json"] || 0) === 0, JSON.stringify(sandbox.__fetchCounts));
  check("遅延: OP価格は起動時に先読みされ、価格参照が効く", (sandbox.__fetchCounts["data/onepiece-prices.json"] || 0) === 1 && ev("priceOf({title:'onepiece', masterId:'op05-119', manual:''}).value") === opLuffyVal);
  check("初期化: 当日スナップショットが記録される", ev("snaps.length") >= 3);
  const capNew = capturePokeka(app);

  /* ポケカ描画 */
  check("ポケカ: ホーム合計が価格×数量で出る", doc.getElementById("total-value").textContent === yenF(pricedVal * 2), doc.getElementById("total-value").textContent);
  check("ポケカ: 価格データ日付が出る", doc.getElementById("price-updated").textContent === "価格データ: " + prices.updated_at);
  check("ポケカ: 含み損益に価格未取得1件が出る", doc.getElementById("total-pl").textContent.includes("価格未取得 1件"), doc.getElementById("total-pl").textContent);
  check("ポケカ: チャートに点が描かれる", doc.getElementById("chart").innerHTML.includes("<circle"));
  const circles = doc.getElementById("chart").querySelectorAll("circle");
  if (circles.length) circles[0].click();
  check("ポケカ: チャート点タップで内訳が出る", doc.getElementById("chart-detail").innerHTML.includes(pricedSingle.name));
  check("ポケカ: 台帳に品目と評価額が出る", doc.getElementById("ledger-list").innerHTML.includes(pricedSingle.name) && doc.getElementById("ledger-list").innerHTML.includes("評価 " + yenF(pricedVal * 2)));
  check("ポケカ: 台帳サマリが2件", doc.getElementById("ledger-summary").textContent.startsWith("2件"), doc.getElementById("ledger-summary").textContent);
  check("ポケカ: バラパック一覧と個数が出る", doc.getElementById("pack-list").innerHTML.includes(firstPack.name) && doc.getElementById("pack-list").innerHTML.includes(">3<"));

  /* ピッカー */
  const pickerHtml = doc.getElementById("f-picker").innerHTML;
  check("ピッカー: 画像付き行が出る", pickerHtml.includes('<img class="pk-thumb"'));
  check("ピッカー: 現在価格が出る", pickerHtml.includes("現在価格 "));
  const pickBtn = doc.getElementById("f-picker").querySelectorAll("[data-pk-pick]")[0];
  const pickedId = pickBtn && pickBtn.dataset.pkPick;
  if (pickBtn) pickBtn.click();
  check("ピッカー: 「選ぶ」でフォームに反映される", !!pickedId && doc.getElementById("f-name").value === ev(`MASTER.singles.find(x=>x.id===${JSON.stringify(pickedId)}).name`));
  const before = ev("assets.length");
  const addBtn = doc.getElementById("f-picker").querySelectorAll("[data-pk-add]")[0];
  if (addBtn) addBtn.click();
  check("ピッカー: 「台帳に追加」でポケカ行（title無し）が増える", ev("assets.length") === before + 1 && ev("assets[assets.length-1].title") === undefined);

  /* 抽選 */
  check("抽選: 一覧が描画される", doc.getElementById("lottery-list").innerHTML.includes("data-lot"));
  check("抽選: ホームの締切間近枠が描画される", doc.getElementById("home-lotteries").innerHTML.length > 0);

  /* 遅延読み込み: OPタブ初回オープン */
  const opOpenPromise = ev('selectTitle("onepiece")');
  check("遅延: OPタブを開くと読み込み中表示が出る", doc.getElementById("op-count").textContent.includes("読み込み中"), doc.getElementById("op-count").textContent);
  await opOpenPromise;
  check("遅延: OPタブ初回オープンでマスターが読み込まれる", ev("OP_MASTER.singles.length") === opMaster.singles.length && (sandbox.__fetchCounts["data/onepiece-master.json"] || 0) === 1);
  await ev('selectTitle("onepiece")');
  check("遅延: OPタブ再選択ではマスターを再取得しない（使い回し）", (sandbox.__fetchCounts["data/onepiece-master.json"] || 0) === 1);

  /* 件数表示 */
  check("OP件数表示: 全件数・価格つき件数・固定¥10件数がデータと一致する", doc.getElementById("op-count").textContent.includes(opMaster.singles.length.toLocaleString("ja-JP") + "件") && doc.getElementById("op-count").textContent.includes("価格つき " + opPricedCount.toLocaleString("ja-JP") + "件") && doc.getElementById("op-count").textContent.includes("固定¥10 " + (opMaster.singles.length - opPricedCount).toLocaleString("ja-JP") + "件"), doc.getElementById("op-count").textContent);
  check("監査6: OPタブに価格の取得日が出て、updated_at の有無と文言（未組込の注記）が整合する", doc.getElementById("op-price-asof").textContent.includes(opAsofLabel) && (opPrices.updated_at ? !doc.getElementById("op-price-asof").textContent.includes("まだ含まれていません") : doc.getElementById("op-price-asof").textContent.includes("自動更新にはまだ含まれていません")), doc.getElementById("op-price-asof").textContent);

  /* タブ往復 */
  ev('selectTitle("onepiece")');
  check("タブ: ワンピで専用画面が出て共通navが隠れる", !doc.getElementById("title-onepiece").classList.contains("hidden") && doc.getElementById("main-nav").classList.contains("hidden"));
  ev('selectTitle("pokeka")');
  check("タブ: ポケカに戻るとnavとホームが復元される", !doc.getElementById("main-nav").classList.contains("hidden") && !doc.getElementById("view-home").classList.contains("hidden"));

  /* ワンピース従来動作 */
  doc.getElementById("op-search").value = "ルフィ";
  ev("renderOp()");
  let opHtml = doc.getElementById("op-results").innerHTML;
  check("OP: ルフィ通常版に買取価格（データ値）が出る", opHtml.includes('data-op-add="op05-119"') && opHtml.includes("買取 " + yenF(opLuffyVal)));
  check("OP: 画像ありカードにサムネイルが出る", opHtml.includes('<img class="pk-thumb"'));
  doc.getElementById("op-search").value = "シャンクス";
  ev("renderOp()");
  opHtml = doc.getElementById("op-results").innerHTML;
  const shanksRow = rowChunk(opHtml, 'data-op-add="op01-120"');
  check("OP: シャンクス通常版にスーパーパラレルの価格が漏れない", !!shanksRow && !shanksRow.includes("100,000") && !shanksRow.includes("90,000"), shanksRow.slice(0, 200));
  ev("opQty['op05-119'] = 2; opAdd('op05-119')");
  check("OP: 追加した行は title=onepiece・単価はデータ値", ev("assets[assets.length-1].title") === "onepiece" && ev("priceOf(assets[assets.length-1]).value") === opLuffyVal);

  /* OP同等化（2026-12-10）: 価格順ソート／選ぶピッカー／商品一覧・バラパック／台帳タイトル絞り込み */
  check("OP同等化: 文書内に重複する id が無い（Claude監査 高4）", (()=>{ const ids = [...app.html.matchAll(/id="([^"]+)"/g)].map(m => m[1]); return new Set(ids).size === ids.length; })());
  check("OP同等化: OPの「選ぶ」はポケカの pickerMasterId と変数を共有しない", ev("opPickedMasterId") === null && ev("pickerMasterId") === null);
  check("OP同等化: 検索の並びがポケカと同じ（関連度→画像→価格の高い順）", ev(`(()=>{ const hs = opSearch("ルフィ"); for (let i = 1; i < hs.length; i++){ const a = hs[i-1], b = hs[i]; if (a.tier === b.tier && a.img === b.img && (a.bv ?? -1) < (b.bv ?? -1)) return false; } return hs.length > 0; })()`));
  check("OP同等化: 検索結果に「選ぶ」ボタンが出る", opHtml.includes("data-op-pick=") || ev(`(()=>{ renderOp(); return document.getElementById("op-results").innerHTML.includes("data-op-pick="); })()`));
  ev("opPick('op05-119')");
  check("OP同等化: 「選ぶ」で手入力フォームに反映され masterId が保持される", doc.getElementById("op-m-name").value === ev("OP_MASTER.singles.find(s => s.id === 'op05-119').name") && ev("opPickedMasterId") === "op05-119" && doc.getElementById("op-m-details").open === true);
  doc.getElementById("op-m-type").value = "single";
  doc.getElementById("op-m-qty").value = "1";
  doc.getElementById("op-m-buy").value = "0";
  doc.getElementById("op-m-manual").value = "";
  doc.getElementById("op-m-add").click();
  check("OP同等化: 「選ぶ」経由の登録は masterId 付きで価格が効く", ev("assets[assets.length-1].masterId") === "op05-119" && ev("assets[assets.length-1].title") === "onepiece" && ev("priceOf(assets[assets.length-1]).value") === opLuffyVal);
  ev("renderOpSets()");
  const opSetsHtml = doc.getElementById("op-sets").innerHTML;
  check("OP同等化: 商品一覧（ボックス・デッキ）が64商品分描画される", opSetsHtml.includes("data-opset-add=") && (opSetsHtml.match(/data-opset-add=/g) || []).length === ev("OP_MASTER.sets.length"), String((opSetsHtml.match(/data-opset-add=/g) || []).length));
  ev("opSetAdd(OP_MASTER.sets[0].id)");
  check("OP同等化: 商品から台帳に追加できる（種類は box/set・title=onepiece）", ["box", "set"].includes(ev("assets[assets.length-1].type")) && ev("assets[assets.length-1].title") === "onepiece");
  ev("opPackCnt['op01'] = 3; store.set('opPacks', opPackCnt); renderOpSets()");
  check("OP同等化: バラパックのストックが商品一覧に反映される", doc.getElementById("op-sets").innerHTML.includes("バラパック 3個"));
  doc.getElementById("q-title").value = "onepiece";
  check("OP同等化: 台帳のタイトル絞り込みでワンピだけになる", ev("filteredAssets().every(a => (a.title || 'pokeka') === 'onepiece')") && ev("filteredAssets().length") > 0);
  doc.getElementById("q-title").value = "";
  ev("exportBackup()");
  check("バックアップ: 書き出しに opPacks が含まれる", "opPacks" in JSON.parse(sandbox.__lastBlob.text).data);

  /* バックアップ書き出し */
  ev("exportBackup()");
  const payload = JSON.parse(sandbox.__lastBlob.text);
  check("バックアップ: 書き出しに台帳等のキーが含まれる", Array.isArray(payload.data.assets) && "snapshots" in payload.data && "lottery" in payload.data && "packs" in payload.data);

  /* バックアップ読み込み（従来動作＋監査A） */
  const goodPayload = { app: "pokeka", version: 1, data: { assets: [{ id: "imp1", type: "single", title: "onepiece", masterId: "op05-119", name: "取込テスト", qty: 1, buy: 0, manual: "" }], snapshots: [], lottery: {}, packs: {}, myArea: "東京" } };
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify(goodPayload))}})`);
  await sleep(30);
  const imported = JSON.parse(app.localStorage.getItem("pk_assets"));
  check("監査1: 読み込みで title=onepiece が保持される", sandbox.__reloaded === true && imported[0].title === "onepiece");
  const assetsBefore = app.localStorage.getItem("pk_assets");
  ev(`importBackup({__text: "{壊れたJSON"})`);
  await sleep(30);
  check("バックアップ: 壊れたJSONは失敗表示で無変更", doc.getElementById("backup-msg").textContent.includes("読み込み失敗") && app.localStorage.getItem("pk_assets") === assetsBefore);
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { unknownKey: 1 } }))}})`);
  await sleep(30);
  check("バックアップ: 想定外キーは取り込まない", doc.getElementById("backup-msg").textContent.includes("読み込み失敗") && app.localStorage.getItem("pk_assets") === assetsBefore);
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { assets: [{ id: "x", name: "t", title: 123 }] } }))}})`);
  await sleep(30);
  check("監査1: titleが文字列でない台帳は取り込まない", doc.getElementById("backup-msg").textContent.includes("読み込み失敗") && app.localStorage.getItem("pk_assets") === assetsBefore);
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { assets: ["文字列の行"] } }))}})`);
  await sleep(30);
  check("監査1: 台帳の行がオブジェクトでないバックアップは取り込まない", doc.getElementById("backup-msg").textContent.includes("読み込み失敗") && app.localStorage.getItem("pk_assets") === assetsBefore);

  /* 推奨: title許可リスト／全部か無か／title無し=pokeka明示／読み込み前の自動控え */
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { assets: [{ id: "ok1", type: "single", name: "正常行", qty: 1, buy: 0, manual: "" }, { id: "bad1", type: "single", title: "banana", name: "不正title行", qty: 1, buy: 0, manual: "" }] } }))}})`);
  await sleep(30);
  check("推奨: 許可リスト外のtitleを含むバックアップは全部取り込まない（部分反映なし）", doc.getElementById("backup-msg").textContent.includes("読み込み失敗") && app.localStorage.getItem("pk_assets") === assetsBefore);
  ev(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { assets: [{ id: "nt1", type: "single", masterId: null, name: "タイトル無し行", qty: 1, buy: 0, manual: "" }] } }))}})`);
  await sleep(30);
  const ntImported = JSON.parse(app.localStorage.getItem("pk_assets"));
  check("推奨: titleの無い行は pokeka と明示されて取り込まれる", sandbox.__reloaded === true && ntImported.length === 1 && ntImported[0].title === "pokeka", JSON.stringify(ntImported).slice(0, 200));
  const preBackup = JSON.parse(app.localStorage.getItem("pokeka_preimport_backup") || "null");
  check("推奨: 読み込み前に現在の台帳が自動で控えられる", !!preBackup && Array.isArray(preBackup.data.assets) && preBackup.data.assets[0].id === "imp1", preBackup ? JSON.stringify(preBackup.data.assets).slice(0, 120) : "控えなし");

  /* ===== Phase 2: 対象ファイル・監査の新規チェック ===== */
  const app2 = await boot(TARGET, pokekaFixture());
  const ev2 = app2.ev, doc2 = app2.document;

  check("監査2: ポケカのみ所持ではタイトル別内訳は空（従来表示のまま）", doc2.getElementById("title-breakdown").textContent === "", doc2.getElementById("title-breakdown").textContent);
  ev2(`assets = [
    {id:"b1", type:"single", title:"onepiece", masterId:${JSON.stringify(opUnpriced.id)}, name:"OP価格なし", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""},
    {id:"b2", type:"single", title:"duel", masterId:${JSON.stringify(dmMaster.singles[0].id)}, name:"DM価格行", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""}
  ]; renderHome(); renderLedger();`);
  const bd = doc2.getElementById("title-breakdown").textContent;
  check("固定¥10: ホーム内訳でワンピの価格なしマスター行は¥10評価（うち固定¥10 1件）になる", bd.includes("ワンピース ¥10（うち固定¥10 1件）"), bd);
  check("撤去: ホーム内訳にデュエマ分は出ない", !bd.includes("デュエマ"), bd);
  const ledgerHtml2 = doc2.getElementById("ledger-list").innerHTML;
  const opRowL = itemChunk(ledgerHtml2, "OP価格なし");
  const dmRowL = itemChunk(ledgerHtml2, "DM価格行");
  check("固定¥10: 台帳のOP行にワンピースタグと評価¥10・「固定¥10」ラベルが出る", opRowL.includes("ワンピース") && opRowL.includes("評価 ¥10") && opRowL.includes("固定¥10"), opRowL.slice(0, 300));
  check("撤去: 台帳一覧にデュエマ行は表示されない（データ自体は保持される）", dmRowL === "" && ev2("assets.some(a => a.id === 'b2' && a.title === 'duel')"), ledgerHtml2.slice(0, 300));

  /* 遅延: ここまでのホーム内訳・台帳は、OPマスター未読み込みのまま価格の先読みだけで出ている */
  check("遅延: マスター未読み込みでも他タイトルの内訳・台帳が壊れない", ev2("OP_MASTER.singles.length") === 0);
  await ev2('selectTitle("onepiece")');
  await ev2('selectTitle("pokeka")');
  check("遅延: OPタブを開くとマスターが読み込まれる", ev2("OP_MASTER.singles.length") === opMaster.singles.length);

  doc2.getElementById("op-search").value = opUnpriced.number;
  ev2("renderOp()");
  const unpricedRow = rowChunk(doc2.getElementById("op-results").innerHTML, 'data-op-add="' + opUnpriced.id + '"');
  check("固定¥10: OP検索で実価格のないカードに「固定¥10」が出る", unpricedRow.includes("固定¥10"), unpricedRow.slice(0, 200));

  /* 2026-12-10 OP同等化で OP18 を含む全件に公式画像が付いたため、実データの null 行は無くなった。
     画像なしフォールバックの検証は合成行で行う（実データに null が戻ればそちらでも壊れない） */
  ev2(`OP_MASTER.singles.push({id:"noimg-op-1", name:"画像なし合成カード", set:"SYNTH", number:"SYN-001", rarity:"R", variant:"standard", image:null}); opIndex = null;`);
  doc2.getElementById("op-search").value = "SYN-001";
  ev2("renderOp()");
  const op18Row = rowChunk(doc2.getElementById("op-results").innerHTML, 'data-op-add="noimg-op-1"');
  check("監査3: 画像nullは「画像なし」にフォールバックする", op18Row.includes("画像") && op18Row.includes("なし") && !op18Row.includes("<img"), op18Row.slice(0, 200));
  check("OP同等化: OP18の実データに公式画像が付いている", ev2('OP_MASTER.singles.filter(s => s.printing === "OP18").every(s => !!s.image)') && ev2('OP_MASTER.singles.filter(s => s.id !== "noimg-op-1").every(s => !!s.image)'));
  check("監査3: OP検索にスーパーパラレル・金の注意書きがある", app2.html.includes("スーパーパラレル・金はマスター未対応。手入力してください"));

  /* 手入力経路 */
  doc2.getElementById("op-m-name").value = "手入力OPカード";
  doc2.getElementById("op-m-manual").value = "5000";
  doc2.getElementById("op-m-qty").value = "1";
  doc2.getElementById("op-m-add").click();
  check("監査3: OP手入力で title=onepiece・masterId無し・手入力価格が効く",
    ev2("assets[assets.length-1].title") === "onepiece" && ev2("assets[assets.length-1].masterId") === null && ev2("priceOf(assets[assets.length-1]).value") === 5000
    && doc2.getElementById("op-m-msg").textContent.includes("追加しました"));
  /* プロモ17件 */
  const promoSearchFail = [];
  const promoAddFail = [];
  for (const num of promoNumbers) {
    const okSearch = ev2(`(()=>{ const rows = OP_MASTER.singles.filter(s => s.number === ${JSON.stringify(num)}); return rows.length > 0 && rows.every(r => opSearch(r.name).some(h => h.m.id === r.id)); })()`);
    if (!okSearch) promoSearchFail.push(num);
    const firstId = ev2(`OP_MASTER.singles.find(s => s.number === ${JSON.stringify(num)}).id`);
    ev2(`opAdd(${JSON.stringify(firstId)})`);
    if (ev2(`assets[assets.length-1].masterId`) !== firstId || ev2(`assets[assets.length-1].title`) !== "onepiece") promoAddFail.push(num);
  }
  check("監査4: 初版標準版のないプロモ17型番がすべて検索でヒットする", promoSearchFail.length === 0, promoSearchFail.join(","));
  check("監査4: プロモ17型番がすべて台帳に追加できる", promoAddFail.length === 0, promoAddFail.join(","));

  /* XSS */
  ev2(`OP_MASTER.singles.push({id:"xss-op-1", name:"<img src=x onerror=alert(1)>", set:"XSS", number:"XSS-001", rarity:"R", variant:"standard", image:null}); opIndex = null;`);
  doc2.getElementById("op-search").value = "XSS-001";
  ev2("renderOp()");
  const xssOp1 = doc2.getElementById("op-results").innerHTML;
  check("監査5: XSS OP検索結果で名前ペイロードがエスケープされる", !xssOp1.includes("<img src=x") && xssOp1.includes("&lt;img"), xssOp1.slice(0, 300));
  ev2(`OP_MASTER.singles.push({id:"xss-op-2", name:'"><svg onload=alert(1)>', set:"XSS", number:"XSS-002", rarity:"R", variant:"standard", image:null}); opIndex = null;`);
  doc2.getElementById("op-search").value = "XSS-002";
  ev2("renderOp()");
  const xssOp2 = doc2.getElementById("op-results").innerHTML;
  check("監査5: XSS OP検索結果で属性ブレイクアウトが効かない", !xssOp2.includes('"><svg') && xssOp2.includes("&quot;&gt;&lt;svg"), xssOp2.slice(0, 300));
  ev2(`assets.push({id:"xss-led", type:"single", title:"onepiece", masterId:null, name:"<img src=x onerror=alert(1)>", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""}); renderLedger()`);
  const xssLed = doc2.getElementById("ledger-list").innerHTML;
  check("監査5: XSS 台帳一覧で名前ペイロードがエスケープされる", !xssLed.includes("<img src=x") && xssLed.includes("&lt;img"), xssLed.slice(0, 300));

  /* ===== 必須1: 手入力行（masterId=null）の編集・削除・数量変更の安全性 =====
     台帳の行特定は masterId ではなく行ごとの id で行われることを、実操作で確認する */
  doc2.getElementById("op-m-name").value = "手入力OPカード2";
  doc2.getElementById("op-m-number").value = "";
  doc2.getElementById("op-m-rarity").value = "";
  doc2.getElementById("op-m-buy").value = "";
  doc2.getElementById("op-m-manual").value = "7000";
  doc2.getElementById("op-m-qty").value = "3";
  doc2.getElementById("op-m-add").click();
  const manOp = ev2(`assets.filter(a => a.title === "onepiece" && a.masterId === null && (a.name === "手入力OPカード" || a.name === "手入力OPカード2"))`);
  check("必須1: 同名の手入力行が2つ作れ、masterIdは両方null・行IDは相異なる",
    manOp.length === 2 && manOp.every(a => typeof a.id === "string" && a.id) && manOp[0].id !== manOp[1].id,
    JSON.stringify(manOp.map(a => a.id)));
  const manRow1 = manOp.find(a => a.name === "手入力OPカード");
  const manRow2 = manOp.find(a => a.name === "手入力OPカード2");
  /* 詳細フォーム（btn-add）経由の追加でも行IDに連番が付き、連続追加で衝突しない */
  doc2.getElementById("f-name").value = "詳細フォーム行";
  doc2.getElementById("btn-add").click();
  doc2.getElementById("btn-add").click();
  const formRows = ev2(`assets.filter(a => a.name === "詳細フォーム行")`);
  check("必須1: 詳細フォームの連続追加でも行IDが衝突しない（連番つき）",
    formRows.length === 2 && formRows[0].id !== formRows[1].id && formRows.every(a => /_\d+$/.test(a.id)),
    JSON.stringify(formRows.map(a => a.id)));
  /* 削除：片方の手入力行だけを、実際の削除ボタン経由で消す */
  ev2("renderLedger()");
  const delBtns = doc2.getElementById("ledger-list").querySelectorAll("[data-del]");
  const delBtn1 = delBtns.find(b => b.dataset.del === manRow1.id);
  check("必須1: 手入力行の削除ボタンはその行のIDを指している", !!delBtn1);
  if (delBtn1) delBtn1.click();
  check("必須1: 手入力行を1つ削除しても、もう片方は無傷（数量・手入力価格そのまま）",
    ev2(`assets.some(a => a.id === ${JSON.stringify(manRow1.id)})`) === false
    && ev2(`(()=>{ const r = assets.find(a => a.id === ${JSON.stringify(manRow2.id)}); return !!r && r.qty === 3 && r.manual === "7000" && priceOf(r).value === 7000; })()`),
    ev2(`JSON.stringify(assets.filter(a => a.masterId === null).map(a => [a.id, a.name, a.qty]))`));
  /* 数量変更：行IDで特定して変更し、他の手入力行に波及しない */
  ev2(`(()=>{ const r = assets.find(a => a.id === ${JSON.stringify(manRow2.id)}); r.qty = 7; store.set("assets", assets); renderLedger(); })()`);
  const ledAfterQty = doc2.getElementById("ledger-list").innerHTML;
  check("必須1: 行IDで数量を変更するとその行だけ×7になり、他の行は×1のまま",
    itemChunk(ledAfterQty, "手入力OPカード2").includes("×7") && itemChunk(ledAfterQty, "詳細フォーム行").includes("×1"),
    itemChunk(ledAfterQty, "手入力OPカード2").slice(0, 200));
  /* 推奨: 価格参照は（タイトル, ID）の組で引く。ポケカの状態別参考価格（cond）が他タイトルの行に漏れない */
  const condId = Object.keys(prices.items).find(k => { const c = prices.items[k] && prices.items[k].cond; return c && Object.values(c).some(v => v && v.p != null); });
  ev2(`assets.push({id:"cond-pk", type:"single", masterId:${JSON.stringify(condId)}, name:"コンドポケカ", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""});
        assets.push({id:"cond-op", type:"single", title:"onepiece", masterId:${JSON.stringify(condId)}, name:"コンドワンピ", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""});
        renderLedger();`);
  const ledCond = doc2.getElementById("ledger-list").innerHTML;
  check("推奨: ポケカ行には状態別参考価格が出る（従来どおり）", itemChunk(ledCond, "コンドポケカ").includes("参考（スニダン）"), itemChunk(ledCond, "コンドポケカ").slice(0, 300));
  check("推奨: 同じIDでもワンピース行にはポケカの参考価格が漏れない", !itemChunk(ledCond, "コンドワンピ").includes("参考（スニダン）"), itemChunk(ledCond, "コンドワンピ").slice(0, 300));
  /* 推奨: タイトル別内訳に「うち手入力 N件」 */
  ev2("renderHome()");
  const bd2 = doc2.getElementById("title-breakdown").textContent;
  check("推奨: ホームのタイトル別内訳に「うち手入力」が出る", bd2.includes("ワンピース") && bd2.includes("うち手入力"), bd2);

  /* ===== 必須1（続き）: 行IDが無い・重複した旧データの互換読み込み ===== */
  const legacyBase = { type: "single", number: "", rarity: "", condition: "美品", grade: "", cert: "", shrink: "", date: "" };
  const legacy = [
    { ...legacyBase, title: "onepiece", masterId: null, name: "旧データ手入力1", qty: 2, buy: 100, manual: "1000" },
    { ...legacyBase, title: "duel", masterId: null, name: "旧データ手入力2", qty: 1, buy: 0, manual: "" },
    { ...legacyBase, id: "dup", masterId: pricedSingle.id, name: pricedSingle.name, qty: 1, buy: 0, manual: "" },
    { ...legacyBase, id: "dup", masterId: pricedSingle.id, name: pricedSingle.name, qty: 3, buy: 0, manual: "" }
  ];
  const app3 = await boot(TARGET, legacy);
  const ev3 = app3.ev, doc3 = app3.document;
  const legacyIds = ev3("assets.map(a => a.id)");
  check("必須1: ID無し・重複IDの旧データは、行数を保ったまま全行に固有IDが振り直される",
    ev3("assets.length") === 4 && legacyIds.every(id => typeof id === "string" && id) && new Set(legacyIds).size === 4,
    JSON.stringify(legacyIds));
  check("必須1: 振り直したIDが端末保存にも反映される",
    JSON.parse(app3.localStorage.getItem("pk_assets")).every(a => typeof a.id === "string" && a.id));
  ev3("renderLedger()");
  const delBtnLegacy = doc3.getElementById("ledger-list").querySelectorAll("[data-del]").find(b => b.dataset.del === legacyIds[0]);
  if (delBtnLegacy) delBtnLegacy.click();
  check("必須1: IDを振り直した旧データの手入力行も、1行だけ削除できる",
    ev3("assets.length") === 3 && ev3(`assets.some(a => a.name === "旧データ手入力2")`) && ev3(`assets.filter(a => a.name === ${JSON.stringify(pricedSingle.name)}).length`) === 2,
    ev3("JSON.stringify(assets.map(a => [a.id, a.name]))"));

  /* ===== 遅延読み込み: 他タイトル所持時のホーム内訳・スナップショット（マスター未読み込みのまま） =====
     価格の先読みだけで、起動直後の合計・内訳・当日スナップショットが全タイトル分正しくなることを確認する */
  const mixedBase = { type: "single", condition: "美品", grade: "", cert: "", shrink: "", date: "", manual: "" };
  const mixed = [
    { ...mixedBase, id: "fix1", masterId: pricedSingle.id, name: pricedSingle.name, number: pricedSingle.number || "", rarity: pricedSingle.rarity || "", qty: 2, buy: 100 },
    { ...mixedBase, id: "mixop", title: "onepiece", masterId: "op05-119", name: "OP所持行", number: "", rarity: "", qty: 1, buy: 0 },
    { ...mixedBase, id: "mixdm", title: "duel", masterId: dmMaster.singles[0].id, name: dmMaster.singles[0].name, number: "", rarity: "", qty: 2, buy: 0, manual: "3000" }
  ];
  const app4 = await boot(TARGET, mixed);
  const ev4 = app4.ev, doc4 = app4.document;
  const mixedTotal = pricedVal * 2 + opLuffyVal + 6000;
  check("遅延: 他タイトル所持でも起動時にマスターは読み込まれない", ev4("OP_MASTER.singles.length") === 0 && (app4.sandbox.__fetchCounts["data/duel-master.json"] || 0) === 0);
  check("遅延: マスター未読み込みでも合計評価額が全タイトル分正しい（デュエマ手入力分も公開版どおり計上）", doc4.getElementById("total-value").textContent === yenF(mixedTotal), doc4.getElementById("total-value").textContent);
  const bd4 = doc4.getElementById("title-breakdown").textContent;
  check("遅延: マスター未読み込みでもタイトル別内訳が正しい（デュエマ分は内訳に出ない）", bd4.includes("ワンピース " + yenF(opLuffyVal)) && !bd4.includes("デュエマ"), bd4);
  check("撤去: 台帳一覧にデュエマ行は出ない（データは保持される）", !doc4.getElementById("ledger-list").innerHTML.includes(dmMaster.singles[0].name) && ev4("assets.length") === 3, doc4.getElementById("ledger-list").innerHTML.slice(0, 200));
  const snapToday = ev4("snaps.find(s => s.date === todayStr())");
  check("遅延: 当日スナップショットに全タイトルの評価額が記録される",
    !!snapToday && snapToday.total === mixedTotal && snapToday.items.fix1 === pricedVal * 2 && snapToday.items.mixop === opLuffyVal && snapToday.items.mixdm === 6000,
    JSON.stringify(snapToday).slice(0, 200));

  /* ===== Phase 5: 抽選代行確認タブ（2026-12-04） =====
     v1は端末内データ（pk_proxyMembers / pk_proxyFlags / pk_proxyStatus）で完結する。
     状態変更は実アプリと同じ関数（proxyAddMember 等）経由で検証する */
  const app5 = await boot(TARGET, pokekaFixture());
  const ev5 = app5.ev, doc5 = app5.document;
  check("代行: ナビに「抽選代行確認」タブと画面がある",
    app5.html.includes('data-view="proxy"') && app5.html.includes("抽選代行確認") && app5.html.includes('id="view-proxy"'));
  check("代行: 初期状態ではメンバーなし・対象抽選なしの案内が出る",
    doc5.getElementById("proxy-member-list").innerHTML.includes("メンバーがまだいません")
    && doc5.getElementById("proxy-list").innerHTML.includes("代理対象の抽選がありません"),
    doc5.getElementById("proxy-list").innerHTML.slice(0, 120));
  check("代行: 代理本人入力は今後対応予定と明記されている",
    app5.html.includes("代理本人による入力機能は今後対応予定"));
  /* メンバー追加は実ボタンクリック経由で */
  doc5.getElementById("proxy-member-name").value = "兄";
  doc5.getElementById("proxy-member-add").click();
  check("代行: メンバー追加で保存され、一覧に出る",
    ev5("proxyMembers.length") === 1 && ev5("proxyMembers[0].name") === "兄"
    && JSON.parse(app5.localStorage.getItem("pk_proxyMembers"))[0].name === "兄"
    && doc5.getElementById("proxy-member-list").innerHTML.includes("兄"),
    ev5("JSON.stringify(proxyMembers)"));
  check("代行: 空の表示名は追加できない／同名でも別IDで追加できる",
    ev5('proxyAddMember(" ")') === null && ev5("proxyMembers.length") === 1
    && !!ev5('proxyAddMember("兄")') && ev5("proxyMembers.length") === 2
    && ev5("proxyMembers[0].id") !== ev5("proxyMembers[1].id"));
  /* フラグを立てると対象一覧に出て、抽選ボード側のトグルも on になる */
  const lot0id = ev5("LOTTERIES[0].id");
  const lot0product = ev5("LOTTERIES[0].product");
  ev5(`proxySetFlag(${JSON.stringify(lot0id)}, true); renderProxy();`);
  check("代行: フラグを付けた抽選だけが対象一覧に出て、集計が0名で出る",
    doc5.getElementById("proxy-list").innerHTML.includes(lot0product)
    && doc5.getElementById("proxy-list").innerHTML.includes("応募済み 0名／当選 0名"),
    doc5.getElementById("proxy-list").innerHTML.slice(0, 200));
  ev5("renderLotteries()");
  check("代行: 抽選ボードの「代理にも頼む」トグルが on 表示になる",
    doc5.getElementById("lottery-list").innerHTML.includes('class="pill on" data-proxy-flag="' + lot0id + '"'),
    doc5.getElementById("lottery-list").innerHTML.slice(0, 200));
  /* ステータス記録と集計 */
  const mem1 = ev5("proxyMembers[0].id");
  const mem2 = ev5("proxyMembers[1].id");
  ev5(`proxySetStatus(${JSON.stringify(lot0id)}, ${JSON.stringify(mem1)}, "当選"); proxySetStatus(${JSON.stringify(lot0id)}, ${JSON.stringify(mem2)}, "応募済み"); renderProxy();`);
  check("代行: ステータスが保存され、集計（応募済み2名／当選1名）に反映される",
    JSON.parse(app5.localStorage.getItem("pk_proxyStatus"))[lot0id][mem1] === "当選"
    && doc5.getElementById("proxy-list").innerHTML.includes("応募済み 2名／当選 1名"),
    doc5.getElementById("proxy-list").innerHTML.slice(0, 300));
  ev5(`proxySetStatus(${JSON.stringify(lot0id)}, ${JSON.stringify(mem1)}, "未応募");`);
  check("代行: 未応募に戻すと記録が消える（未応募は記録なしで表す）",
    ev5(`proxyStatusOf(${JSON.stringify(lot0id)}, ${JSON.stringify(mem1)})`) === "未応募"
    && !(mem1 in (JSON.parse(app5.localStorage.getItem("pk_proxyStatus"))[lot0id] || {})));
  /* メンバー削除で、その人のステータス記録も消える */
  ev5(`proxyDelMember(${JSON.stringify(mem2)});`);
  check("代行: メンバー削除でその人のステータス記録も一緒に消える",
    ev5("proxyMembers.length") === 1
    && ev5(`proxyStatusOf(${JSON.stringify(lot0id)}, ${JSON.stringify(mem2)})`) === "未応募"
    && !(lot0id in JSON.parse(app5.localStorage.getItem("pk_proxyStatus"))));
  /* フラグを外すと対象一覧から消える */
  ev5(`proxySetFlag(${JSON.stringify(lot0id)}, false); renderProxy();`);
  check("代行: フラグを外すと対象一覧から消える",
    doc5.getElementById("proxy-list").innerHTML.includes("代理対象の抽選がありません"));
  /* XSS: メンバー名は表示名としてそのまま保存されるが、描画では必ずエスケープされる */
  ev5(`proxyAddMember("<img src=x onerror=alert(1)>"); renderProxy();`);
  const xssProxy = doc5.getElementById("proxy-member-list").innerHTML;
  check("代行XSS: メンバー名ペイロードがエスケープされる",
    !xssProxy.includes("<img src=x") && xssProxy.includes("&lt;img"), xssProxy.slice(0, 300));
  /* バックアップ: 代行データも書き出し・読み込みの対象に含まれる */
  ev5(`proxySetFlag(${JSON.stringify(lot0id)}, true); proxySetStatus(${JSON.stringify(lot0id)}, ${JSON.stringify(mem1)}, "応募済み"); exportBackup();`);
  const payload5 = JSON.parse(app5.sandbox.__lastBlob.text);
  check("代行バックアップ: 書き出しにメンバー・フラグ・応募状況が含まれる",
    Array.isArray(payload5.data.proxyMembers) && payload5.data.proxyFlags[lot0id] === true
    && payload5.data.proxyStatus[lot0id][mem1] === "応募済み",
    JSON.stringify(Object.keys(payload5.data)));
  const proxyGood = { app: "pokeka", version: 1, data: { assets: [], proxyMembers: [{ id: "pm1", name: "妹" }], proxyFlags: { [lot0id]: true }, proxyStatus: { [lot0id]: { pm1: "応募済み" } } } };
  ev5(`importBackup({__text: ${JSON.stringify(JSON.stringify(proxyGood))}})`);
  await sleep(30);
  check("代行バックアップ: 代行データを含む読み込みが成功する",
    app5.sandbox.__reloaded === true
    && JSON.parse(app5.localStorage.getItem("pk_proxyMembers"))[0].name === "妹"
    && JSON.parse(app5.localStorage.getItem("pk_proxyFlags"))[lot0id] === true
    && JSON.parse(app5.localStorage.getItem("pk_proxyStatus"))[lot0id].pm1 === "応募済み");
  const proxyMembersBefore = app5.localStorage.getItem("pk_proxyMembers");
  ev5(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { proxyStatus: { [lot0id]: { pm1: "優勝" } } } }))}})`);
  await sleep(30);
  check("代行バックアップ: 4値以外のステータスは取り込まない（無変更）",
    doc5.getElementById("backup-msg").textContent.includes("読み込み失敗")
    && app5.localStorage.getItem("pk_proxyMembers") === proxyMembersBefore);
  ev5(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { proxyFlags: { [lot0id]: false } } }))}})`);
  await sleep(30);
  check("代行バックアップ: true以外のフラグ値は取り込まない（無変更）",
    doc5.getElementById("backup-msg").textContent.includes("読み込み失敗")
    && app5.localStorage.getItem("pk_proxyMembers") === proxyMembersBefore);
  ev5(`importBackup({__text: ${JSON.stringify(JSON.stringify({ data: { proxyMembers: [{ id: "pm9" }] } }))}})`);
  await sleep(30);
  check("代行バックアップ: nameの無いメンバーは取り込まない（無変更）",
    doc5.getElementById("backup-msg").textContent.includes("読み込み失敗")
    && app5.localStorage.getItem("pk_proxyMembers") === proxyMembersBefore);

  /* ===== Phase 7: デュエマ撤去（2026-12-09、ユーザー決定） =====
     タブ・専用画面・マスター読み込み・推定価格が撤去されていることと、
     台帳データ（title=duel の行）が消えずに保持され、合計資産額が公開版と
     変わらない（デュエマは手入力価格のみ評価）ことを確認する */
  const targetHtml = fs.readFileSync(TARGET, "utf8");
  check("撤去: タブ・専用画面がHTMLに無い", !targetHtml.includes('id="tab-duel"') && !targetHtml.includes('id="title-duel"') && !targetHtml.includes("デュエル・マスターズ"));
  check("撤去: DMデータ（duel-master.json / duel-prices.json）を取得するコードが無い", !targetHtml.includes("duel-master.json") && !targetHtml.includes("duel-prices.json"));
  const base7 = { type: "single", number: "", rarity: "", condition: "美品", grade: "", cert: "", shrink: "", date: "" };
  const seed7 = [
    { ...base7, id: "r1", masterId: pricedSingle.id, name: pricedSingle.name, qty: 1, buy: 0, manual: "" },
    { ...base7, id: "r2", title: "duel", masterId: dmMaster.singles[0].id, name: "撤去確認DM手入力行", qty: 2, buy: 500, manual: "3000" },
    { ...base7, id: "r3", title: "duel", masterId: null, name: "撤去確認DM価格なし行", qty: 1, buy: 0, manual: "" }
  ];
  const app7 = await boot(TARGET, seed7);
  const ev7 = app7.ev, doc7 = app7.document;
  check("撤去: 起動してもDMデータを一切取得しない",
    (app7.sandbox.__fetchCounts["data/duel-master.json"] || 0) === 0 && (app7.sandbox.__fetchCounts["data/duel-prices.json"] || 0) === 0,
    JSON.stringify(app7.sandbox.__fetchCounts));
  check("撤去: DM関連のグローバル（DM_MASTER / DM_PRICES / loadDmMaster）が存在しない",
    ev7("typeof DM_MASTER") === "undefined" && ev7("typeof DM_PRICES") === "undefined" && ev7("typeof loadDmMaster") === "undefined");
  check("撤去: デュエマ行は台帳データとして保持される（行数・titleそのまま）",
    ev7("assets.length") === 3 && ev7("assets.filter(a => a.title === 'duel').length") === 2);
  check("撤去: デュエマ行の評価は手入力価格のみ（公開版と同じ。自動価格は引かない）",
    ev7("priceOf(assets.find(a => a.id === 'r2')).value") === 3000 && ev7("priceOf(assets.find(a => a.id === 'r3')).value") === null);
  check("撤去: 合計資産額は公開版と変わらない（デュエマ手入力分は従来どおり計上される）",
    doc7.getElementById("total-value").textContent === yenF(pricedVal + 6000), doc7.getElementById("total-value").textContent);
  check("撤去: ホーム内訳にデュエマ分は出ない（ワンピ所持が無ければ内訳自体が空）",
    doc7.getElementById("title-breakdown").textContent === "");
  check("撤去: 台帳一覧にデュエマ行は表示されず、ポケカ行だけが出る",
    !doc7.getElementById("ledger-list").innerHTML.includes("撤去確認DM") && doc7.getElementById("ledger-list").innerHTML.includes(pricedSingle.name)
    && doc7.getElementById("ledger-summary").textContent.startsWith("1件"), doc7.getElementById("ledger-summary").textContent);
  ev7("exportBackup()");
  const payload7 = JSON.parse(app7.sandbox.__lastBlob.text);
  check("撤去: バックアップ書き出しにデュエマ行が保持される",
    Array.isArray(payload7.data.assets) && payload7.data.assets.filter(a => a.title === "duel").length === 2);
  const dmImport = { app: "pokeka", version: 1, data: { assets: [{ id: "impdm", type: "single", title: "duel", masterId: null, name: "取込DM行", qty: 1, buy: 0, manual: "1000" }] } };
  ev7(`importBackup({__text: ${JSON.stringify(JSON.stringify(dmImport))}})`);
  await sleep(30);
  check("撤去: title=duel を含むバックアップも従来どおり読み込める（許可リストは変更なし）",
    app7.sandbox.__reloaded === true && JSON.parse(app7.localStorage.getItem("pk_assets"))[0].title === "duel");

  /* ===== Phase 8: ワンピ ¥10固定＋OCR写真登録（2026-12-10 追加指示） =====
     価格の無いワンピマスター品は一律¥10（固定）で評価する。実価格・手入力価格が優先し、
     ポケカには効かない。OCR写真登録はワンピマスターも候補母集団に加える
     （候補の確定は従来どおりユーザーのタップで、確定先は既存の opPick フォーム反映） */
  const app8 = await boot(TARGET, pokekaFixture());
  const ev8 = app8.ev, doc8 = app8.document;
  const opUnId = opUnpriced.id;
  check("固定¥10: 価格の無いワンピマスター行は¥10・src=固定¥10・fixedフラグ付きになる",
    ev8(`priceOf({title:"onepiece", masterId:${JSON.stringify(opUnId)}, manual:""}).value`) === 10
    && ev8(`priceOf({title:"onepiece", masterId:${JSON.stringify(opUnId)}, manual:""}).src`) === "固定¥10"
    && ev8(`priceOf({title:"onepiece", masterId:${JSON.stringify(opUnId)}, manual:""}).fixed`) === true);
  check("固定¥10: 実価格があるワンピ行は実価格が優先され、固定フラグは付かない",
    ev8(`priceOf({title:"onepiece", masterId:"op05-119", manual:""}).value`) === opLuffyVal
    && !ev8(`priceOf({title:"onepiece", masterId:"op05-119", manual:""}).fixed`));
  check("固定¥10: 手入力価格は固定¥10より優先される",
    ev8(`priceOf({title:"onepiece", masterId:${JSON.stringify(opUnId)}, manual:"500"}).value`) === 500);
  check("固定¥10: マスター外のワンピ手入力行（価格なし）は従来どおり価格なしのまま",
    ev8(`priceOf({title:"onepiece", masterId:null, manual:""}).value`) === null);
  check("固定¥10: ポケカの価格なし行には効かない（従来どおり価格未取得）",
    ev8(`priceOf({masterId:${JSON.stringify(unpricedSingle.id)}, manual:""}).value`) === null);
  ev8(`assets = [{id:"fx1", type:"single", title:"onepiece", masterId:${JSON.stringify(opUnId)}, name:"固定確認行", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:3, buy:0, date:"", manual:""}];`);
  check("固定¥10: 資産計算に¥10×数量が入り、価格未取得として数えず、内訳に固定件数が出る",
    ev8("totals().val") === 30 && ev8("totals().unknown") === 0 && ev8("totalsByTitle().onepiece.fixed") === 1);
  /* OCR照合（純関数レベル） */
  await ev8('selectTitle("onepiece")');
  const opCodeTarget = opMaster.singles.find(s => s.number === "OP01-001") || opMaster.singles[0];
  check("OCR: ワンピ型番（OP01-001形式）で候補がヒットする",
    ev8(`ocrOpCands("撮影テスト " + ${JSON.stringify(opCodeTarget.number)} + " です").some(m => m.id === ${JSON.stringify(opCodeTarget.id)})`));
  const opPromo = opMaster.singles.find(s => /^P-\d+$/.test(s.number || ""));
  check("OCR: ワンピ型番（P-081形式のプロモ）でも候補がヒットする",
    !!opPromo && ev8(`ocrOpCands("プロモ " + ${JSON.stringify(opPromo.number)}).some(m => m.id === ${JSON.stringify(opPromo.id)})`));
  check("OCR: ワンピ候補はワンピマスターだけから出る（ポケカは混ざらない）",
    ev8(`ocrOpCands("撮影テスト " + ${JSON.stringify(opCodeTarget.number)}).every(m => OP_MASTER.singles.some(s => s.id === m.id))`));
  const pkNumTarget = master.singles.find(s => /^\d+\/\d+$/.test(s.number || ""));
  check("OCR: ポケカ型番（123/456形式）の照合は従来どおりヒットする",
    !!pkNumTarget && ev8(`ocrPokekaCands("撮影 " + ${JSON.stringify(pkNumTarget.number)}).some(m => m.id === ${JSON.stringify(pkNumTarget.id)})`));
  check("OCR: ポケカ候補にワンピは混ざらない",
    ev8(`ocrPokekaCands("撮影 " + ${JSON.stringify(opCodeTarget.number)}).every(m => !OP_MASTER.singles.some(s => s.id === m.id))`));
  check("OCR: ワンピ画面に写真登録カード（撮影・フォルダ・候補置き場）がある",
    app8.html.includes('id="op-btn-camera"') && app8.html.includes('id="op-btn-library"') && app8.html.includes('id="op-candidates"') && app8.html.includes('id="op-ocr-status"'));
  check("固定¥10: OP検索行の価格表示が「固定¥10」になる",
    ev8(`opPriceLine(OP_MASTER.singles.find(s => s.id === ${JSON.stringify(opUnId)}))`) === "固定¥10");
  /* OCR実フロー: Tesseractスタブ＋FileReaderスタブ経由で 候補提示→タップ確定→フォーム反映 を通す */
  app8.sandbox.Tesseract = { recognize: async () => ({ data: { text: "ワンピースカード " + opCodeTarget.number } }) };
  ev8("onPhotoOp({name:'stub.jpg'})");
  await sleep(300);
  const opCandHtml = doc8.getElementById("op-candidates").innerHTML;
  check("OCR: 写真読み取りでワンピ候補ボタンが出る", opCandHtml.includes('data-op-cand="' + opCodeTarget.id + '"'), opCandHtml.slice(0, 200));
  const opCandBtn = doc8.getElementById("op-candidates").querySelectorAll("[data-op-cand]").find(b => b.dataset.opCand === opCodeTarget.id);
  if (opCandBtn) opCandBtn.click();
  check("OCR: 候補タップでワンピの手入力フォームに反映され masterId が保持される",
    doc8.getElementById("op-m-name").value === opCodeTarget.name && ev8("opPickedMasterId") === opCodeTarget.id
    && doc8.getElementById("op-ocr-status").textContent.includes("フォームに反映しました"),
    doc8.getElementById("op-ocr-status").textContent);

  /* ===== Phase 9: Claude監査（追補バッチ）必須5件への対応確認（2026-12-10） =====
     ① 固定¥10はシングルカード行だけ（ボックス・デッキ・バラパックに付けない）
     ② 固定¥10行は損益計算から外す（資産合計への計上は維持）
     ③ 価格順ソートでは固定¥10行を「価格なし」扱いで末尾に置く
     ④ OCRは外部クラウドAPIではなく端末内処理（Tesseract.js）
     ⑤ OCR候補は同一型番の別版を画像・種別つきで全部並べ、自動選択しない */
  const app9 = await boot(TARGET, pokekaFixture());
  const ev9 = app9.ev, doc9 = app9.document;

  /* ① box/set 行には masterId があっても固定¥10を付けない */
  check("監査追補①: masterId付きの box 行に固定¥10は付かない",
    ev9(`priceOf({title:"onepiece", type:"box", masterId:${JSON.stringify(opUnId)}, manual:""}).value`) === null);
  check("監査追補①: masterId付きの set（デッキ）行にも固定¥10は付かない",
    ev9(`priceOf({title:"onepiece", type:"set", masterId:${JSON.stringify(opUnId)}, manual:""}).value`) === null);
  check("監査追補①: single 行には従来どおり固定¥10が付く（限定の副作用なし）",
    ev9(`priceOf({title:"onepiece", type:"single", masterId:${JSON.stringify(opUnId)}, manual:""}).value`) === 10);
  await ev9('selectTitle("onepiece")');
  ev9("opSetAdd(OP_MASTER.sets[0].id)");
  check("監査追補①: 商品一覧から追加したボックス/デッキ行は価格なしのまま（¥10にならない）",
    ev9("priceOf(assets[assets.length-1]).value") === null && ev9("assetValue(assets[assets.length-1])") === null);
  const valBeforePacks = ev9("totals().val");
  ev9("opPackCnt['op01'] = 5; store.set('opPacks', opPackCnt); renderOpSets()");
  check("監査追補①: バラパック（opPacks）は個数記録だけで、資産合計に影響しない",
    ev9("totals().val") === valBeforePacks);

  /* ② 固定¥10行は損益から外す（資産合計には入れる） */
  ev9(`assets = [
    {id:"p9a", type:"single", title:"onepiece", masterId:${JSON.stringify(opUnId)}, name:"固定行（取得価格あり）", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:5000, date:"", manual:""},
    {id:"p9b", type:"single", title:"onepiece", masterId:"op05-119", name:"実価格行", number:"", rarity:"", condition:"美品", grade:"", cert:"", shrink:"", qty:1, buy:0, date:"", manual:""}
  ]; renderHome(); renderLedger();`);
  check("監査追補②: 資産合計には固定¥10が入る（ユーザー決定どおり）",
    ev9("totals().val") === 10 + opLuffyVal, String(ev9("totals().val")));
  check("監査追補②: 損益合計に固定行の含み損（¥10−¥5,000）が含まれない",
    ev9("totals().pl") === opLuffyVal, String(ev9("totals().pl")));
  const led9 = doc9.getElementById("ledger-list").innerHTML;
  const fixedRow9 = itemChunk(led9, "固定行（取得価格あり）");
  check("監査追補②: 台帳の固定行は損益が「—（価格なし）」表示で、含み損の金額が出ない",
    fixedRow9.includes("—（価格なし）") && !fixedRow9.includes("-¥4,990") && fixedRow9.includes("評価 ¥10"), fixedRow9.slice(0, 300));
  check("監査追補②: 実価格行の損益は従来どおり表示される",
    itemChunk(led9, "実価格行").includes("+" + yenF(opLuffyVal)), itemChunk(led9, "実価格行").slice(0, 300));
  doc9.getElementById("q-pl").value = "minus";
  check("監査追補②: 損益フィルタ（マイナス）で固定行は出てこない",
    ev9("filteredAssets().some(a => a.id === 'p9a')") === false && ev9("filteredAssets().length") === 0);
  doc9.getElementById("q-pl").value = "";

  /* ③ 価格順ソート：固定行は価格なし扱いで、実価格¥5のカードより後ろ */
  ev9(`OP_MASTER.singles.push(
    {id:"syn-sort-real", name:"ソート確認カード", set:"SYNTH", number:"SYN-101", rarity:"R", variant:"standard", image:"https://example.com/a.png"},
    {id:"syn-sort-fixed", name:"ソート確認カード", set:"SYNTH", number:"SYN-102", rarity:"R", variant:"standard", image:"https://example.com/b.png"}
  ); OP_PRICES.items["syn-sort-real"] = {buyback: 5}; opIndex = null;`);
  check("監査追補③: 価格順では実価格¥5のカードが固定¥10行（価格なし扱い）より前に来る",
    ev9(`(()=>{ const hs = opSearch("ソート確認カード"); const ri = hs.findIndex(h => h.m.id === "syn-sort-real"); const fi = hs.findIndex(h => h.m.id === "syn-sort-fixed"); return ri >= 0 && fi >= 0 && ri < fi && hs.find(h => h.m.id === "syn-sort-fixed").bv == null; })()`));

  /* ④ OCRは端末内処理（Tesseract.js）。外部クラウドOCR API・埋め込みキーは無い */
  check("監査追補④: OCRは Tesseract.js（端末内処理）で、外部クラウドOCR API・APIキーが無い",
    app9.html.includes("Tesseract.recognize") && !app9.html.includes("vision.googleapis") && !app9.html.includes("googleapis.com/vision") && !/AIza[0-9A-Za-z_-]{10,}/.test(app9.html));

  /* ⑤ OCR候補：同一型番の別版（通常版／パラレル／SP）を全部並べ、自動選択しない */
  const ebRows = opMaster.singles.filter(s => s.number === "EB01-003");
  check("監査追補⑤: 前提として EB01-003 には通常版・パラレル・SPの別版が実在する",
    ebRows.some(s => (s.variant || "standard") === "standard") && ebRows.some(s => s.variant === "parallel") && ebRows.some(s => s.variant === "sp"),
    ebRows.map(s => s.id).join(","));
  check("監査追補⑤: OCR候補に同一型番の別版がすべて含まれる（自動で1つに絞らない）",
    ev9(`(()=>{ const cs = ocrOpCands("EB01-003"); const rows = cs.filter(m => m.number === "EB01-003"); const vs = new Set(rows.map(m => m.variant || "standard")); return rows.length >= 3 && vs.has("standard") && vs.has("parallel") && vs.has("sp"); })()`));
  app9.sandbox.Tesseract = { recognize: async () => ({ data: { text: "ワンピースカード EB01-003" } }) };
  ev9("onPhotoOp({name:'stub.jpg'})");
  await sleep(300);
  const candHtml9 = doc9.getElementById("op-candidates").innerHTML;
  check("監査追補⑤: 候補ボタンに画像サムネイルと版ラベル（通常版／パラレル／SP）が付く",
    candHtml9.includes('<img class="pk-thumb"') && candHtml9.includes("通常版") && candHtml9.includes("パラレル") && candHtml9.includes("SP"), candHtml9.slice(0, 300));
  check("監査追補⑤: 候補表示の時点では何も選択されていない（初期選択なし）",
    ev9("opPickedMasterId") === null);
  const ebSpId = ebRows.find(s => s.variant === "sp").id;
  const spBtn = doc9.getElementById("op-candidates").querySelectorAll("[data-op-cand]").find(b => b.dataset.opCand === ebSpId);
  check("監査追補⑤: SP版の候補ボタンが独立したボタンとして存在する", !!spBtn);
  if (spBtn) spBtn.click();
  check("監査追補⑤: 候補タップでタップした版（SP）がそのままフォームに反映される",
    ev9("opPickedMasterId") === ebSpId);

  /* ===== Phase 10: 新弾取り込みの更新日時（2026-12-17 ユーザー指定） =====
     主表示は last_updated_at（実データが変わった時刻）だけ。観測のみ・
     ドライラン時刻を更新日時として出さない。alert時だけ理由を添える */
  check("状態表示: 起動時に ingest-status.json を読み、小さな更新表示が出る",
    (app9.sandbox.__fetchCounts["data/ingest-status.json"] || 0) >= 1
    && doc9.getElementById("ingest-status").innerHTML.includes("新弾更新"),
    doc9.getElementById("ingest-status").innerHTML);
  check("状態表示: キャッシュで古い状態を読み続けない（?t= と no-store）",
    app9.html.includes('data/ingest-status.json?t=') && app9.html.includes('cache: "no-store"'));
  ev9(`renderIngestStatus({titles:{
    pokemon:{armed:false,last_updated_at:null,last_observed_at:"2026-12-17T09:00:00+09:00",last_dry_run_at:"2026-12-17T09:00:00+09:00",alert_needed:false},
    onepiece:{armed:false,last_updated_at:null,last_observed_at:"2026-12-17T09:05:00+09:00",alert_needed:false}}})`);
  check("状態表示: 更新実績なしは両タイトルとも未更新で、観測・ドライラン時刻を出さない",
    doc9.getElementById("ingest-status").innerHTML === "新弾更新 ポケカ 未更新 ／ ワンピース 未更新",
    doc9.getElementById("ingest-status").innerHTML);
  ev9(`renderIngestStatus({titles:{
    pokemon:{armed:true,last_updated_at:"2026-12-17T10:13:00+09:00",last_observed_at:"2026-12-18T09:00:00+09:00",alert_needed:false},
    onepiece:{armed:true,last_updated_at:"2026-12-16T15:40:00Z",alert_needed:false}}})`);
  check("状態表示: 実際に更新した日付と時刻をタイトル別に日本時間で出す",
    doc9.getElementById("ingest-status").innerHTML === "新弾更新 ポケカ 2026/12/17 10:13 ／ ワンピース 2026/12/17 00:40",
    doc9.getElementById("ingest-status").innerHTML);
  ev9(`renderIngestStatus({titles:{
    pokemon:{armed:true,last_updated_at:"2026-12-17T10:13:00+09:00",alert_needed:true,
      alert_reasons:["skip_continuing_7_days_or_more"],skip:{reason:"official list <b>empty</b>"}},
    onepiece:{armed:true,last_updated_at:null,alert_needed:true,
      alert_reasons:["manual_confirmation_required"],manual_alerts:[{type:"number_mismatch"}],skip:{}}}})`);
  const alertHtml10 = doc9.getElementById("ingest-status").innerHTML;
  check("状態表示: alert時は止まっている理由を添え、理由文はエスケープする",
    alertHtml10.includes("ポケカ：7日以上見送り中") && alertHtml10.includes("&lt;b&gt;")
    && !alertHtml10.includes("<b>empty") && alertHtml10.includes("ワンピース：手動確認が必要")
    && alertHtml10.includes("2026/12/17 10:13"), alertHtml10);
  ev9(`renderIngestStatus({titles:{
    pokemon:{last_updated_at:"not-a-date",alert_needed:false,skip:{reason:"short skip"}},
    onepiece:{last_updated_at:123,alert_needed:false}}})`);
  check("状態表示: 壊れた時刻は未更新扱いで、alertでない見送り理由は出さない",
    doc9.getElementById("ingest-status").innerHTML === "新弾更新 ポケカ 未更新 ／ ワンピース 未更新",
    doc9.getElementById("ingest-status").innerHTML);
  ev9(`renderIngestStatus({last_checked_at:new Date(Date.now()-3*86400000).toISOString(),titles:{pokemon:{last_updated_at:"2026-12-17T10:13:00+09:00"},onepiece:{last_updated_at:null}}})`);
  check("状態表示: 最終確認が2日以上前なら小さく警告し、更新日時は変えない",
    doc9.getElementById("ingest-status").innerHTML.includes("自動確認が2日以上止まっています")
    && doc9.getElementById("ingest-status").innerHTML.includes("ポケカ 2026/12/17 10:13"));
  for (const bad of ["null", "undefined", "{}", '{titles:"x"}', '"broken"']) ev9(`renderIngestStatus(${bad})`);
  check("状態表示: 状態ファイルが無い・壊れていても表示なしでアプリ本体は生きている",
    doc9.getElementById("ingest-status").innerHTML === ""
    && ev9("MASTER.singles.length") > 0 && typeof ev9("renderHome") === "function");
  check("状態表示: 既存UI（抽選代行確認タブ・台帳・抽選・価格表示）が消えていない",
    app9.html.includes('data-view="proxy"') && app9.html.includes("抽選代行確認")
    && app9.html.includes('id="ledger-list"') && app9.html.includes('id="home-lotteries"')
    && app9.html.includes('id="price-updated"') && typeof ev9("renderProxy") === "function");

  /* ===== Phase 3: 修正前バックアップとのポケカ回帰比較 =====
     バックアップは開発環境（pokeka-system/work-backups/）にのみある。リポジトリ同梱の
     tests/ から実行して見つからない場合は、回帰比較だけを省略する（他の全チェックは実行される） */
  if (fs.existsSync(BACKUP)) {
    const appB = await boot(BACKUP, pokekaFixture());
    const capOld = capturePokeka(appB);
    /* 2026-12-17 画像監査修正: カード画像への referrerpolicy 追加だけが
       意図した差分。その属性を除けば修正前とバイト単位で一致すること。 */
    check("画像: カード画像は referrerpolicy=no-referrer",
      String(capNew.pickerHtml).includes('<img class="pk-thumb" loading="lazy" referrerpolicy="no-referrer"'));
    for (const k of Object.keys(capNew)) {
      const normNew = String(capNew[k]).split(' referrerpolicy="no-referrer"').join("");
      check("回帰: ポケカ画面「" + k + "」が修正前とバイト単位で一致（referrerpolicy追加を除く）",
        normNew === String(capOld[k]),
        normNew === String(capOld[k]) ? "" : "new=" + normNew.slice(0, 120) + " old=" + String(capOld[k]).slice(0, 120));
    }
  } else {
    console.log("SKIP  回帰比較: 修正前バックアップ（work-backups/）が無いため省略");
  }

  console.log("\n==== 結果: " + pass + " PASS / " + fail + " FAIL ====");
  if (failures.length) console.log("失敗: " + failures.join(" / "));
  process.exit(fail ? 1 : 0);
}
main().catch(e => { console.error("ハーネス自体のエラー:", e); process.exit(2); });
