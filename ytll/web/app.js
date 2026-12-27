const main = document.getElementById("main")
const message = document.getElementById("message")

/** el("p.note", {title: "…"}, "text", child) — text is always text, never HTML. */
function el(tag, props = {}, ...children) {
  const [name, ...classes] = tag.split(".")
  const node = document.createElement(name)
  if (classes.length) node.className = classes.join(" ")
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value)
    else if (key in node) node[key] = value
    else node.setAttribute(key, value)
  }
  node.append(...children.filter(child => child !== null && child !== undefined && child !== ""))
  return node
}

async function api(path, body) {
  let response
  try {
    response = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "X-YTLL": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    throw new Error("サーバーに接続できません。ytll serve を実行してください")
  }
  const value = await response.json()
  if (!response.ok) throw new Error(value.error)
  return value
}

function say(text, alert = false) {
  message.textContent = text
  message.hidden = !text
  message.classList.toggle("alert", alert)
}

/** Runs a button's work, blocks a second press meanwhile, and shows what went wrong. */
function action(label, work, main = false) {
  return el(main ? "button.main" : "button", {
    type: "button",
    onclick: async event => {
      const button = event.currentTarget
      button.disabled = true
      say("")
      try {
        await work(button)
      } catch (error) {
        say(error.message, true)
      } finally {
        button.disabled = false
      }
    },
  }, label)
}

const clock = ms => {
  const s = Math.floor(ms / 1000)
  const pad = n => String(n).padStart(2, "0")
  return s >= 3600 ? `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}` : `${Math.floor(s / 60)}:${pad(s % 60)}`
}
const minutes = ms => (ms < 60000 ? "1分未満" : `${Math.round(ms / 60000)}分`)
const day = seconds => new Date(seconds * 1000).toLocaleString("ja-JP", { dateStyle: "medium", timeStyle: "short" })
const watch = (id, ms = 0) => `https://www.youtube.com/watch?v=${id}&t=${Math.floor(ms / 1000)}s`
const link = (href, text) => el("a", { href, target: "_blank", rel: "noreferrer" }, text)

const SOURCES = { manual: "投稿者の字幕", auto: "YouTube の自動字幕", asr: "音声認識で作成", live: "再生中の音声から作成" }
const sourceName = source => SOURCES[source.split(":")[0]] ?? "字幕なし"

// ---- history ------------------------------------------------------------------------------------

async function showHistory() {
  const list = el("ul.list")
  const more = action("さらに表示", () => load(false))
  const query = el("input", { type: "search", placeholder: "題名、チャンネル、字幕の言葉で探す", "aria-label": "履歴を検索" })
  let count = 0
  async function load(fresh) {
    if (fresh) count = 0
    const videos = await api(`/api/history?offset=${count}&q=${encodeURIComponent(query.value.trim())}`)
    if (fresh) list.replaceChildren()
    count += videos.length
    list.append(...videos.map(videoRow))
    more.hidden = videos.length < 200
    if (!count) {
      list.append(el("li", {}, query.value ? "見つかりませんでした。" : "まだ履歴がありません。拡張機能を入れたブラウザで YouTube の動画を再生すると、ここに残ります。"))
    }
  }
  let timer
  query.addEventListener("input", () => {
    clearTimeout(timer)
    timer = setTimeout(() => load(true).catch(error => say(error.message, true)), 250)
  })
  main.replaceChildren(el("h2", {}, "見た動画"), el("div.row", {}, query), list, more)
  await load(true)
}

function videoRow(video) {
  const place = video.duration ? `${clock(video.last_pos)} / ${clock(video.duration * 1000)} まで再生` : `${clock(video.last_pos)} まで再生`
  const row = el("li", {},
    el("div.video", {},
      el("img", { src: `https://i.ytimg.com/vi/${video.id}/mqdefault.jpg`, alt: "", loading: "lazy" }),
      el("div", {},
        el("h3", {}, link(watch(video.id, video.last_pos), video.title || video.id)),
        el("p.note", {}, [video.channel, day(video.last_at), `${video.times}回、合計${minutes(video.watched_ms)}`, place].filter(Boolean).join("　")),
        el("p.note", {}, [video.units ? sourceName(video.source) : "字幕なし", video.phrases ? `学習中のフレーズ ${video.phrases}件` : ""].filter(Boolean).join("　")),
        el("details", {}, el("summary", {}, "字幕、フレーズ、動画の保存"), videoPanel(video, () => row.remove())),
      ),
    ),
  )
  return row
}

function videoPanel(video, removed) {
  const lines = el("select", { "aria-label": "書き出す言語" },
    el("option", { value: "both" }, "原文と訳"), el("option", { value: "source" }, "原文だけ"), el("option", { value: "target" }, "訳だけ"))
  const save = format => action(format.toUpperCase(), async () => {
    const file = await api(`/api/videos/${video.id}/text?format=${format}&lines=${lines.value}`)
    if (!file.text) throw new Error("書き出せる字幕がまだありません")
    const url = URL.createObjectURL(new Blob([file.text], { type: "text/plain" }))
    el("a", { href: url, download: file.name }).click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  })
  const comments = el("input", { type: "checkbox", checked: true })
  const burn = el("input", { type: "checkbox" })
  const quality = el("select", { "aria-label": "画質" }, ...["480", "720", "1080"].map(q => el("option", { value: q, selected: q === "720" }, `${q}p`)))
  const from = el("input", { size: 8, placeholder: "0:00", "aria-label": "始まりの時刻" })
  const to = el("input", { size: 8, placeholder: "最後まで", "aria-label": "終わりの時刻" })
  return el("div.panel", {},
    el("div.row", {}, "字幕を保存", lines, save("srt"), save("vtt"), save("txt")),
    el("div.row", {},
      action("最後まで字幕を作る", async () => {
        await api(`/api/videos/${video.id}/complete`, {})
        say("続きの字幕を作っています。終わるまでサーバーを動かしておいてください。")
      }),
      action("全文からフレーズを選ぶ", async button => {
        button.textContent = "選んでいます"
        try {
          const { added } = await api(`/api/videos/${video.id}/phrases`, {})
          say(`候補を ${added} 件追加しました。「フレーズ」で学習するものを選んでください。`)
        } finally {
          button.textContent = "全文からフレーズを選ぶ"
        }
      }),
    ),
    el("div.row", {}, "動画を保存", quality, "範囲", from, "から", to),
    el("div.row", {},
      el("label.check", {}, comments, "コメントを流す"),
      el("label.check", {}, burn, "映像に書き込む (MP4)"),
      action("動画を作る", async () => {
        const end = to.value.trim() ? parseTime(to.value) : 0
        const start = from.value.trim() ? parseTime(from.value) : 0
        if (start && !end) throw new Error("範囲で保存するときは終わりの時刻も入れてください")
        await api(`/api/videos/${video.id}/export`, { comments: comments.checked, burn: burn.checked, quality: quality.value, start, end })
        location.hash = "exports"
      }, true),
    ),
    el("p.note", {}, "書き込まない場合は MKV になり、字幕とコメントの表示をプレーヤーで切り替えられます。"),
    el("div.row", {},
      action("字幕を作り直す", async () => {
        await api(`/api/videos/${video.id}/refresh`, {})
        say("字幕を消して、YouTube から取り直しています。")
      }),
      action("履歴から消す", async button => {
        if (button.dataset.sure) {
          await api(`/api/videos/${video.id}/remove`, {})
          return removed()
        }
        button.dataset.sure = "1"
        button.textContent = "もう一度押すと、履歴と字幕を消します"
      }),
    ),
  )
}

function parseTime(text) {
  const parts = text.trim().split(":").map(Number)
  if (parts.length > 3 || parts.some(n => !Number.isFinite(n) || n < 0)) throw new Error(`時刻として読めません: ${text}`)
  return parts.reduce((sum, n) => sum * 60 + n, 0) * 1000
}

// ---- review -------------------------------------------------------------------------------------

const later = days => (days < 1 ? "10分後" : days < 30 ? `${Math.round(days)}日後` : `${Math.round(days / 30)}か月後`)

/** The same steps as ytll/review.py, only to label the buttons. */
function nextInterval(card, grade) {
  if (grade === 0) return 0
  if (card.reps === 0) return grade === 2 ? 4 : 1
  if (card.reps === 1) return grade === 2 ? 7 : 3
  const ease = Math.min(3, card.ease + (grade === 2 ? 0.1 : 0))
  return Math.min(365, card.interval_days * ease * (grade === 2 ? 1.3 : 1))
}

async function showReview() {
  const { count, next_at, cards } = await api("/api/review")
  setDue(count)
  if (!cards.length) {
    main.replaceChildren(el("h2", {}, "復習"), el("p", {}, next_at ? `今日の分は終わりました。次は ${day(next_at)} です。` : "学習中のフレーズがありません。動画を見ながら保存するか、「フレーズ」の候補から選んでください。"))
    return
  }
  const card = cards[0]
  const back = el("div.card", { hidden: true })
  const scene = el("div")
  const answer = async grade => {
    await api(`/api/review/${card.id}`, { grade })
    await showReview()
  }
  const grades = [["忘れた", 0], ["思い出せた", 1], ["簡単だった", 2]]
  back.append(
    el("p", {}, card.tr || "訳は保存されていません"),
    ...(card.note ? [el("p", {}, card.note)] : []),
    ...(card.context && card.context !== card.text ? [el("p.note", { lang: card.lang }, `出てきた文　${card.context}`)] : []),
    el("div.row", {}, ...grades.map(([label, grade]) => action(`${label} (${later(nextInterval(card, grade))})`, () => answer(grade)))),
  )
  const show = action("答えを見る", async () => {
    back.hidden = false
    show.hidden = true
    back.querySelector("button").focus()
  }, true)
  main.replaceChildren(
    el("h2", {}, `復習　残り ${count}件`),
    el("div.card", {},
      el("p.phrase", { lang: card.lang }, card.text),
      ...(card.video_id ? [el("div.row", {},
        action("この場面を再生", async () => {
          const start = Math.max(0, Math.floor(card.start / 1000) - 1)
          scene.replaceChildren(el("iframe", {
            src: `https://www.youtube-nocookie.com/embed/${card.video_id}?autoplay=1&start=${start}&end=${Math.ceil(card.end / 1000) + 2}`,
            allow: "autoplay; encrypted-media", title: "フレーズが出てきた場面",
          }))
        }),
        link(watch(card.video_id, card.start), card.title || "YouTube で開く"))] : []),
      scene, show, back),
  )
}

function setDue(count) {
  document.getElementById("due").textContent = count ? `(${count}件)` : ""
}

// ---- phrases ------------------------------------------------------------------------------------

async function showPhrases() {
  const all = await api("/api/phrases")
  const waiting = all.filter(p => !p.learning)
  const learning = all.filter(p => p.learning)
  const section = (title, phrases, empty) => [
    el("h2", {}, `${title} (${phrases.length}件)`),
    phrases.length ? el("ul.list", {}, ...phrases.map(phraseRow)) : el("p", {}, empty),
  ]
  main.replaceChildren(
    ...section("候補", waiting, "候補はありません。履歴の動画を開いて「全文からフレーズを選ぶ」を押すと、ここに並びます。"),
    ...section("学習中", learning, "まだありません。再生中に Alt + Shift + P を押すと、今の字幕を保存できます。"),
  )
}

function phraseRow(phrase) {
  const update = async (body, after) => {
    await api(`/api/phrases/${phrase.id}`, body)
    await after?.()
  }
  return el("li", {},
    el("h3", { lang: phrase.lang }, phrase.text),
    el("p", {}, phrase.tr),
    ...(phrase.note ? [el("p.note", {}, phrase.note)] : []),
    ...(phrase.context && phrase.context !== phrase.text ? [el("p.note", { lang: phrase.lang }, phrase.context)] : []),
    el("div.row", {},
      phrase.learning
        ? action("学習をやめる", () => update({ learning: false }, showPhrases))
        : action("学習する", () => update({ learning: true }, showPhrases), true),
      action("削除", () => update({ delete: true }, showPhrases)),
      phrase.video_id ? link(watch(phrase.video_id, phrase.start), `${phrase.title || "動画"} ${clock(phrase.start)}`) : null,
    ),
  )
}

// ---- exports ------------------------------------------------------------------------------------

const STATES = { waiting: "待機中", running: "作成中", done: "完了", failed: "失敗" }

async function showExports() {
  const jobs = await api("/api/exports")
  main.replaceChildren(
    el("h2", {}, "動画の保存"),
    jobs.length
      ? el("ul.list", {}, ...jobs.map(job => el("li", {},
          el("h3", {}, job.title),
          el(job.state === "failed" ? "p.alert" : "p", {}, `${STATES[job.state]}　${job.path || job.message}`))))
      : el("p", {}, "履歴の動画を開いて「動画を作る」を押すと、進み具合がここに出ます。"),
  )
  if (jobs.some(job => job.state === "waiting" || job.state === "running")) {
    setTimeout(() => location.hash === "#exports" && open(), 1500)
  }
}

// ---- settings -----------------------------------------------------------------------------------

const LANGUAGES = {
  ja: "日本語", en: "英語", ko: "韓国語", "zh-Hans": "中国語 (簡体)", "zh-Hant": "中国語 (繁体)", es: "スペイン語", fr: "フランス語",
  de: "ドイツ語", it: "イタリア語", pt: "ポルトガル語", ru: "ロシア語", id: "インドネシア語", th: "タイ語", vi: "ベトナム語", ar: "アラビア語", hi: "ヒンディー語",
}

async function showSettings() {
  const { settings, ai } = await api("/api/ping")
  const pick = (name, label, options, note) => el("label", {}, label,
    el("select", { name }, ...Object.entries(options).map(([value, text]) => el("option", { value, selected: value === String(settings[name]) }, text))),
    note ? el("span.note", {}, note) : null)
  const number = (name, label) => el("label", {}, label, el("input", { name, type: "number", min: 1, max: 60, value: settings[name] }))
  const form = el("form.settings", {},
    pick("native", "自分の言語", LANGUAGES, "外国語の動画は、この言語の訳が付きます。"),
    pick("learning", "学ぶ言語", LANGUAGES, "自分の言語の動画には、この言語の訳が付きます。"),
    el("label", {}, "学ぶ言語のレベル", el("input", { name: "level", value: settings.level, maxLength: 40 }), el("span.note", {}, "フレーズを選ぶときの目安です。例: 中級、TOEIC 700、B1")),
    pick("ai", "字幕を直して訳す AI", { auto: "自動 (Claude → Codex → Hermes)", claude: "Claude Code", codex: "Codex", hermes: "Hermes Agent", off: "使わない" }, `契約中のサブスクリプションで動きます。今使えるもの: ${ai.join("、") || "なし"}`),
    number("ai_ahead_min", "何分先まで直して訳すか"),
    pick("asr", "字幕のない動画", { ahead: "再生位置の先を音声認識する", off: "何もしない" }),
    pick("asr_model", "音声認識のモデル", { auto: "自動 (急ぐときは base、余裕があれば small)", small: "small (精度を優先)", base: "base (速さを優先)", tiny: "tiny (最も軽い)" }),
    number("asr_ahead_min", "何分先まで音声認識するか"),
  )
  form.addEventListener("change", async event => {
    try {
      await api("/api/settings", { [event.target.name]: event.target.value })
      say("保存しました。")
    } catch (error) {
      say(error.message, true)
    }
  })
  form.addEventListener("submit", event => event.preventDefault())
  main.replaceChildren(el("h2", {}, "設定"), form)
}

// ---- pages --------------------------------------------------------------------------------------

const PAGES = { history: showHistory, review: showReview, phrases: showPhrases, exports: showExports, settings: showSettings }

async function open() {
  const name = location.hash.slice(1) in PAGES ? location.hash.slice(1) : "history"
  for (const a of document.querySelectorAll("nav a")) {
    if (a.hash === `#${name}`) a.setAttribute("aria-current", "page")
    else a.removeAttribute("aria-current")
  }
  try {
    await PAGES[name]()
  } catch (error) {
    main.replaceChildren()
    say(error.message, true)
  }
}

window.addEventListener("hashchange", () => {
  say("")
  open()
})
open()
api("/api/review").then(({ count }) => setDue(count), () => {})
