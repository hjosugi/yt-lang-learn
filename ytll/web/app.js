import { practice, showReview, stopSound } from "./listen.js"
import { showHistory } from "./videos.js"
import { showPhrases } from "./phrases.js"
import { clearClips } from "./player.js"
export { action, api, choice, clock, day, el, link, main, modal, say, switcher, watch }
let page = new AbortController()
export const onPage = () => ({ signal: page.signal })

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
  node.append(...children.filter((child) => child !== null && child !== undefined && child !== ""))
  return node
}

async function api(path, body) {
  let response
  const signal = page.signal
  try {
    response = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      signal: body === undefined ? signal : undefined,
      headers: { "X-YTLL": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if (signal.aborted) throw error
    throw new Error("サーバーに接続できません。ytll serve を実行してください。")
  }
  const value = await response.json()
  if (!response.ok) throw new Error(value.error)
  return value
}

/** Stays in view wherever the page is scrolled to, and goes inside a dialog so as not to cover its
    buttons. Errors and work in progress wait to be closed. */
let fading
function say(text, failed = false, stay = failed) {
  clearTimeout(fading)
  message.querySelector("p").textContent = failed ? `できませんでした。${text}` : text
  message.hidden = !text
  message.classList.toggle("failed", failed)
  const place = document.querySelector(".modal.show .modal-body") ?? document.body
  if (message.parentNode !== place) place.append(message)
  if (text && place !== document.body) message.scrollIntoView({ block: "nearest" })
  if (text && !stay)
    fading = setTimeout(() => {
      message.hidden = true
    }, 8000)
}
message.querySelector("button").addEventListener("click", () => say(""))

/** Runs a button's work, blocks a second press meanwhile, and shows what went wrong. */
function action(label, work, primary = false, small = false) {
  return el(
    `button.btn.${primary ? "btn-primary" : "btn-outline-secondary"}${small ? ".btn-sm" : ""}`,
    {
      type: "button",
      onclick: async (event) => {
        const button = event.currentTarget
        button.disabled = true
        say("")
        try {
          await work(button)
        } catch (error) {
          say(error.message, true)
        } finally {
          button.disabled = button.getAttribute("aria-disabled") === "true"
        }
      },
    },
    label,
  )
}

/** Shows one part at a time: filters and the parts of a page. */
function switcher(label, options, current, pick) {
  const box = el("div.switch", { role: "group", "aria-label": label })
  for (const [key, text] of options) {
    box.append(
      el(
        "button",
        {
          type: "button",
          "aria-pressed": String(key === current),
          onclick: async (event) => {
            for (const button of box.children)
              button.setAttribute("aria-pressed", String(button === event.currentTarget))
            try {
              await pick(key)
            } catch (error) {
              say(error.message, true)
            }
          },
        },
        text,
      ),
    )
  }
  return box
}

let choices = 0
/** Radio buttons with a line that says what each one means. `.value()` is the one chosen. */
function choice(title, name, options, current, changed) {
  const box = el("fieldset.choice", {}, el("legend", {}, title))
  for (const [value, label, note] of options) {
    const id = `choice-${++choices}`
    box.append(
      el(
        "div.form-check",
        {},
        el("input.form-check-input", {
          type: "radio",
          name,
          id,
          value,
          checked: value === current,
          onchange: () => changed?.(value),
        }),
        el("label.form-check-label", { htmlFor: id }, label, note ? el("span.note", {}, note) : null),
      ),
    )
  }
  box.value = () => box.querySelector("input[type=radio]:checked").value
  return box
}

/** Opens a dialog and returns the function that closes it. */
function modal(title, body, button) {
  const box = el(
    "div.modal",
    { tabIndex: -1, "aria-labelledby": "modal-title" },
    el(
      "div.modal-dialog.modal-dialog-scrollable",
      {},
      el(
        "div.modal-content",
        {},
        el(
          "div.modal-header",
          {},
          el("h2.modal-title", { id: "modal-title" }, title),
          el("button.btn-close", { type: "button", "aria-label": "閉じる", "data-bs-dismiss": "modal" }),
        ),
        el("div.modal-body", {}, ...body),
        button
          ? el(
              "div.modal-footer",
              {},
              el(
                "button.btn.btn-outline-secondary",
                { type: "button", "data-bs-dismiss": "modal" },
                "やめる",
              ),
              button,
            )
          : null,
      ),
    ),
  )
  document.body.append(box)
  box.addEventListener("hidden.bs.modal", () => {
    if (box.contains(message)) {
      message.hidden = true
      document.body.append(message)
    }
    window.bootstrap.Modal.getInstance(box)?.dispose()
    box.remove()
  })
  const shown = new window.bootstrap.Modal(box)
  shown.show()
  return () => shown.hide()
}

const clock = (ms) => {
  const s = Math.floor(ms / 1000)
  const pad = (n) => String(n).padStart(2, "0")
  return s >= 3600
    ? `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`
    : `${Math.floor(s / 60)}:${pad(s % 60)}`
}
const day = (seconds) =>
  new Date(seconds * 1000).toLocaleString("ja-JP", { dateStyle: "medium", timeStyle: "short" })
const watch = (id, ms = 0) =>
  `https://www.youtube.com/watch?v=${id}` + (ms >= 1000 ? `&t=${Math.floor(ms / 1000)}s` : "")
const link = (href, text) => el("a", { href, target: "_blank", rel: "noreferrer" }, text)

// ---- exports ------------------------------------------------------------------------------------

const STATES = { paused: "一時停止中", waiting: "待機中", running: "作成中", done: "完了", failed: "失敗" }

async function showExports() {
  const jobs = await api("/api/exports")
  const takeout = jobs.find((job) => job.mode === "takeout")
  const paused = takeout?.state === "paused"
  main.replaceChildren(
    el(
      "div.bar.apart",
      {},
      el("h1", {}, "作成状況"),
      takeout
        ? action(paused ? "履歴の字幕取得を再開" : "履歴の字幕取得を一時停止", async () => {
            await api("/api/settings", { takeout: paused ? "on" : "off" })
            await showExports()
          })
        : null,
    ),
    jobs.length
      ? el(
          "ul.jobs",
          {},
          ...jobs.map((job) =>
            el(
              "li",
              {},
              el(job.state === "failed" ? "span.failed" : "span", {}, STATES[job.state]),
              el(
                "div",
                {},
                el("h2", {}, job.title || job.video_id),
                el("p.note", {}, job.path || job.message),
              ),
              job.mode && job.state === "failed"
                ? action(
                    "もう一度試す",
                    async () => {
                      await api(`/api/videos/${job.video_id}/retry`, {})
                      await showExports()
                    },
                    false,
                    true,
                  )
                : null,
            ),
          ),
        )
      : el(
          "p",
          {},
          "動いている作業はありません。「視聴履歴」で「保存・管理」から「字幕付きの動画を作る」を選ぶと、進み具合がここに出ます。",
        ),
  )
  if (jobs.some((job) => job.state === "waiting" || job.state === "running")) {
    setTimeout(() => location.hash === "#exports" && !document.querySelector(".modal") && open(), 1500)
  }
}

// ---- settings -----------------------------------------------------------------------------------

const LANGUAGES = {
  ja: "日本語",
  en: "英語",
  ko: "韓国語",
  "zh-Hans": "中国語 (簡体)",
  "zh-Hant": "中国語 (繁体)",
  es: "スペイン語",
  fr: "フランス語",
  de: "ドイツ語",
  it: "イタリア語",
  pt: "ポルトガル語",
  ru: "ロシア語",
  id: "インドネシア語",
  th: "タイ語",
  vi: "ベトナム語",
  ar: "アラビア語",
  hi: "ヒンディー語",
}

/** What the repository holds now, and a way to record at once. */
function gitStatus(git) {
  if (git.error) return `前回の記録に失敗しました。${git.error}`
  if (!git.ready) return "フォルダーを指定して「今すぐ記録」を押すと、git のリポジトリを作ります。"
  const last = git.commit ? `最後の記録は ${day(git.at)} (${git.commit})。` : "まだ記録はありません。"
  return last + (git.remote ? "リモートにも送ります。" : "リモートがないため、このPCだけに残ります。")
}

async function showSettings() {
  const [{ settings }, { git, hermes }] = await Promise.all([api("/api/ping"), api("/api/connections")])
  const gitNote = el("span", { role: "status" }, gitStatus(git))
  const translationNote = el("span", { role: "status" })
  const describeTranslator = ({ ai, native, learning }) => {
    const quality = document.getElementById("set-ai_quality")
    if (quality) quality.disabled = ai === "off" || ai === "local"
    if (ai === "off") translationNote.textContent = "新しい訳を作りません。保存済みの訳は残ります。"
    else if (ai === "local") {
      const englishJapanese = (native === "ja" && learning === "en") || (native === "en" && learning === "ja")
      translationNote.textContent = englishJapanese
        ? "初回に約125 MBの英日翻訳モデルを取得します。"
        : "端末内で訳せるのは英語から日本語だけです。ほかの言語には外部の翻訳方法を選んでください。"
    } else {
      translationNote.textContent = "字幕を外部に送り、選んだサービスの利用枠を使います。"
      if (ai === "hermes") translationNote.textContent += "Hermes の接続先によっては従量料金がかかります。"
    }
  }
  const field = (name, label, control, note) => {
    control.id = `set-${name}`
    control.name = name
    return el(
      "div.field",
      {},
      el("label", { htmlFor: control.id }, label),
      el("div", {}, control, note ? el("p.note", {}, note) : null),
    )
  }
  const pick = (name, label, options, note) =>
    field(
      name,
      label,
      el(
        "select.form-select",
        {},
        ...Object.entries(options).map(([value, text]) =>
          el("option", { value, selected: value === String(settings[name]) }, text),
        ),
      ),
      note,
    )
  const number = (name, label, max, note) =>
    field(name, label, el("input.form-control", { type: "number", min: 1, max, value: settings[name] }), note)
  const group = (title, ...fields) => el("fieldset", {}, el("legend", {}, title), ...fields)
  const text = (name, label, placeholder, note) =>
    field(name, label, el("input.form-control", { value: settings[name], maxLength: 400, placeholder }), note)
  const flag = (name, label, note, on = settings[name] === "on") => {
    const id = `set-${name}`
    return el(
      "div.form-check",
      {},
      el("input.form-check-input", { type: "checkbox", id, name, checked: on }),
      el("label.form-check-label", { htmlFor: id }, label, note ? el("span.note", {}, note) : null),
    )
  }
  const skipped = settings.history_skip.split(",")
  const languages = [
    ...new Set([...Object.keys(LANGUAGES).map((code) => code.split("-")[0]), ...skipped, "und"]),
  ].filter(Boolean)
  const languageName = (code) =>
    code === "und"
      ? "分からない"
      : code === "zh"
        ? "中国語"
        : (LANGUAGES[code] ?? new Intl.DisplayNames("ja", { type: "language" }).of(code))
  const history = el(
    "div.languages",
    {},
    ...languages.map((code) => {
      const box = flag(`history-${code}`, languageName(code), "", !skipped.includes(code))
      box.firstChild.dataset.language = code
      return box
    }),
  )
  const record = action("今すぐ記録", async () => {
    const done = await api("/api/git/sync", {})
    gitNote.textContent = gitStatus(done)
    const { added, changed, removed } = done.taken
    const taken = added + changed + removed ? `ほかのPCの変更を ${added + changed + removed}件取り込みました。` : ""
    say((done.committed ? "記録しました。" : "新しい記録はありません。") + taken)
  })
  const form = el(
    "form.settings",
    {},
    group(
      "学習",
      pick("native", "自分の言語", LANGUAGES, "外国語の動画に、この言語の訳が付きます。"),
      pick("learning", "学ぶ言語", LANGUAGES, "自分の言語の動画には、この言語の訳が付きます。"),
      field(
        "level",
        "学ぶ言語のレベル",
        el("input.form-control", { value: settings.level, maxLength: 40 }),
        "フレーズを選ぶ目安です。例: 中級、TOEIC 700、B1",
      ),
      number("daily", "1日の聞き取り問題数", 10, "1〜10問。"),
    ),
    group(
      "訳",
      pick(
        "ai",
        "訳す方法",
        {
          local: "この PC の中で訳す (英語 → 日本語)",
          muse: "Muse Code",
          auto: "Claude Code → Codex",
          claude: "Claude Code",
          codex: "Codex",
          hermes: "Hermes Agent",
          off: "訳さない",
        },
        translationNote,
      ),
      pick(
        "ai_quality",
        "AI の訳の質",
        { fast: "軽い", high: "高い", best: "最高" },
        "Claude Code では Haiku、Sonnet、Opus、Codex と Muse Code では考える深さが変わります。質を上げると、見ている場面の先から訳し直します。",
      ),
      number("ai_ahead_min", "何分先まで訳すか", 60),
    ),
    group(
      "話者",
      flag(
        "speakers",
        "声で話者を聞き分ける",
        "動画の音声を一時的に取得し、このPCの中で判定します。初回に約32 MBのモデルを取得します。",
      ),
    ),
    group(
      "表示",
      pick("theme", "明るさ", { auto: "自動 (PC と YouTube に合わせる)", light: "ライト", dark: "ダーク" }),
    ),
    group(
      "視聴履歴に残す動画の言語",
      history,
      el("p.note", {}, "外した言語の動画は、これから見ても履歴に残りません。すでにある履歴は消えません。"),
    ),
    group(
      "字幕のない動画",
      pick(
        "asr",
        "音声認識",
        { ahead: "見ている位置から順に、全編の字幕を作る", off: "使わない" },
        "認識に使う音声は、終わると削除します。",
      ),
      pick("asr_model", "精度と速さ", {
        auto: "自動 (急ぐときは速さ、余裕があれば精度)",
        small: "精度を優先 (small)",
        base: "速さを優先 (base)",
        tiny: "最も軽い (tiny)",
      }),
      number("asr_ahead_min", "何分先まで認識するか", 60),
    ),
    group(
      "Git",
      text("git_dir", "記録先のフォルダー", "~/yt-notes", gitNote),
      flag("git_auto", "10分ごとに自動で記録する", "変わったときだけコミットします。"),
      flag(
        "git_history",
        "視聴履歴も記録する",
        "フレーズ、復習の記録、直した訳はいつも含みます。公開リポジトリでは、記録した内容もすべて公開されます。",
      ),
      el("div.bar", {}, record),
    ),
    group(
      "Hermes",
      text(
        "hermes_host",
        "送信に使う PC",
        "このPC",
        "別の PC の Hermes から送るときは、SSH の接続先を入れます。例: nixos。空なら、このPCの Hermes を使います。",
      ),
      text(
        "hermes_to",
        "フレーズの送り先",
        "telegram",
        "hermes send の宛先です。例: telegram、discord:チャンネルID。フレーズのページから送れます。",
      ),
      hermes ? null : el("p.note", {}, "このPCに Hermes Agent が見つかりません。"),
      el("p.note", {}, "端末で ytll hermes を実行すると、Hermes との会話からフレーズ集と聞き取りを使えます。"),
    ),
  )
  form.addEventListener("change", async (event) => {
    try {
      const field = event.target
      if (!field.reportValidity()) return
      if (field.dataset.language) {
        const off = [...history.querySelectorAll("input:not(:checked)")].map((box) => box.dataset.language)
        await api("/api/settings", { history_skip: off.join(",") })
      } else {
        const value = field.type === "checkbox" ? (field.checked ? "on" : "off") : field.value
        const saved = await api("/api/settings", { [field.name]: value })
        if (field.type !== "checkbox") field.value = saved[field.name]
        if (field.name === "theme") YtllTheme.set(saved.theme)
        if (field.name === "git_dir") gitNote.textContent = gitStatus((await api("/api/connections")).git)
        describeTranslator(saved)
      }
      say("設定を保存しました。")
    } catch (error) {
      say(error.message, true)
    }
  })
  form.addEventListener("submit", (event) => event.preventDefault())
  main.replaceChildren(el("h1", {}, "設定"), el("p.note", {}, "変更はすぐに保存されます。"), form)
  describeTranslator(settings)
}

// ---- pages --------------------------------------------------------------------------------------

const PAGES = {
  history: showHistory,
  review: showReview,
  phrases: showPhrases,
  exports: showExports,
  settings: showSettings,
}

async function open() {
  clearClips()
  page.abort()
  page = new AbortController()
  const active = page
  stopSound()
  const route = location.hash.match(/^#(practice|read|visits)\/([\w-]{11})(?:\/(\d{1,12}))?$/)
  const video = route?.[2]
  main.querySelectorAll(".transport").forEach((node) => node.controller.dispose())
  const name = video
    ? "history"
    : Object.hasOwn(PAGES, location.hash.slice(1))
      ? location.hash.slice(1)
      : "review"
  for (const a of document.querySelectorAll(".top nav a")) {
    if (a.hash === `#${name}`) a.setAttribute("aria-current", "page")
    else a.removeAttribute("aria-current")
  }
  main.setAttribute("aria-busy", "true")
  try {
    if (video) await practice(video, route[1], route[3] == null ? null : Number(route[3]))
    else await PAGES[name]()
  } catch (error) {
    if (active.signal.aborted) return
    main.replaceChildren()
    say(error.message, true)
  } finally {
    if (!active.signal.aborted) main.removeAttribute("aria-busy")
  }
}

const menu = document.querySelector(".menu-toggle")
const nav = document.getElementById("site-links")
function toggleMenu(open) {
  menu.setAttribute("aria-expanded", String(open))
  nav.classList.toggle("shown", open)
}
menu.onclick = () => toggleMenu(menu.getAttribute("aria-expanded") !== "true")
nav.addEventListener("click", () => toggleMenu(false))

const help = document.querySelector(".key-help")
help.onclick = () => {
  const keys = [
    ["Space / K", "再生・一時停止"],
    ["R", "区間の最初から再生"],
    ["L", "リピートの切り替え"],
    ["S", "0.8× と 1× を切り替え"],
    ["←  →", "前後の区間を再生"],
    ["↑  ↓", "前後の単語から再生"],
    ["/", "動画・字幕を検索"],
    ["?", "キーボード操作"],
  ]
  modal("キーボード操作", [
    el("dl.shortcut-list", {}, ...keys.flatMap(([key, value]) => [el("dt", {}, key), el("dd", {}, value)])),
    el("p.note", {}, "単語をクリックすると、その少し手前から再生します。"),
  ])
}

window.addEventListener("keydown", (event) => {
  if (
    event.defaultPrevented ||
    event.isComposing ||
    event.metaKey ||
    event.altKey ||
    event.ctrlKey ||
    document.querySelector(".dropdown-menu.show") ||
    event.target.isContentEditable ||
    event.target.closest("input,textarea,select,iframe,[role=textbox]")
  )
    return
  const dialog = document.querySelector(".modal.show")
  const comparison = (dialog ?? main).querySelector(".comparison:not([hidden])")
  // Disabling a navigation button can briefly move focus to the body.
  // Bootstrap only hears Escape if the event bubbles through the dialog.
  if (dialog && event.key === "Escape" && !dialog.contains(event.target))
    window.bootstrap.Modal.getInstance(dialog)?.hide()
  if (dialog && (!comparison || event.key === "Escape" || event.key === "?")) return
  if (event.key === "Escape") return toggleMenu(false)
  if (event.key === "?" && !event.repeat) {
    event.preventDefault()
    help.click()
    return
  }
  if (event.shiftKey) return
  const region = comparison ?? main
  const player =
    comparison?.querySelector(".transport") ??
    (!dialog && main.querySelector(".lesson .transport,.reader-player .transport,.phrase-preview .transport"))
  const key = event.key.toLowerCase()
  let target
  if (key === "/") {
    target = (dialog ?? main).querySelector("input[type=search]")
    if (target) {
      event.preventDefault()
      target.focus()
    }
    return
  }
  if (!player) return
  if (key === " " && event.target.closest("button,a,summary")) return
  if (key === " " || key === "k") target = player.querySelector(".play")
  if (key === "r") target = player.querySelector(".tool")
  if (key === "l") target = player.querySelector(".loop")
  if (key === "s") {
    const speed = player.querySelector(".speed")
    if (!speed || event.repeat) return
    event.preventDefault()
    speed.value = speed.value === "0.8" ? "1" : "0.8"
    speed.dispatchEvent(new Event("change"))
    return
  }
  if (key === "arrowleft" || key === "arrowright") {
    const back = key === "arrowleft"
    target =
      region.querySelector(back ? ".prev-line" : ".next-line") ??
      region.querySelector(back ? ".scene-nav button:first-child" : ".scene-nav button:last-child")
  }
  if (key === "arrowup" || key === "arrowdown") {
    if (player.controller.word(key === "arrowup" ? -1 : 1)) event.preventDefault()
    return
  }
  if (target) {
    event.preventDefault()
    if (!event.repeat && !target.disabled) target.click()
  }
})

window.addEventListener("hashchange", () => {
  say("")
  for (const box of document.querySelectorAll(".modal")) window.bootstrap.Modal.getInstance(box)?.hide()
  scrollTo(0, 0)
  open()
})
open()
