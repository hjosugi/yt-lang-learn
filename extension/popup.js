"use strict"
const $ = (id) => document.getElementById(id)
const PAGE = "http://127.0.0.1:4820/#"
const form = $("form")
const UNITS = { linger: "秒", size: "%", captionWidth: "%", listWidth: "px", bottom: "%", x: "%", boxOpacity: "%" }
const LOOK = [
  ...["font", "weight", "size", "captionWidth", "sourceColor", "targetColor", "boxColor", "boxOpacity"],
  ...["highlight", "highlightColor", "bottom", "x"],
]
// Shown until the video has subtitles of its own.
const SAMPLE = {
  text: "Did you see that? It lagged.",
  tr: "今の見た？ ラグったよ。",
  words: [
    [0, 1, 0, 3],
    [1, 2, 4, 7],
    [2, 3, 8, 11],
    [3, 4, 12, 17],
  ],
  speaker: 1,
  turn: true,
}
let settings = ytllSettings()
let server = null
let tab = null
let state = null
let sample = null
let capturing = false

function say(text, alert = false) {
  if ($("status").textContent !== text) $("status").textContent = text
  $("status").classList.toggle("alert-text", alert)
}

// ---- the preview ----------------------------------------------------------------------------

const stage = $("preview").attachShadow({ mode: "open" })
const css = document.createElement("style")
css.textContent = YtllCaption.CSS
const frame = document.createElement("div")
frame.style.display = "contents"
const captions = document.createElement("div")
captions.className = "captions paused"
frame.append(captions)
stage.append(css, frame)

function preview() {
  const cue = sample ?? SAMPLE
  const names = { 1: "話者 1", ...state?.status?.speakers }
  YtllCaption.dress(captions, settings)
  captions.style.fontSize = `${settings.size / 100}rem`
  const { node, clock } = YtllCaption.build({ ...cue, turn: true }, settings, { names })
  clock?.(cue.words[Math.floor(cue.words.length / 2)][0])
  captions.replaceChildren(node)
  const pairs = [
    ["原文", settings.source && settings.sourceColor],
    ["訳", settings.target && settings.targetColor],
  ]
  const weak = pairs.filter(([, color]) => color && YtllCaption.contrast(color, settings.boxColor) < 4.5)
  $("contrast").hidden = !weak.length
  $("contrast").textContent = weak.length
    ? `${weak.map(([name]) => name).join("と")}の色が背景に近く、読みにくい組み合わせです。`
    : ""
}

// ---- settings kept by the browser -------------------------------------------------------------

function show() {
  for (const field of form.elements) {
    if (!(field.name in settings) || "server" in field.dataset) continue
    const value = settings[field.name]
    if (field.type === "checkbox") field.checked = value
    else if (field.type === "radio") field.checked = field.value === String(value)
    else field.value = value
  }
  // One of the two lines always stays.
  form.elements.source.disabled = settings.source && !settings.target
  form.elements.target.disabled = settings.target && !settings.source
  $("advance").hidden = settings.count === 1
  $("advance-note").textContent = settings.advance === "page"
    ? `${settings.count}つを同じ位置に表示し、今の字幕を枠で示します。`
    : `今の字幕を下に置き、${settings.count - 1}つ前まで残します。`
  for (const [name, unit] of Object.entries(UNITS)) {
    form.elements[`${name}-value`].value = `${settings[name]}${unit}`
  }
  for (const button of document.querySelectorAll("[data-list]")) {
    button.setAttribute("aria-pressed", String(settings.list === button.dataset.list))
  }
  preview()
}

async function change(values) {
  settings = { ...settings, ...values }
  show()
  await ytllSave(values)
}

form.addEventListener("input", (event) => {
  const field = event.target
  if ("server" in field.dataset || !(field.name in YTLL_DEFAULTS)) return
  let value = field.type === "checkbox" ? field.checked : field.value
  if (typeof YTLL_DEFAULTS[field.name] === "number") value = Number(value)
  change({ [field.name]: value, ...(field.name === "on" ? { folded: false } : {}) })
})
form.addEventListener("submit", (event) => event.preventDefault())
$("reset-look").addEventListener("click", () => {
  change(Object.fromEntries(LOOK.map((name) => [name, YTLL_DEFAULTS[name]])))
})

function listFonts(fonts) {
  const names = fonts.map((font) => font.displayName || font.fontId)
  if (!(settings.font in YtllCaption.FONTS) && !names.includes(settings.font)) names.unshift(settings.font)
  $("fonts").replaceChildren(...[...new Set(names)].map((name) => new Option(name, name)))
  show()
}

// ---- settings kept by the server ----------------------------------------------------------------

const PROVIDERS = { claude: "Claude Code", codex: "Codex", muse: "Muse Code", hermes: "Hermes Agent" }

function language() {
  const code = state?.status?.lang?.split("-")[0]
  if (code) return [code, new Intl.DisplayNames("ja", { type: "language" }).of(code) + "の動画"]
  return ["und", "言語が分からない動画"]
}

function showServer() {
  for (const field of form.querySelectorAll("[data-server]")) field.disabled = !server
  if (!server) return
  YtllTheme.set(server.theme)
  if (settings.theme !== server.theme) change({ theme: server.theme })
  form.elements.theme.value = server.theme
  form.elements.speakers.checked = server.speakers === "on"
  const agent = !["local", "off"].includes(server.ai)
  form.elements.translator.value = agent ? server.ai_quality : server.ai
  const by = agent && server.ai !== "auto" ? PROVIDERS[server.ai] : "Claude Code か Codex"
  $("translator-note").textContent =
    `「高い」と「最高」は、字幕を外部に送り、${by} の利用枠を使います。` +
    (agent && server.ai_quality === "fast" ? "今は設定ページで「軽い」を選んでいます。" : "")
  const [code, name] = language()
  $("keep-history").hidden = !state?.videoId
  $("keep-history").querySelector("span").textContent = name + "を視聴履歴に残す"
  form.elements.keep.checked = !server.history_skip.split(",").includes(code)
}

form.addEventListener("change", async (event) => {
  const { name, value, checked, dataset } = event.target
  if (!("server" in dataset)) return
  const skipped = new Set(server.history_skip.split(",").filter(Boolean))
  if (name === "keep") skipped[checked ? "delete" : "add"](language()[0])
  const values = {
    theme: () => ({ theme: value }),
    speakers: () => ({ speakers: checked ? "on" : "off" }),
    keep: () => ({ history_skip: [...skipped].join(",") }),
    translator: () => {
      if (value === "local" || value === "off") return { ai: value }
      return { ai: ["local", "off"].includes(server.ai) ? "auto" : server.ai, ai_quality: value }
    },
  }[name]()
  try {
    server = await ytllApi("/api/settings", values)
    say("")
  } catch (error) {
    say(error.message, true)
  }
  showServer()
})

// ---- the video that is open ----------------------------------------------------------------------

async function refresh() {
  state = tab
    ? await chrome.tabs
        .sendMessage(tab.id, { to: "content", type: "state", panel: !sample })
        .catch(() => null)
    : null
  $("controls").hidden = !state?.videoId
  $("locations").disabled = !state?.hasVideo
  if (!state?.videoId) {
    $("title").textContent = "YouTube の動画を開いてください"
    if (state === null && tab?.url?.startsWith("https://www.youtube.com/")) {
      say("ページを再読み込みすると使えます。")
    }
    return
  }
  $("title").textContent = state.title
  $("preview").style.backgroundImage = `url("https://i.ytimg.com/vi/${state.videoId}/mqdefault.jpg")`
  if (state.cues) {
    const groups = ytllGroup(state.cues, settings.length)
    const now = groups[Math.max(0, ytllIndexAt(groups, state.ms))]
    if (now?.tr) {
      sample = now
      preview()
    }
  }
  const answer = await chrome.runtime.sendMessage({ to: "worker", type: "capture-state", tabId: tab.id })
  capturing = Boolean(answer?.value)
  $("capture").textContent = capturing ? "音声の取り込みを止める" : "再生中の音声から字幕を作る"
  $("complete").disabled = state.live || state.offline
  $("capture").disabled = state.offline && !capturing
  if (state.offline) {
    return say("サーバーにつながりません。視聴の記録はこのPCに一時保存しています。ytll serve を実行してください。", true)
  }
  const messages = Object.values(state.status.messages ?? {})
  if (capturing && answer?.status) messages.unshift(answer.status)
  say(messages.filter(Boolean).join("　"))
}

$("complete").addEventListener("click", async () => {
  try {
    await ytllApi(`/api/videos/${state.videoId}/complete`, {})
    say("最後まで作ります。動画を閉じても続きます。")
  } catch (error) {
    say(error.message, true)
  }
})

$("capture").addEventListener("click", async () => {
  try {
    let answer
    if (capturing) {
      answer = await chrome.runtime.sendMessage({ to: "worker", type: "capture-stop" })
    } else {
      const streamId = await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id })
      answer = await chrome.runtime.sendMessage({
        to: "worker",
        type: "capture-start",
        streamId,
        tabId: tab.id,
        videoId: state.videoId,
      })
    }
    if (answer?.error) return say(answer.error, true)
    await refresh()
  } catch (error) {
    say(error.message, true)
  }
})

// ---- opening other places --------------------------------------------------------------------------

for (const button of document.querySelectorAll("[data-list]")) {
  button.addEventListener("click", () => {
    const list = settings.list === button.dataset.list ? "none" : button.dataset.list
    if (list !== "none") chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => {})
    change({ list, listFolded: false })
  })
}
// Must be called directly from the click, or the browser refuses to open the panel.
$("open-side").addEventListener("click", () => {
  chrome.sidePanel.open({ tabId: tab.id }).then(
    () => change({ list: "none" }).then(() => window.close()),
    (error) => say(error.message, true),
  )
})
$("open-tab").addEventListener("click", async () => {
  chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => {})
  await change({ list: "none" })
  chrome.tabs.create({ url: `panel.html?tab=${tab.id}` })
})
for (const name of ["history", "review", "phrases", "practice", "read"]) {
  $(name).addEventListener("click", () => {
    const page = {
      read: () => `read/${state.videoId}/${Math.floor(state.ms)}`,
      practice: () => `practice/${state.videoId}`,
    }[name]
    chrome.tabs.create({ url: PAGE + (page ? page() : name) })
  })
}

const tabs = [...document.querySelectorAll("[role=tab]")]

function openTab(chosen) {
  for (const each of tabs) {
    const on = each === chosen
    each.setAttribute("aria-selected", String(on))
    each.tabIndex = on ? 0 : -1
    $(each.getAttribute("aria-controls")).hidden = !on
  }
  $("preview").hidden = !["tab-lines", "tab-look"].includes(chosen.id)
  localStorage.setItem("ytll-popup", chosen.id)
}

for (const [index, each] of tabs.entries()) {
  each.addEventListener("click", () => openTab(each))
  each.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key]
    if (!step) return
    const other = tabs.at((index + step) % tabs.length)
    openTab(other)
    other.focus()
  })
}

;(async () => {
  openTab($(localStorage.getItem("ytll-popup")) ?? tabs[0])
  chrome.runtime.sendMessage({ to: "worker", type: "sync" }).catch(() => {})
  settings = ytllSettings((await chrome.storage.local.get("settings")).settings)
  show()
  chrome.fontSettings?.getFontList(listFonts)
  ;[tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  await refresh()
  try {
    server = (await ytllApi("/api/ping")).settings
  } catch (error) {
    say(error.message, true)
  }
  showServer()
  setInterval(refresh, 2000)
})()
