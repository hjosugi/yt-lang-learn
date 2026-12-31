"use strict"
const $ = (id) => document.getElementById(id)
const PAGE = "http://127.0.0.1:4820/#"
const form = $("form")
const UNITS = { linger: "秒", captionWidth: "%", listWidth: "px", bottom: "%", x: "%", boxOpacity: "%" }
const LOOK = [
  ...["font", "weight", "size", "fontSize", "placement", "captionWidth", "sourceColor", "targetColor", "boxColor", "boxOpacity"],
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
let sample = []
let sampleId = null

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
  const names = { 1: "話者 1", ...state?.status?.speakers }
  YtllCaption.dress(captions, settings)
  const px = ytllFontSize(settings, state?.playerHeight)
  captions.style.fontSize = px + "px"
  const fixed = settings.placement === "below"
  $("preview").style.backgroundColor = fixed ? settings.boxColor : ""
  $("preview").style.backgroundImage = !fixed && state?.videoId
    ? `url("https://i.ytimg.com/vi/${state.videoId}/mqdefault.jpg")` : ""
  const examples = sample.length ? sample : [
    SAMPLE, { text: "Wait, what happened?", tr: "待って、どうしたの？" },
    { text: "My screen froze.", tr: "画面が固まった。", turn: true, speaker: 1 },
  ]
  const items = examples.slice(0, settings.count)
  const current = settings.advance === "line" ? items.length - 1 : 0
  captions.replaceChildren(...items.map((cue, i) => {
    const { node, clock } = YtllCaption.build(cue, settings, { names, past: i < current })
    if (i === current) {
      clock?.(cue.words[Math.floor(cue.words.length / 2)][0])
      if (settings.count > 1 && settings.advance === "page") node.setAttribute("aria-current", "true")
    }
    return node
  }))
  $("preview-note").textContent = `${sample.length ? "動画の字幕" : "見本"}　${px}px　${fixed ? "動画の下に固定" : "動画に重ねる"}`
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
  form.elements.on.checked = settings.on && !settings.folded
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
  $("offset").hidden = settings.placement === "below"
  form.elements.boxOpacity.closest("label").hidden = settings.placement === "below"
  $("auto-size").checked = !settings.fontSize
  $("pixels").value = ytllFontSize(settings, state?.playerHeight)
  form.elements.hideTarget.closest("label").hidden = !(settings.source && settings.target)
  form.elements.order[0].closest("fieldset").hidden = !(settings.source && settings.target)
  form.elements.highlightColor.closest(".colors").hidden = settings.highlight === "none"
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
$("pixels").onchange = () => {
  if ($("pixels").reportValidity()) change({ fontSize: $("pixels").valueAsNumber })
  else show()
}
$("auto-size").onchange = () => change({ fontSize: $("auto-size").checked ? 0 : $("pixels").valueAsNumber, size: 100 })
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
  return ["", ""]
}

function showServer() {
  for (const field of form.querySelectorAll("[data-server]")) field.disabled = !server
  if (!server) return
  YtllTheme.set(server.theme)
  if (settings.theme !== server.theme) change({ theme: server.theme })
  form.elements.theme.value = server.theme
  form.elements.speakers.checked = server.speakers === "on"
  const model = server[server.ai + "_model"]
  $("translator-note").textContent = {
    local: state?.status?.lang && (language()[0] !== "en" || state.status.target !== "ja")
      ? "この動画では端末内翻訳が使えません。" : "端末内翻訳（英語から日本語）",
    off: "訳さない", auto: "自動切り替え（Claude Code が使えない場合に Codex）",
  }[server.ai] ?? [PROVIDERS[server.ai], model].filter(Boolean).join("　")
  const [code, name] = language()
  $("keep-history").hidden = !state?.videoId || !code || code === "und"
  $("keep-history").querySelector("span").textContent = name + "を視聴履歴に残す"
  const rules = server.history_skip.split(",")
  form.elements.keep.checked = rules.includes("*") === rules.includes(code)
}

form.addEventListener("change", async (event) => {
  const { name, value, checked, dataset } = event.target
  if (!("server" in dataset)) return
  const skipped = new Set(server.history_skip.split(",").filter(Boolean))
  if (name === "keep") skipped[checked === skipped.has("*") ? "add" : "delete"](language()[0])
  const values = {
    theme: () => ({ theme: value }),
    speakers: () => ({ speakers: checked ? "on" : "off" }),
    keep: () => ({ history_skip: [...skipped].join(",") }),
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
        .sendMessage(tab.id, { to: "content", type: "state", panel: !sample.length })
        .catch(() => null)
    : null
  $("controls").hidden = !state?.videoId
  $("audio-hint").hidden = !ytllNeedsAudio(state)
  $("return").hidden = !state?.hasVideo
  if (sampleId !== state?.videoId) {
    sampleId = state?.videoId
    if (sampleId) YtllRecognition.edit($("recognition-edit"), sampleId, ytllApi, () => { sample = [] })
    else $("recognition-edit").replaceChildren()
    sample = []
    show()
    showServer()
  }
  if (!state?.videoId) {
    $("title").textContent = "YouTube の動画を開いてください"
    if (state === null && tab?.url?.startsWith("https://www.youtube.com/")) {
      say("ページを再読み込みすると使えます。")
    }
    return
  }
  $("title").textContent = state.title
  if (state.cues?.length) {
    const groups = ytllGroup(state.cues, settings.length)
    const now = Math.max(0, ytllIndexAt(groups, state.ms))
    sample = groups.slice(Math.min(now, Math.max(0, groups.length - 3)), now + 3)
    show()
    showServer()
  }
  $("complete").disabled = state.live || state.offline
}

$("return").onclick = async (event) => {
  event.preventDefault()
  await chrome.tabs.update(tab.id, { active: true })
}

$("complete").addEventListener("click", async () => {
  try {
    await ytllApi(`/api/videos/${state.videoId}/complete`, {})
    say("最後まで作ります。動画を閉じても続きます。")
  } catch (error) {
    say(error.message, true)
  }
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

function reloadRecognition() {
  const box = $("recognition-edit")
  if (sampleId && box.dataset.dirty !== "true")
    YtllRecognition.edit(box, sampleId, ytllApi, () => { sample = [] })
}

function openTab(chosen) {
  if (chosen.id === "tab-video" && $("video").hidden) reloadRecognition()
  for (const each of tabs) {
    const on = each === chosen
    each.setAttribute("aria-selected", String(on))
    each.tabIndex = on ? 0 : -1
    $(each.getAttribute("aria-controls")).hidden = !on
  }
  $("example").hidden = !["tab-lines", "tab-look"].includes(chosen.id)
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

async function showShortcuts() {
  const commands = await chrome.commands.getAll().catch(() => null)
  let missing = false
  for (const key of document.querySelectorAll("[data-command]")) {
    const command = commands?.find((item) => item.name === key.dataset.command)
    key.textContent = command ? command.shortcut || "未設定" : "確認できません"
    if (command && !command.shortcut) missing = true
  }
  $("shortcut-help").hidden = !missing
}

;(async () => {
  showShortcuts()
  const preferred = $("tab-" + location.hash.slice(1)) ?? $(localStorage.getItem("ytll-popup"))
  openTab(tabs.includes(preferred) ? preferred : $("tab-look"))
  chrome.runtime.sendMessage({ to: "worker", type: "sync" }).catch(() => {})
  settings = ytllSettings((await chrome.storage.local.get("settings")).settings)
  show()
  chrome.fontSettings?.getFontList(listFonts)
  const origin = Number(new URLSearchParams(location.search).get("tab"))
  tab = origin ? await chrome.tabs.get(origin).catch(() => null) : (await chrome.tabs.query({ active: true, currentWindow: true }))[0]
  await refresh()
  try {
    server = (await ytllApi("/api/ping")).settings
  } catch (error) {
    say(error.message, true)
  }
  showServer()
  chrome.storage.onChanged.addListener((changes, area) => {
    if (area === "local" && changes.settings) {
      settings = ytllSettings(changes.settings.newValue)
      show()
    }
  })
  window.addEventListener("focus", async () => {
    showShortcuts()
    if (!$("video").hidden) reloadRecognition()
    try {
      server = (await ytllApi("/api/ping")).settings
      showServer()
    } catch (error) {
      say(error.message, true)
    }
  })
  setInterval(refresh, 2000)
})()
