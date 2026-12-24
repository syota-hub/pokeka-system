# 画像・CardDex 運用メモ（2026-12-17、Claude 監査 must-fix）

対象はポケカ新弾パイプライン（`scripts/new_set_ingestion.py`）。ワンピース側の
画像経路はこのメモの目視ゲート対象外（表示の `referrerpolicy` だけ共通）。

## 画像方針

- 画像本体はリポジトリにも状態にも置かない。表示用は URL のみ
  （remote split では `data/images.json`、local canonical では master の `image`）。
- `index.html` のカード画像 `<img class="pk-thumb">` 全3か所（ポケカ検索、
  ワンピース OCR 候補、ワンピース検索）に `referrerpolicy="no-referrer"`。
  写真プレビュー2か所は FileReader のローカル data URL なので対象外。
  画像が読めない場合は既存の「画像なし」フォールバックがそのまま働く。
- URL はソース応答に実在したものだけ。パターン推測生成はしない
  （TCGdex のベースURL + `/high.png` は同 API の配信仕様）。
  Fuji / Cardstop 等、書面許可が確認できないショップホストは候補にもしない。
- 候補の優先順位は **公式 > 構造化（CardDex / TCGdex）> 非公式** を明示した。
  取得順が CardDex 先でも公式画像が候補の先頭になる。

## 目視ゲート（新規）と既存画像の区別

- 新規パイプライン画像は、状態 `data/new-set-state.json` の
  `pokemon.sets.<code>.cards.<id>.visual_checked` が
  `{"url": "<目視した正確なURL>", "checked_at": "...", "by": "..."}` で、
  **候補 URL と完全一致**し、実在確認（HEAD、不可なら Range GET）も通った
  ものだけ表示用へ進む。`true` だけの印、URL の無い印、別 URL への印は無効。
  候補 URL が変われば自動で再確認になる。公式候補が未確認でも、目視済みの
  下位候補があればそちらを出す。
- 未確認 URL は表示用 `images.json` / master に入れない。状態の
  `image_candidate`（URL・出典・権利留保）・`image_candidates` と未充足キュー
  `image:<code>:<id>:image`（理由 `image_visual_check_pending`、候補 URL と
  出典つき）にだけ残る。未確認候補へ HEAD もしない。カード行自体は入る。
- 既存表示画像は一斉に消さない。2026-12-17 時点の公開 split は 17,503 件
  （Limitless CDN 17,500 + TCGdex assets 3、M7 シークレット 0 件）。観測対象弾で
  既存画像がある行は状態に `image_policy: existing_grandfathered` と記録し、
  目視済みとは主張しない。目視済み新規は `visual_checked`、候補のみは
  `candidate_only_visual_check_pending`。既存画像は新規候補で差し替えない。
  例外は、未許可ショップホストの既存 URL（local canonical の Fuji M7 36 件等）を
  「表示済み」と数えないことと、名前／レアリティ修正があった行で未確認候補を
  キューに残すこと（既存画像自体は未確認候補では差し替えない）。
- 目視の付け方: 候補 URL の画像そのものを見てカード名・番号・レアリティと
  一致した行だけ、上記の印を状態へ入れる。次にその弾が観測される回
  （節目・棚卸し・キューの `next_retry_at` 到来）で HEAD を通れば表示へ進む。
  すぐ反映したい場合はキューの `next_retry_at` を過去にする等、通常の
  観測トリガーを明示的に作ること。表示用 JSON へ手で URL を書かない。

## `master-build/public-image-exclusions.json` との関係（ローカル）

- あれはコードが読む設定ではなく、local canonical から公開 split を手で作る
  ときの除外一覧（M7 Fuji 36 件。目視未確認＋直リンク未許可）。
- 目視ゲートはパイプラインが新規 URL を表示へ入れる経路を止める。除外一覧は
  local canonical に残る未確認候補が手作業の split 生成で漏れるのを止める。
  両方必要。除外は ID 単位なので、M7 の CardDex URL が目視済みになって
  パイプラインで表示へ進んだら、split 生成前にその ID の除外理由が
  Fuji URL のものか確認し、目視済み URL まで盲目的に落とさないこと。

## 停止要請が来たら（URL の外し方）

権利者・配信元から停止要請が来たら、議論より先に外す。

1. 対象を特定する（ホスト単位か、弾／ID 単位か）。要請文と日付を運用記録に残す。
2. 表示用から外す: remote `data/images.json` の対象 ID を削除し、local
   canonical `package/data/master.json` の対象 `image` を `null` にする。
   ワンピースなら `data/onepiece-master.json` の `image` も同様。
   カード行・台帳 ID は消さない（画像なし表示になるだけ）。
3. 再投入を止める: ホスト単位なら `new_set_ingestion.py` の
   `UNLICENSED_IMAGE_HOSTS`（ワンピースは同モジュールの画像採用経路）へ足し、
   テストを1件足す。ID 単位なら状態の `visual_checked` 印を外し、
   `image_candidate` に停止理由を残す。除外一覧
   `master-build/public-image-exclusions.json` にも理由つきで足す。
4. 通常の公開手順で push し、Pages の実ファイルで対象 URL が無いことを確認する。
   Git 履歴に残る URL 文字列自体の消去まで求められた場合は別途判断する
   （画像本体は元々置いていない）。

## CardDex 上限管理

キー無し制限 30 req/min・1,000 req/day/IP（調査 `pipeline-research-pokemon.md`）。
ローカル上限は内側に置く。

| 仕組み | 値 |
|---|---|
| 1回あたり API リクエスト | 最大10（セット一覧は実行内メモ化で1回、残りはカードページ。失敗・404も数える） |
| スケジュール計算 | watch 20分おきを24時間でも72回/日。72 × (10 + robots最大2ホスト) = 864 < 1,000 |
| 日次カウンタ | 武装中は状態 `pokemon.carddex_usage`（UTC日・件数）へ永続化し 900 で停止。見送り回でも実際に叩いた分は数える |
| 分あたり | `*.carddex.dev` 共有で最小間隔2.5秒 = 24回/分以下（api と画像 HEAD を合算） |
| 429 | その回の CardDex は以後叩かない（他源・他タイトルは既存どおり分離）。キューで 6h→24h→72h 再試行 |

- 通常回は公式一覧の差分だけで CardDex を叩かない。重い観測は発表・節目・
  30日棚卸し・再試行期限の対象弾だけなので、実使用は上限計算よりずっと少ない。
  棚卸しで未完了弾が多い回は10リクエストで打ち切り、残りは
  `source:<code>:carddex:cards` キュー（fetch_error）で次回以降に回る。
- `armed=false` のドライランは状態を書かない契約のため、カウンタは読み取り
  専用で残り枠を尊重し、使用数は監査 `carddex_usage.run_requests` にだけ出る。
  ドライラン自体は24時間に1回制限（`ingest_status.py`）。
- 正直な限界: `dry_run_requested` を手で繰り返す、モジュールを直接何度も
  呼ぶ等の運用外の反復は、1回上限10は効いても日次カウンタに残らない回が
  あり得る。GitHub Actions の IP は回ごとに変わり得るため、カウンタは
  IP 単位でなくシステム全体で数える保守側だが、同一 IP の他者は制御できない。
  CardDex の「1日」の境界は未確認のため UTC日で数え、900 の余白を置いている。
  画像 HEAD は目視済み候補の一度きり（表示済み行へは繰り返さない）で、
  API カウンタには含めていないが、間隔は api と共有している。

## CardDex 規約対応（https://carddex.dev/terms#ip、2026-12-17 確認）

- 表示: `index.html` に「Data by CardDex」+ https://carddex.dev リンクを常設。
- 最小フィールドのみ: 保持するのは弾・番号・日本語名・レアリティと、目視後の
  画像 URL、出典メタだけ。生応答、価格、`name_en`、Cardmarket / TCGplayer ID、
  HP 等はアダプタで捨てる（テストで固定）。CardDex 価格は使わない
  （価格は既存の別源）。本文キャッシュは commit しない。
- バルク再公開にしない運用範囲: 全カタログの取り込み・旧弾の一括バックフィルは
  しない。公式発表で検知した新弾だけを、セット一覧から1弾選んで観測する。
  競合 API は提供しない。公開されるのはアプリのマスターに変換された最小行だけ。
  長年積み上がれば相当部分に近づく可能性はあるため、TCGdex MIT 通知を
  相当部分か否かによらず `THIRD_PARTY_NOTICES.md` に常設し、CardDex から
  指摘があれば上記停止手順で対応する。
- 画像権利は規約が付与していない。目視ゲートは「正しいカードの絵か」の確認で
  あって許諾ではない。出典メタには
  `rights: not_granted_by_carddex_terms` を正直に残す。既存 Limitless 直リンクと
  同種のリスク判断である点は変わらない。
- レート制限回避はしない（キー追加・IP 分散・間隔短縮をしない）。
