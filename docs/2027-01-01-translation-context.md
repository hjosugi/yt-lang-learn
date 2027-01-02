# 配信字幕はどこまで文脈を渡すと読みやすくなるか

2027-01-01、英語のゲーム配信を日本語で追う人を想定。乾杯と銃撃で同じ「shots」が出てきても、話を止めずに意味をつかみたい。短い相づちを一つずつ訳すと意味を取り違え、何時間分もの会話を送り直すと待ち時間と利用量が増える。

**結論**　今の会話をまとめて訳し、その前後と場面の手掛かりを少しだけ添える。再生中は区間ごとに完成した訳を先に読み、再視聴には確認済みの結果を使う。音声認識で聞き違えた固有名詞は、文脈だけで元に戻せるとは限らない。

## 類似アプリの比較

公開コードは調査時の版にリンクした。ストア説明と公式ヘルプは提供元の説明で、内部の実装や精度は未確認。他社のアカウントや利用枠は使っていない。次節の数値はすべて yt-lang-learn で測った。

| 使う場面 | 製品と確認できた仕組み | 今回の判断 |
|---|---|---|
| 配信の途中から見る | [lasDoscas のストア説明](https://chromewebstore.google.com/detail/lasdoscas-dual-subtitles/loefcmgapbdgdldkcekokidchffegceg) は現在行と周辺最大3行だけを外部に渡し、訳を端末に保存する。 | 直近の発言を重視。行数に加えて文字数を制限し、長い一行が予算を使い切るのを防ぐ。 |
| 作品の冒頭と終盤で呼び方を揃える | [SubVoya のストア説明](https://chromewebstore.google.com/detail/subvoya-ai-bilingual-subt/cjjfcdihijkoengkilnknecmpbapipcm) は全編の字幕か音声を先に分析し、過去の結果をクラウドで再利用する。 | 全編がまだ存在しないライブでは、動画名とチャンネル、短い場面メモを使う。メモ生成だけの追加リクエストは行わない。 |
| 一つ前の話題と次の返答を踏まえる | [VideoLingo の分割・前後参照](https://github.com/Huanshere/VideoLingo/blob/5cf054c879d53431dba5fff35efcb20aee99ded2/core/_4_2_translate.py#L35-L60) は前3行、後2行を取り出し、用語と全体の主題を組み合わせる。 | 隣接行の取り方を照合。こちらでは前128文字、後80文字まで。12秒を超える間が空けば別の会話として扱う。 |
| 翻訳を待ちながら視聴する | [AST のストア説明](https://chromewebstore.google.com/detail/ast-ai-subtitle-translato/ccejdofkiceeaaamfcbbmddoeahmnodi) は速い翻訳を先に出し、言語モデルで後から訳す。 | 最初の英日訳は端末で作る。別の翻訳先を使うときだけ「仮訳」と表示。失敗時は一度知らせる。 |
| シークしてすぐ読みたい | [YouTube AI Summarizer & Bilingual Subtitles のストア説明](https://chromewebstore.google.com/detail/youtube-ai-summarizer-bil/kahbbegchjjmfmhmnlofbfclofpmiico) は先読みし、シーク後は移動先から処理する。要約と訳を端末で7日間保管する。 | 録画の再開時に過去45秒を先に訳す動作を避ける。直前の字幕も表示する設定なら、隣接する最大2区間を含める。履歴の訳には一律の削除期限を付けない。 |
| 字幕の差し替え後に再開する | YouTube Gemini Translator は[直前の文脈を語調や用語に使い](https://github.com/NANMAZINO/youtube-gemini-translator/blob/6e2ac0bfbf4e1ac9ef62e29c72d32a5b539e6877/extension/adapters/gemini/client.ts#L274-L293)、[元字幕全体の識別値と区間ごとの一致](https://github.com/NANMAZINO/youtube-gemini-translator/blob/6e2ac0bfbf4e1ac9ef62e29c72d32a5b539e6877/extension/domain/resume/resume-resolver.ts#L192-L229)を使って再開先を決める。 | 翻訳中に元の行が変わった場合は書き込まない。動画、翻訳先、モデル、推論設定、全文脈が同じ場合にだけ応答を再利用し、時刻は現在の字幕に合わせる。 |
| 通信が途切れる | Subtide は[動画と翻訳方向を使う拡張の保存処理](https://github.com/rennerdo30/subtide/blob/ab6da397fdfaa0076fed151f69935f5861eb16ca/extension/src/lib/cache.js#L11-L49)と、[処理済みのまとまりを24時間保管するサーバー側の実装](https://github.com/rennerdo30/subtide/blob/ab6da397fdfaa0076fed151f69935f5861eb16ca/backend/utils/partial_cache.py#L1-L47)を持つ。 | 完成した区間は SQLite に残し、抜けた区間だけ再試行。途中経過はプレーヤーだけに渡し、回答全体の再利用には全行の検証を求める。 |
| 原文が長く返答の重複が多い | [contextsub の翻訳処理](https://github.com/jefrnc/contextsub/blob/f0403c3c5fcae3950c9b45f422414018fbd589af/lib/translate.py#L43-L71) は連番付きの本文をまとめて送り、対応する訳を返させる。 | 通常は行番号と訳だけを受け取る。行を結合する場合は終端番号、認識を修正する場合だけ修正原文を加える。 |
| 発言途中で文が変わる | [Whisper-Streaming の確定処理](https://github.com/ufal/whisper_streaming/blob/6da90b44b7e50d79695e68166d2a2c7609c75abb/whisper_online.py#L396-L416) は2回の認識結果で先頭から一致する範囲を確定する。 | 音声認識と字幕翻訳は別の段階。翻訳では再推論の費用を避け、1回の応答内で閉じた行を順に検証する。行番号に穴があればその先の表示を待つ。 |
| 音声の聞き違いがある | [Trancy の AI 字幕](https://www.trancy.org/en/ai-subtitle) は YouTube 音声を非同期で認識し、速い発話や長い動画に課題があると説明する。 | 翻訳では明らかな誤認だけ補正する。原音や映像を見ない翻訳に人名や出来事を創作させない。 |
| 語学学習で原文を確かめる | [Language Reactor の Pro 説明](https://dev.languagereactor.com/pro-mode) は Netflix 向け機械翻訳に逐語理解の用途も示す。[Immersive Translate](https://immersivetranslate.com/en/docs/features/video-subtitles/) は YouTube の二言語字幕を自動表示できる。 | 元の語順や語の確認には原文を残す。日本語側は、会話を追うために自然な言い方を求める。 |

## 文脈とトークンの比較

同じ配信の約68秒、原文27区間を固定。入力だけを変え、アプリが組み立てた文字列を `tiktoken` の `o200k_base` で数えた。比較対象はこのアプリの依頼文。各社の内部指示、CLI の起動コスト、システム文、推論、請求額は含まない。動画名、チャンネルと翻訳条件は共通。後続を参照できる旨の指示も固定した。

| 対象行以外に渡す会話 | 入力の推定トークン | 会話なしからの増分 |
|---|---:|---:|
| なし | 449 | 0 |
| 前3行 | 474 | 25 |
| 前3行・後2行 | 488 | 39 |
| 前3行・後2行と短い場面メモの例 | 502 | 53 |
| 前15行・後10行 | 606 | 157 |

旧版 `86e4bef` の依頼文は693、新版は488。実際に得た25件の訳を、修正していない原文まで返す旧形式に戻すと639、新形式では423。合計は **1,332 → 911（約32%減）**。同一の訳で書式を比較した値で、旧版と新版を別々に生成して品質や料金を比較した値ではない。ライブで仮訳のまま止まっていた区間では、新たに本翻訳が走るので利用量が増えることもある。

[文脈の長さを調べた研究](https://aclanthology.org/2022.lrec-1.323/)では、曖昧さの種類により必要な手掛かりの距離や前後方向が異なる。英語からポルトガル語を対象とした結果で、英日での最適な行数を示すものではない。[字幕向けの翻訳研究](https://aclanthology.org/W19-5209/)は短い応答に文をまたぐ情報を活用している。このアプリの数値は費用と遅延を抑えるための初期値。後続行がまだないときは受信済みの会話を使う。

## 何が改善し、どこで失敗したか

- 画像の区間では27行とも端末の仮訳が残っていた。4秒ごとに異なる発言を追加する1分の再現で、旧版は本翻訳0回。仮訳側が本翻訳の待ち始めを消していた。修正後は待ち時間を含む75秒のテストで3行ずつ5回、未確定0行。外部応答は模擬。
- 当時の設定の Claude Code で1回だけ試した。最初の検証可能な訳は16.66秒、終了は18.89秒。実画面に届くまでには更新間隔も加わる。飲み物の場面で「みんなを撃つ」が「みんなでショット！」に変化。「How sweet!」は「なんて優しいの！」になった。一方、原文に魚の話が誤って混じる箇所では不自然な直訳が残った。場面メモの返却はなかった。最終版では話者と場面の区切り、メモに関する指示を微調整した。
- 端末内の FuguMT で自作の12組を比較した。6組で文言が変化。飲み物の話の「More shots!」は「もっとショット!」、敵が近くにいる場面では「もっと撃つぞ!」。一方、ケーキと贈り物で「How sweet!」はどちらも「なんて甘いんだろう」。文言が変わった割合は正解率を表さない。二文の区切りが出力から消えた場合は単独で訳し直す。
- [Google のライブ翻訳事例](https://research.google/blog/stabilizing-live-speech-translation-in-google-translate/)を参考に、表示が書き換わる回数と初回表示までの時間を区別した。30分・450区間の消音した見本で初見の読み違いを確認し、仮訳表示をプレーヤー、字幕一覧、履歴に付けた。外部応答は模擬。検索や再読のために文脈用の外部呼び出しは増やさない。

## 5方式の再利用と途中表示

| 方式 | 今回使う入力と返答 | 検証した範囲 |
|---|---|---|
| [Claude Code](https://code.claude.com/docs/en/headless) | 対応版で `stream-json` の本文差分を読み、終了結果で確定 | 実際の配信字幕1回と模擬CLI |
| [Codex](https://developers.openai.com/codex/noninteractive/) | `exec --json` の完了した回答を読み、最終出力ファイルを優先 | 模擬CLI。文字単位で早く届く保証はない |
| [Muse Code](https://dev.meta.ai/docs/muse-code/extending) | `exec --json` の対応する本文差分を読む | 模擬CLI。この端末に実行ファイルなし |
| [Hermes Agent](https://hermesagent.com/docs/reference/cli-commands/) | `-z` の標準出力を受信。最後に一括で返す版は終了まで待つ | 模擬CLI |
| 端末内 | 短い隣接文を組にして訳し、視聴中は最初の最大2文を先に反映 | インストール済みの英日モデル |

外部4方式は同じ依頼の検証済み応答をメモリに最大64件、端末内は周辺文を含む同じ入力を最大512件まで保持する。どちらも再起動で消える。保存済みの訳は別に SQLite に残り、同等以上の品質なら再送を省く。翻訳方法の変更だけでは過去の同等品質の訳を再生成しない。手直しと投稿者の訳は優先する。

[OpenAI](https://developers.openai.com/api/docs/guides/prompt-caching/) と [Anthropic](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) のプロンプトキャッシュは先頭部分の一致やモデルごとの条件がある。固定の指示を先に置き、変わる会話は後に置く。短い依頼に余分な文章を足して最低長に合わせることはしない。CLI 内部のキャッシュ命中と割引は未確認。

## 再確認

導入済みの端末内モデルと模擬CLIで確認する。配信の原文、実際の応答や認証情報はリポジトリに含めない。

測定に使ったスクリプトは 0.5.5 で削除しました。次の手順は [v0.5.4](https://github.com/hjosugi/yt-lang-learn/tree/v0.5.4) を取り出して実行します。

```sh
.venv/bin/python scripts/check_translation.py
.venv/bin/python -m pytest -q tests/test_translation_context.py
npm test
```

## 0.5.4 での追試

視聴中に最初の訳を読み始められるよう、動画と一覧、読み返しで訳文の前に付けていた状態名を取り除いた。意味を取り違えやすい短い返事は、前の発言との間が2.5秒以内で文脈が一致する場合に訳し分ける。口語の展開や授受の方向の補足は端末内モデルへの入力だけに適用する。翻訳候補の先頭で二人分の文が混ざった場合、同じ探索で返った別候補の区切りも確認する。

- 使い捨ての見本で「I got you some flowers.」が「花をもらったよ。」になった。入力を「I prepared some flowers for you.」にしたところ、贈り手と受け手の関係が直った。文体の硬さと、人名を普通名詞として訳す誤りは残る。
- 保存済みの英語配信字幕から時間差2.5秒以下、合計96文字以内の隣接120組を乱数シード20270101で抽出。単独で推論し直した行は87から79に減り、空の訳は前後とも0。訳の正解率を示す測定ではない。
- [Claude Code の途中出力](https://code.claude.com/docs/en/headless)と [Codex の JSONL 出力](https://developers.openai.com/codex/noninteractive/)を、自作の英日6行で1回ずつ計測。Claude Code 2.1.358（Sonnet、low）は最初の完結した行が2.20秒、終了3.34秒。Codex CLI 0.180.0（gpt-6.3-astra、low）は完了したメッセージが7.08秒、終了7.79秒。この実行では行ごとの差分は届かなかった。ネットワークや混雑に左右される。
- 依頼前の待ち時間も分けて測った。視聴中のライブは終止符のある最初の発言をすぐ依頼し、その後の小さな依頼は前の開始から8秒以上空ける。短い発言を4秒ごとに15回与える模擬試験で、前の方式は最初に8秒待って合計5依頼、新方式は最初に待たず合計8依頼。速さを優先した分、利用枠の消費が増える場合がある。録画の再生位置付近は最初の8〜12行を優先し、既に先読みできている区間は従来どおりまとめる。
- 1行でも返答の途中に検証済みの訳を出せる。Brave の消音環境で、模擬応答の1行が届いてから画面で検出するまでの一例は0.55秒。停止中に視聴回数は増えず、保存されたのは確定後の訳だけだった。読んでいる間にも新しい訳に切り替わる。
