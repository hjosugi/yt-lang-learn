# yt-lang-learn

YouTube を2言語の字幕で見て、気になったフレーズを残し、忘れたころに復習するための道具です。
ローカルで動くサーバーと、Chrome / Brave の拡張機能 (デベロッパーモードで読み込む) でできています。

- **2言語字幕**　原文と訳を動画に重ねます。区切り方、書体、色、大きさ、位置を選べます。動かすことも、たたむこともできます。
- **話者**　声をこの PC の中で聞き分け、話す人が変わるところに名前と色を付けます。名前は自分で付けられます。
- **字幕がない動画とライブ**　この PC の中で音声認識し、字幕を作ります。
- **翻訳**　英語から日本語へは、この PC の中だけで訳せます。ほかの言語や、より自然な訳には、契約中の Claude Code、Codex、Hermes Agent、Muse Code を選べます。翻訳サービスの API キーをこのアプリに登録する手順はありません。各 CLI の契約・課金設定は別途確認してください。
- **聞き取りの練習**　聞き逃した場面を Alt + M で残し、動画の声で聞き直します。初期値は1日3問です。
- **字幕を読む**　全文を、話している単語を追いながら読めます。単語を押すと、そこから再生します。
- **履歴と検索**　見た動画、回数、時間、字幕の全文を手元の SQLite に残します。言葉で探すと、それを話している場面が見つかります。
- **フレーズ**　再生中に保存するか、全文から候補を選び、間隔をあけて復習します。YouTube の横で一覧を開けます。
- **Git と Hermes**　フレーズと直した訳を自分の Git リポジトリに記録し、ほかの PC と合わせます。Hermes Agent との会話からも使えます。
- **動画の保存**　自分で指定した動画だけ、字幕とコメント付きの MKV / MP4 を作ります。

言語は英語と日本語に限りません。外国語の動画には「自分の言語」の訳、自分の言語の動画には「学ぶ言語」の訳が付きます。

## 使い始める

[uv](https://docs.astral.sh/uv/)、Git、ffmpeg（ffprobe を含む）、Deno または Node.js を用意します。配布されたソースを展開済みなら、そのフォルダーで `uv sync --frozen` から開始します。

```sh
git clone https://github.com/hjosugi/yt-lang-learn
cd yt-lang-learn
uv sync --frozen
# 保存先を変える場合は .env.example を参考に .env を作成
uv run ytll model       # 英日の翻訳モデルを取得する
uv run ytll serve
```

1. `brave://extensions` (Chrome は `chrome://extensions`) を開き、「デベロッパーモード」をオンにします。
2. 「パッケージ化されていない拡張機能を読み込む」で、このリポジトリの `extension` フォルダを選びます。
3. 開いたままの YouTube のページは再読み込みします。

起動後は [今日の聞き取り](http://127.0.0.1:4820/#review) と [視聴履歴](http://127.0.0.1:4820/#history) を開けます。更新時には拡張機能の管理ページで「再読み込み」を押し、開いていた YouTube のタブも更新してください (`brave-flags.conf` で読み込んでいるときは、下の「自動で動かす」を参照)。ストアへの登録は不要です。

サーバーを動かしたまま別の端末で `uv run ytll open` を実行すると、学習用の Brave または Chromium を開けます。拡張を読み込んだ専用プロファイルを使います。動画へ直接進むには `uv run ytll open 'https://www.youtube.com/watch?v=...&t=90s'` を使います。

### 自動で動かす

```sh
uv run ytll service            # ログイン時にサーバーを起動する (systemd)
uv run ytll service --backup   # 加えて、Google Drive への控えを1日4回とる
```

Linux の Brave なら、拡張機能も設定ファイルから読み込めます。`~/.config/brave-flags.conf` に次の1行を書き、Brave を起動し直します。

```text
--load-extension=/絶対パス/yt-lang-learn/extension
```

この方法では、更新後に Brave を完全に終了して起動し直します。デベロッパーモードがオフのまま管理ページの「再読み込み」を押すと、拡張機能が無効になります。

`ytll serve` を手動で起動していた場合は、同じポートを使うためサービスを登録する前にそのプロセスを終了してください。Drive を使う場合は `rclone` の接続設定が必要です。

## 字幕ができるまで

| 動画 | 使う字幕 |
| --- | --- |
| 投稿者の字幕がある | その字幕。自分の言語の字幕もあれば、AI を使わず訳として並べる |
| 自動字幕だけある | 自動字幕を文に区切って訳す |
| 字幕がない | 音声を取得し、再生位置の少し先から認識する。初回は `base` (約 150 MB) と `small` (約 500 MB) のモデルを取得する |
| ライブ配信 | 拡張機能のボタンから「再生中の音声から字幕を作る」を押す。処理時間に応じて数秒以上遅れる。配信後の字幕も再確認する |

訳の質は、拡張機能のボタンの「訳と履歴」で選びます。最初は「速い」です。

| 訳の質 | 訳す場所 | 向いている使い方 |
| --- | --- | --- |
| 速い | この PC の中 (英語から日本語だけ) | 字幕を外部に送らない。直訳になりやすい |
| 高い | Claude Code (Sonnet) か Codex | 会話の流れ、口調、慣用句を訳に反映する |
| 最高 | Claude Code (Opus) か Codex (深く考える) | いちばん自然な訳。利用枠を多く使う |

「高い」「最高」では、できるまでの間だけ「速い」の訳を先に出します。質を上げると、見ている場面から先を訳し直します。手で直した訳と投稿者の訳は変えません。使う CLI は「設定」で選べます。
外部の AI に翻訳を依頼する場合は、字幕を前後の文脈と一緒に分割して送ります。全文処理では長い動画ほど回数が増えます。既存の訳は保存されます。再取得で元の区間が変わった場合は新しい字幕を使います。

単語の時刻がある行は、話している語に印が付きます。単語をクリックすると少し手前から再生します。

### 話者の聞き分け

動画の音声を一時的に取得し、見ている位置から5分先までを1分ずつ調べます。判定はこの PC の中だけで行い、調べ終えた音声は削除します。声が2人以上いるときだけ名前と色が付きます。一覧で「話者 1」を押すと名前を付けられます。似た声、重なった声、短い相づちは取り違えることがあります。字幕に話者の交代を示す `>>` があれば、判定を使わなくてもそこで字幕を分けます。

初回に約32 MBのモデルを取得します。使わないときは「声で話者を聞き分ける」を外してください。

### 字幕の見た目と一覧

拡張機能のボタンを押すと設定が開きます。見本は、見ている動画の字幕です。

| 場所 | 選べること |
| --- | --- |
| 字幕 | 出す行 (原文・訳・話者名)、上に置く行、区切り、同時に出す数、残す時間、一覧を開く場所、左の一覧の幅 |
| 見た目 | 字幕の最大幅、書体、太さ、大きさ、色、背景の濃さ、話している単語の示し方、位置、明るさ |
| 訳と履歴 | 訳の質、話者の聞き分け、この言語の動画を履歴に残すか |
| この動画 | 字幕を読む、練習する、最後まで作る、再生中の音声から作る、キー操作 |

区切りの「意味のまとまり」は、文の終わりと話者の交代で字幕を分けます。すぐ終わる返事は、読み終える時間が過ぎるまで残します。

「字幕」→「同時に出す字幕」で2つか3つを選ぶと、切り替え方を選べます。「まとめて切り替える」では、たとえば1〜3個目を同じ位置に表示し、話している字幕に枠を付けます。4個目で次の3つに入れ替わります。「1つずつ送る」は今の字幕の上に直前の字幕を残します。ライブなどで先の字幕が届いていないときは、届いた分だけ表示します。

折り返しを減らすには「見た目」で「字幕の最大幅」を広げます。動画の幅の50～100%から選べます。初期値は96%で、両端には少し余白が残ります。変更はその場で反映され、次の動画にも引き継がれます。

動画の字幕にポインターを重ねると、移動と折りたたみのボタンが出ます。表示場所は拡張メニューの「字幕」→「字幕の一覧を開く場所」で選びます。

- 画面の左や動画の中では、大きさを変えたり、たたんだりできます。たたんだ一覧は、箇条書きのアイコンで開きます。
- サイドパネルは動画のタブだけに表示されます。別のタブに移ると隠れ、元の動画のタブに戻ると再表示されます。
- 「別のタブ」で一覧専用のタブを開くこともできます。「フレーズ」に切り替えると、保存した表現が並びます。

一覧のしおりボタンでその行をフレーズに保存できます。原文を選んでから押すと、選んだ部分だけが保存されます。保存すると一時的にチェックが付きます。

### YouTube での操作

| キー | 動作 |
| --- | --- |
| Alt + M | 今の場面を今日の復習に入れる。動画は止まらない |
| Alt + R | 字幕を隠し、直前の一言を 0.8× で再生して止める |
| Alt + , | 今の字幕の頭に戻る。続けて押すと1つ前 |
| Alt + . | 次の字幕 |
| Alt + Shift + P | 今の字幕をフレーズに保存。文の一部を選んでいれば、その部分だけ |
| Alt + Shift + S | 字幕の表示を切り替え |

## 学習のページ

| ページ | できること |
| --- | --- |
| 今日の聞き取り | 聞き逃した場面、復習日が来た表現、配信でよく出る言い回しを初期設定で1日最大3問 (設定で1〜10問) |
| 視聴履歴 | 動画と話した場面の検索。動画ごとに「聞き取り」「字幕を読む」「保存・管理」 |
| フレーズ | 「復習待ち」「学習中」「候補」を切り替え、動画の声を再生。意味とメモを編集 |
| 作成状況 | 動画の保存の進み具合 |
| 設定 | 言語、翻訳、話者、明るさ、履歴に残す言語、音声認識、Git、Hermes、1日の量 |

**字幕を読む**　会話形式で前後を含めて一度に7行表示します。連呼は回数を選んで再生でき、「元の区間ごと」で全区間に戻せます。時刻欄には `54:04` や `1:23:45.6` を入力できます。原文と訳の両方で検索できます。

**聞こえなかった数語を繰り返す**　保存済み動画の原文をドラッグして「選んだ部分を再生」を押します。「リピート」でその部分だけを繰り返し、「文全体を再生」で戻ります。選択した語の時刻がある場合に、字幕と聞き取りの両方で使えます。聞き取りのメモは原文のすぐ下に表示します。

**場面を聞き比べる**　字幕から語句を選択するか、フレーズ帳から直接開きます。`kind of` と `kinda` のような表記の違いも一緒に探します。履歴からの検索は Enter キーでも実行できます。

**訳を編集**　選択した発話の訳を手元で修正します。複数の発話がつながっている場合も、区切りごとに保存します。同じ画面から「元の訳に戻す」を選べます。修正は再生字幕と新たに出力するファイルに反映されます。保存済みの MKV は `ytll repack` で更新版を別に作ります。

**再生**　保存済みの動画はローカルで聞けます。Space か K で再生と停止、← → で前後の発話、↑ ↓ かクリックで単語から再生します。R は先頭から、L は繰り返し、S は 1× と 0.8× の切り替えです。未保存の動画は YouTube で再生します。埋め込みが制限されている場合は「YouTube で開く」を使います。

**履歴**　拡張が動いているブラウザーで再生した動画が対象です。以前の履歴は Google Takeout の `watch-history.json` を「視聴履歴」から取り込めます。非公開動画、削除済み動画、取得制限などで字幕が取得できないことがあります。過去の再生時間を推測で補うことはありません。履歴に残す動画の言語は「設定」で選べます。外した言語でも字幕は出ます。

## コマンド

`'URL'` は動画の URL に置き換え、引用符で囲んで実行します。`ytll` を PATH に追加済みなら `uv run` は省略できます。

```sh
uv run ytll prepare 'https://www.youtube.com/watch?v=...'   # 最後まで字幕を作る
uv run ytll sub 'URL' -f srt --lines both                   # 字幕を書き出す (srt / vtt / txt)
uv run ytll phrases 'URL'                                   # 全文からフレーズの候補を選ぶ
uv run ytll video 'URL' --comments                          # 字幕とコメントを切り替えられる MKV
uv run ytll video 'URL' --comments --burn --from 10:00 --to 12:00   # 書き込んだ MP4 を一部だけ
uv run ytll repack 'URL'                                    # 保存した動画の字幕だけを新しくする
uv run ytll history 言葉
uv run ytll import-history watch-history.json               # Google Takeout の再生履歴を取り込む
uv run ytll import-history watch-history.json --captions    # 過去の字幕も順次取得（サーバー起動中）
uv run ytll timings 'URL'                                   # 既存の自動字幕の単語時刻を取得
uv run ytll timings 'URL' --align                           # 保存済みの英語音声と手動字幕を照合
uv run ytll review
uv run ytll git                                             # フレーズなどを git のリポジトリに記録し、同期する
uv run ytll hermes                                          # Hermes Agent からフレーズ集を使えるようにする
uv run ytll backup                                          # Google Drive (rclone の gdrive:) に控えを置く
```

動画は `~/Videos/yt-lang-learn` にできます (`.env` の `YTLL_VIDEOS` で変更可)。配信のアーカイブではチャットが、通常の動画ではコメントが流れます。
コメントに `1:23` のような時刻があればその場面で、なければ高評価順に全体へ散らして表示します。

## PC の Muse Code で復習する

[Muse Code の拡張機能](https://dev.meta.ai/docs/muse-code/extending)を使います。CLI をインストールしてログインし、Linux では次の例のように登録します。音声の再生には ffmpeg、ffplay と PC の音声出力を使います。別のインストール先を使う場合は実際の `ytll` の絶対パスを指定します。

```sh
mkdir -p "$HOME/.config/muse/skills/ytll-listen"
cp .agents/skills/ytll-listen/SKILL.md "$HOME/.config/muse/skills/ytll-listen/"
muse mcp add ytll --user -e "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" -- "$PWD/.venv/bin/ytll" mcp
uv run ytll study                       # 今日の問題を一問ずつ
uv run ytll study --video 'URL'         # この動画の自由練習。成績は記録しない
```

`ytll study` は起動時に `muse usage --json` で利用状況を確認します。短時間または週間の上限に達しているときは再開予定時刻を表示し、同じ練習を学習用ブラウザーで開きます。CLI が状況を返さない場合は通常どおり Muse の起動を試みます。ブラウザーからは「Muse で復習」の「利用枠を確認」で確認できます。

今日の復習では本人が選んだ評価だけを記録します。日付の切り替えは PC の現地時刻で午前4時です。動画を保存していなければ、その場面の時刻リンクを開けます。ブラウザー側の「Muse で練習」から教材と結果を手動で受け渡す方法もあります。

### 必要な場面だけ AI で整える

```sh
uv run ytll coach --limit 3                             # 今日のうち最大3場面を1回の依頼で解説
uv run ytll polish 'URL' --from 54:00 --batches 1 --lines 30
```

`coach` と `polish` は Muse Code を使います。後者の `--lines` は既定で1回30行です。`--batches 0` は最後まで依頼する指定で、長い配信では回数が増えます。「字幕を読む」の「Muse で解説」では選んだ語と前後の発話だけを送り、同じ解説を再利用します。手動で直した訳を自動処理で上書きしません。

## Git に記録する

「設定」の「Git」に記録先のフォルダーを書き、「今すぐ記録」を押します。まだないフォルダーか空のフォルダーなら、リポジトリを作ります。既存のリポジトリも指定できます。その中のほかのファイルには触れません。

| ファイル | 内容 |
| --- | --- |
| `phrases.tsv` | フレーズ、訳、メモ、例文、動画と時刻。すべての PC で共有する |
| `<PC の名前>/reviews.tsv` | 復習の日時と結果 |
| `<PC の名前>/translations.tsv` | 直した訳 |
| `<PC の名前>/history.tsv` | 視聴履歴。「視聴履歴も記録する」を選んだときだけ |

サーバーの稼働中は10分ごとに、変わったときだけコミットします。リモートがあれば取り込んでから送ります。ほかの PC で足した、直した、消したフレーズは、この PC にも反映します。両方で直したフレーズは、この PC の内容が残ります。リモートは自分で追加してください。公開リポジトリでは記録した内容がすべて公開されます。

```sh
git -C ~/yt-notes remote add origin git@github.com:ユーザー名/yt-notes.git
```

## Hermes から使う

`uv run ytll hermes` を実行すると、この PC の Hermes Agent に、フレーズ集と聞き取りの道具 (MCP) と使い方 (スキル) を登録します。「保存したフレーズから、断るときの言い方を探して」のように話しかけられます。

フレーズのページの「表示中のフレーズを Hermes に送る」は、`hermes send` で Telegram などに届けます。AI は使いません。送り先は「設定」の「Hermes」で変えられます。先に `hermes gateway setup` で送り先をつないでください。

Telegram などをつないだ Hermes が別の PC にあるときは、「送信に使う PC」に SSH の接続先 (例: `nixos`) を入れます。`ssh nixos hermes send --list` がパスワードなしで通れば使えます。

Hermes が別の PC で動いているときは、Git の記録先をその PC にも clone し、`.agents/skills/ytll-phrases` を `~/.hermes/skills/` に置けば、`phrases.tsv` を読んで答えます。

## 復習を定期的に知らせる (Hermes)

Hermes の cron は、AI を呼ばずにスクリプトの出力だけを送れます (`--no-agent`)。この方法ならトークンを使いません。

1. この PC で `uv run ytll service --backup` を実行し、`review.json` を Google Drive に定期的に置きます。
2. Hermes のゲートウェイと rclone が動く端末で、次を実行します。

```sh
cp hermes/ytll-review.py ~/.hermes/scripts/
hermes cron create '0 8 * * *' --name yt-lang-learn --no-agent \
  --script ytll-review.py --deliver telegram
hermes cron run yt-lang-learn    # すぐに1回試す
```

別の端末で動かすときは、環境変数 `YTLL_REVIEW` に `gdrive:yt-lang-learn/review.json` を指定します。
ゲートウェイの `PATH` に rclone があることと、`--deliver` の送り先が設定済みであることも確かめてください。

復習するものがない日は何も届きません。答え合わせは「今日の聞き取り」で行います。

## データと安全

- データは `~/.local/share/yt-lang-learn` にあります (`.env` の `YTLL_HOME` で変更可)。YouTube への問い合わせやサムネイルの取得、初回のモデル取得で通信します。外部の翻訳や解説を選ぶと、各 CLI の接続先に字幕、動画名、チャンネル名が送られます。話者の聞き分けでは、見ている動画の音声を YouTube から一時的に取得します。
- サーバーは `127.0.0.1` だけで待ち受け、この拡張機能と自分のページ以外からの要求を断ります。
- 翻訳用の CLI は一時フォルダーで起動し、実行手段を個別に制限して、返答を JSON として検査します。親シェルの主要な API キーは渡しません。CLI 自体の設定、契約の利用枠、接続先による料金までは制御できません。通常の英日訳は端末内で完結します。
- `backup` は SQLite 全体、学習中のフレーズの TSV、今日の教材 `muse.txt`、通知用の `review.json` を指定先へコピーします。動画や音声モデルは含みません。教材には答えがあり、DB には視聴履歴があります。共有範囲を確認してください。通知用の JSON には日時と件数だけを書きます。
- 動画の保存は、許可されている内容と範囲で使ってください。

## 開発

```sh
uv run pytest
node --test tests/*.test.js
uv run ruff check . && uv run ruff format --check .
```

拡張機能を含めたテストは [ブラウザーでの確認](docs/validation.md#ブラウザーでの確認) を参照してください。

| パス | 内容 |
| --- | --- |
| `ytll/engine.py` | 次に何をするか (取得、認識、翻訳) を再生位置から決める |
| `ytll/text.py` | 字幕の解析、区切り、2つの言語の対応付け |
| `ytll/ai.py` | AI の CLI の呼び出しと、答えの検査 |
| `ytll/asr.py`, `ytll/localmt.py` | faster-whisper による音声認識と、端末内の英日翻訳 |
| `ytll/speakers.py`, `ytll/turns.py` | 声の聞き分け (別プロセス) と、話者の交代 |
| `ytll/quality.py` | 保存した訳のうち、どちらを残すか |
| `ytll/notes.py`, `ytll/hermes.py` | Git への記録と同期、Hermes との連携 |
| `ytll/reader.py`, `ytll/timing.py` | 会話のまとまり、単語時刻、前後の表示範囲 |
| `ytll/translations.py` | 訂正した訳と取り消し用の元の訳 |
| `ytll/textindex.py` | 字幕の全文検索のための索引 |
| `ytll/listening.py` | 聞き取りの問題を選ぶ |
| `ytll/export.py` | SRT / VTT / ASS と動画の作成 |
| `ytll/server.py`, `ytll/web/` | API と学習のページ |
| `extension/` | 字幕の表示、一覧、設定、音声の取り込み。`theme.css` と `theme.js` は学習のページと共通 |

設計の理由と確かめた範囲は次の文書にあります。

- [英語学習アプリ84件の比較](docs/app-map.md)
- [聞き取り練習の考え方](docs/listening-design.md)
- [ほかの学習サービスとの比較](docs/competitors.md)
- [動作確認](docs/validation.md)

字幕と動画の取得は [youtube-tools](https://github.com/hjosugi/youtube-tools)、画面に重ねる考え方は [smart-youtube-comment](https://github.com/hjosugi/smart-youtube-comment) をもとにしています。

アプリのコードは 0BSD です。[Bootstrap](https://getbootstrap.com/docs/5.3/getting-started/download/) のライセンスは `extension/bootstrap.LICENSE` にあります。[FuguMT](https://huggingface.co/staka/fugumt-en-ja) の [CTranslate2 版](https://huggingface.co/jkawamoto/fugumt-en-ja-ct2) 、話者の聞き分けに使う [pyannote segmentation 3.0](https://huggingface.co/pyannote/segmentation-3.0) (MIT) の [ONNX 版](https://huggingface.co/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0) と [WeSpeaker の ResNet34-LM](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM) (CC BY 4.0) は別途取得します。モデルや教材に付属する条件はそれぞれの配布元に記載されています。
