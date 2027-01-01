# 英語配信の聞き取りを助ける機能の比較

[2027年1月1日の配信字幕の文脈、翻訳の再利用、途中表示の比較](2027-01-01-translation-context.md)

[2026年12月30日のストア再調査と設定画面のレビュー](2026-12-30-subtitles.md)

2026-12-27 調査（日本時間）。対象は長時間の英語配信を楽しみながら、短く崩れた表現を聞き分けたい人。視聴を何度も止めると会話から置いていかれ、字幕を全件カードにすると復習が積み上がる。この二つの負担を判断の基準にした。

各サービスの記述は公式ヘルプ、製品ページ、掲載元のストア説明、公開ソースに基づく。第三者の製品では有料アカウントの実機試験や同じ配信での遅延比較を行っていない。記載が見つからない機能の有無、翻訳品質の優劣、プランや地域による差は未判定。下の表では、各製品から取り入れたい具体的な操作と、この実装での扱いを分けた。

## 視聴しながら会話に付いていく

| 調査先 | 公開されている操作・条件 | yt-lang-learn での判断 |
|---|---|---|
| [Language Reactor の開始手順](https://dev.languagereactor.com/help/start/NONE)・[表現の保存](https://dev.languagereactor.com/help/saving-words) | 二言語を同時表示し、辞書から文脈と元の再生位置を含めて保存。Phrase Pump で学ぶ項目も選べる。 | 聞こえた語を入力できない瞬間に、Alt + M で時刻だけを控える。辞書を開かず視聴継続。 |
| [Trancy](https://www.trancy.org/)・[モバイル版](https://www.trancy.org/mobile) | 動画を二言語で見ながら、シャドーイングや発話練習へ移れる。 | PC の再生画面から Alt + R で直前を字幕なしの0.8倍で聞く。話す練習と録音評価は未実装。 |
| [asbplayer の README](https://github.com/asbplayer/asbplayer)・[設定のソース](https://github.com/asbplayer/asbplayer/blob/main/docs/docs/reference/settings.md) | 字幕リストを移動し、反復、自動停止、無字幕区間の省略、Anki 用カード作成を切り替える。 | 配信中は自動停止を強制しない。聞き直しを選んだ場面の終わりだけ停止し、再生速度を戻す。 |
| [Language Learning with Netflix & YouTube-AFL](https://chromewebstore.google.com/detail/language-learning-with-ne/bekopgepchoeepdmokgkpkfhegkeohbl) | 掲載説明では YouTube の CC を前提に、字幕・単語・フレーズを保存。字幕一覧や一時停止も用意。 | 取得済みの原文・訳をまとめて SRT、VTT、TXT に出力。CC がないときは別に音声を認識。 |
| [VoiceTube の操作ガイド](https://jp.voicetube.com/tour)・[Pro](https://jp.voicetube.com/services/pro) | フレーズ移動、表示言語、文字サイズ、全文表示を調整。Pro は YouTube 動画の取り込みや発音分析も案内。 | 表示言語の順序、量、残す秒数、訳を隠す条件をそれぞれ設定。保存した全文はあとから検索可能。 |
| [Language Player](https://languageplayer.io/) | 二言語の字幕を見ながら単語をタップして辞書へ進める。 | 長い説明をプレーヤー上に重ねず、必要なときだけサイドパネルで前後を読む。辞書機能は未実装。 |

## 生配信・アーカイブと字幕がない時間

| 調査先 | 公開されている操作・条件 | yt-lang-learn での判断 |
|---|---|---|
| [YouTube の自動字幕](https://support.google.com/youtube/answer/6373554?hl=en)・[文字起こし](https://support.google.com/youtube/answer/15930243?co=GENIE.Platform%3DDesktop&hl=en) | 収録音や言語、配信条件によって自動字幕が遅れる。配信中の自動字幕と終了後に作成される字幕は異なり得る。 | 既存の投稿者字幕を優先。配信中の聞き逃しは時刻で記録し、アーカイブ化を再確認。再取得失敗時は既存の全文を保持。 |
| [Chrome の自動字幕と翻訳](https://support.google.com/chrome/answer/10538231?hl=en) | 対象音声から字幕を生成。端末で行う字幕処理と Google に字幕を送る翻訳ではデータの扱いが異なる。 | 対象タブの音声を本人の操作で取り込み、端末内の音声認識・英日訳と外部エージェントを選べる。 |
| [Immersive Translate の動画字幕](https://immersivetranslate.com/en/docs/features/video-subtitles/)・[ライブ向け説明](https://immersivetranslate.com/en/video/youtube-live-streaming-translator/) | リンク先のライブ向け説明では元字幕がない配信での制約と、アーカイブ後の字幕生成を案内。他の製品・提供経路は未判定。 | 既存字幕が取れない場合も、視聴しながら短い音声を順次認識。[生放送での計測](validation.md)は1番組。言語別の分布は未確認。 |
| [LiveTL の FAQ](https://livetl.app/faq) | 視聴者がチャットに書く翻訳を抽出する。 | 話者の発言とチャットは別に扱う。書き出した MKV では字幕・コメントを切り替えられる。チャット由来の文を聞き取り問題にしない。 |

## 覚える量を抑えて、別の場面で聞き直す

| 調査先 | 公開されている操作・条件 | yt-lang-learn での判断 |
|---|---|---|
| [Migaku の機能](https://migaku.com/faq/features) | 文、音声、画像、定義、動画のスクリーンショットを含むカードを作れる。 | 動画の時刻を保存し、選んで保存した映像から数秒の音声をその都度切り出す。カードごとのメディア複製を抑える。 |
| [eJOY の YouTube 学習](https://ejoy-english.com/en/help/learning-youtube-videos-on-ejoy-english-2) | 区間を繰り返したり低速で聞いたりし、発話ごとにクイズに取り組む。 | 等速、0.8倍、等速と戻れるようにし、原文と意味を段階的に開く。 |
| [TubeLingo の復習](https://tubelingo.com/features/vocabulary-review) | 元の動画・文・意味を残し、思い出せた程度を次回の復習に反映。 | 採点する対象を「字幕なしで一度で聞けたか」にする。Web と Muse から同じ回答を入れても1回。 |
| [LingQ の動画取り込み](https://www.lingq.com/blog/youtube-videos-into-lingq/) | 動画とテキストを取り込み、語を検索・保存して再利用する。 | 拡張機能の視聴と以前の再生履歴を一つに集め、字幕単位の全文検索を行う。 |
| [Lingopie の動画カード](https://lingopie.com/blog/lingopie-how-to-get-started-as-a-beginner/) | 動画で選んだ語を、その場面と一緒に復習できる。 | 最初は元の場面、慣れたら同じ表現の別の発話へ。字幕時刻を覚えただけかを問い直す。 |
| [YouGlish](https://youglish.com/?lang=en) | 語句を含む実際の発話を動画で聞き比べられる。 | 自分のライブラリ内で `kind of` と `kinda` をまとめて探す。動画を交互に並べ、長い1本で結果が埋まるのを防ぐ。 |
| [Yabla Scribe](https://www.yabla.com/yabla-blog/the-language-learning-game-for-dictation-introducing-scribe/) | 音声を聞いて書き取る形式の練習。 | 全文の正答を必須にせず、ひと言の任意メモと原文を比較。メモは画面上だけで保持。 |
| [RedKiwi の配布元説明](https://apps.apple.com/us/app/english-listening-with-redkiwi/id1227219560) | 聞き直して語を選び発話を再構成する。 | 原音を聞く前の選択肢で答えを示さず、聞き直しを自由にする。 |
| [Cake](https://cake.day/) | 短いクイズで聞き取りや会話を練習できる。 | 3時間の視聴でも練習は短く区切る。1日分が終わっても個別動画の練習は続けられる。 |
| [Anki のデッキ設定](https://docs.ankiweb.net/manual/deck-options) | 新規・復習の1日上限と、学習の負担を調整できる。 | 既定は新規と復習を**合わせて3問**。1～10問で調整し、続きは翌日へ。学習中の表現は TSV にも残す。 |

ユーザーが検索した名前に近い [TubeLingo.net の入門ページ](https://www.tubelingo.net/getting-started) では、字幕の翻訳・取得や長い動画の要約も案内している。比較表の `tubelingo.com` との運営上の同一性は確認していない。要約の優先度は下げた。話題を把握できても、弱く発音された表現を聞き取れたかはそれだけでは測れないため。

## どの操作を成功とみなすか

1. **視聴中**　聞き逃した時点でキーを1回押す。字幕が未着でも印が付き、動画が進み続ける。ブラウザだけを先に起動した場合はローカルサーバー復帰後の同期を確かめる。
2. **当日の復習**　話者の声を先に聞く。自力で聞こえた部分を任意で書き、原文、文脈上の意味、聞き方を順番に開く。自動字幕が間違っていることもあるため機械的な不正解を付けない。
3. **後日の復習**　同じ表現を別の区間で聞き、等速で一度で分かった割合を見る。7日間の分子と分母を表示する。本人の自己評価なので、語学試験の点数や向上の保証として扱わない。
4. **量の管理**　視聴履歴と取得できた字幕は期限で消さない。今日の問題に入らなかった場面へは履歴から戻れる。保存済み映像に依存するオフライン再生と、時刻リンクでの再生を区別する。

## 判断の根拠と未検証の仮説

[18研究を集めた字幕付き動画のメタ分析](https://lirias.kuleuven.be/108776) は、学習言語と同じ言語の字幕が聞き取り・語彙に役立つという結果を報告している。テスト形式による違いもある。二言語字幕を常時出す方法、毎日3問、0.8倍のいずれも、この研究が最適と示した値ではない。量を覚えにくいという相談に合わせ、変更できる初期値を置いた。

[British Council のつながった発話の解説](https://www.teachingenglish.org.uk/professional-development/teachers/knowing-subject/connected-speech-part-1?page=1) は、強い語だけを追うと聞き落としやすい弱形の練習を紹介している。たとえば `kind of` なら、`of` がどのくらい残って聞こえるかを原音で確かめる。字幕だけから当人の発音や感情を断定しない。

有料機能を含む競合比較の次の段階は、同じ公開動画、同じ端末、同じ回線で、①字幕の初回表示までの秒数、②一言を復習用に残す操作数、③字幕なし配信での取りこぼし、④削除・取り込み後の重複を測ること。今回の自作版の測定範囲は [動作確認](validation.md) にまとめた。
