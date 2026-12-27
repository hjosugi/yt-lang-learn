# yt-lang-learn

YouTube を2言語の字幕で見て、気になったフレーズを残し、忘れたころに復習するための道具です。
ローカルで動くサーバーと、Chrome / Brave の拡張機能 (デベロッパーモードで読み込む) でできています。

- **2言語字幕**　原文と訳を動画に重ねます。長さ、同時に出す数、残す時間、大きさ、位置を選べます。
- **字幕がない動画とライブ**　この PC の中で音声認識し、字幕を作ります。
- **修正と翻訳**　Claude Code、Codex、Hermes Agent のうち、契約中のものに頼みます。API キーは使いません。
- **履歴**　見た動画、回数、時間、字幕の全文を手元の SQLite に残し、字幕の言葉でも探せます。
- **フレーズと復習**　再生中に保存するか、全文から候補を選び、間隔をあけて復習します。
- **動画の保存**　字幕とコメント付きの MKV / MP4 を作ります。

言語は英語と日本語に限りません。外国語の動画には「自分の言語」の訳、自分の言語の動画には「学ぶ言語」の訳が付きます。

## 使い始める

必要なもの: [uv](https://docs.astral.sh/uv/)、ffmpeg、Deno か Node.js、Claude Code か Codex か Hermes Agent のログイン。

```sh
git clone https://github.com/hjosugi/yt-lang-learn
cd yt-lang-learn
uv sync
cp .env.example .env    # 保存先などを変えるときだけ中身を書く
uv run ytll serve
```

1. `brave://extensions` (Chrome は `chrome://extensions`) を開き、「デベロッパーモード」をオンにします。
2. 「パッケージ化されていない拡張機能を読み込む」で、このリポジトリの `extension` フォルダを選びます。
3. 開いたままの YouTube のページは再読み込みします。

履歴と復習のページは <http://127.0.0.1:4820/> です。ログイン時にサーバーを自動で動かすには `uv run ytll service` を実行します (systemd)。

## 字幕ができるまで

| 動画 | 使う字幕 |
| --- | --- |
| 投稿者の字幕がある | その字幕。自分の言語の字幕もあれば、AI を使わず訳として並べる |
| 自動字幕だけある | 自動字幕を AI が文に直して訳す |
| 字幕がない | 音声を取得し、再生位置の少し先から認識する。初回は `base` (約 150 MB) と `small` (約 500 MB) のモデルを取得する |
| ライブ配信 | 拡張機能のボタンから「再生中の音声から字幕を作る」を押す。話してから十数秒遅れて出る |

AI に送るのは、再生位置から先の約5分ぶんの字幕だけです。続きは見進めたときに送ります。
字幕は一度作れば保存され、同じ動画では送り直しません。

再生中の操作:

| キー | 動作 |
| --- | --- |
| Alt + , | 今の字幕の頭に戻る。続けて押すと1つ前 |
| Alt + . | 次の字幕 |
| Alt + Shift + P | 今の字幕をフレーズに保存。文の一部を選んでいれば、その部分だけ |
| Alt + Shift + S | 字幕の表示を切り替え |

## コマンド

URL は引用符で囲んでください。囲まないと、シェルが `?` を記号として解釈します。

```sh
uv run ytll prepare 'https://www.youtube.com/watch?v=...'   # 最後まで字幕を作る
uv run ytll sub 'URL' -f srt --lines both                   # 字幕を書き出す (srt / vtt / txt)
uv run ytll phrases 'URL'                                   # 全文からフレーズの候補を選ぶ
uv run ytll video 'URL' --comments                          # 字幕とコメントを切り替えられる MKV
uv run ytll video 'URL' --comments --burn --from 10:00 --to 12:00   # 書き込んだ MP4 を一部だけ
uv run ytll history 言葉
uv run ytll review
uv run ytll backup                                          # Google Drive (rclone の gdrive:) に控えを置く
```

動画は `~/Videos/yt-lang-learn` にできます (`.env` の `YTLL_VIDEOS` で変更可)。配信のアーカイブではチャットが、通常の動画ではコメントが流れます。
コメントに `1:23` のような時刻があればその場面で、なければ高評価順に全体へ散らして表示します。

## 復習を定期的に知らせる (Hermes)

Hermes の cron は、AI を呼ばずにスクリプトの出力だけを送れます (`--no-agent`)。この方法ならトークンを使いません。

1. この PC で `uv run ytll backup` を実行し、`review.json` を Google Drive に置きます。
2. Hermes のゲートウェイと rclone が動く端末で、次を実行します。

```sh
cp hermes/ytll-review.py ~/.hermes/scripts/
hermes cron create '0 8 * * *' --name yt-lang-learn --no-agent \
  --script ytll-review.py --deliver telegram
hermes cron run yt-lang-learn    # すぐに1回試す
```

復習するものがない日は何も届きません。答え合わせは履歴と復習のページで行います。

## データと安全

- データは `~/.local/share/yt-lang-learn` にあります (`.env` の `YTLL_HOME` で変更可)。外に出るのは、AI に送る字幕と、`ytll backup` の控えだけです。
- サーバーは `127.0.0.1` だけで待ち受け、この拡張機能と自分のページ以外からの要求を断ります。
- 字幕は他人が書いた文章なので、AI は道具なし、空のフォルダで起動し、答えはデータとしてだけ読みます。
- 動画の保存は、許可されている内容と範囲で使ってください。

## 開発

```sh
uv run pytest
node --test tests/*.test.js
uv run ruff check . && uv run ruff format --check .
```

| パス | 内容 |
| --- | --- |
| `ytll/engine.py` | 次に何をするか (取得、認識、翻訳) を再生位置から決める |
| `ytll/text.py` | 字幕の解析、区切り、2つの言語の対応付け |
| `ytll/ai.py` | AI の CLI の呼び出しと、答えの検査 |
| `ytll/asr.py` | faster-whisper による音声認識 |
| `ytll/export.py` | SRT / VTT / ASS と動画の作成 |
| `ytll/server.py`, `ytll/web/` | API と、履歴と復習のページ |
| `extension/` | 字幕の表示、一覧、音声の取り込み |

字幕と動画の取得は [youtube-tools](https://github.com/hjosugi/youtube-tools)、画面に重ねる考え方は [smart-youtube-comment](https://github.com/hjosugi/smart-youtube-comment) をもとにしています。

ライセンスは 0BSD です。
