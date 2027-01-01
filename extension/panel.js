"use strict"
const $ = (id) => document.getElementById(id)
// left and inside are frames on YouTube's page, tab stands alone for the tab given by its number.
const params = new URLSearchParams(location.search)
const place = params.get("place") ?? (params.has("tab") ? "tab" : "side")
document.documentElement.dataset.place = place
let settings = ytllSettings()
let names = {}
let tabId = null
let videoId = null
let captionKey = null
let cues = []
let groups = []
let rows = []
let current = -1
let renderedFrom = 0
let ms = 0
let requestId = 0
let resultPage = null
let marks = new Set()
let marksRequest = 0
let debounce
const DISPLAY = 19
const query = () => $("query").value.trim()

function say(text, alert = false) {
  if ($("status").textContent !== text) $("status").textContent = text
  $("status").classList.toggle("alert-text", alert)
}

function make(tag, name, text = "") {
  const node = document.createElement(tag)
  node.className = name
  node.textContent = text
  if (tag === "button") node.type = "button"
  return node
}

function seek(ms) {
  chrome.tabs
    .sendMessage(tabId, { to: "content", type: "seek", ms: Math.max(0, ms), play: true })
    .catch(() => {})
}

/** The tab with the video: our own page, the one we were opened for, or the one in front. */
async function videoTab() {
  if (place === "left" || place === "inside") return chrome.tabs.getCurrent()
  if (place === "tab") return chrome.tabs.get(Number(params.get("tab"))).catch(() => null)
  return (await chrome.tabs.query({ active: true, currentWindow: true }))[0]
}

// ---- transcript -----------------------------------------------------------------------------

function rename(button, speaker) {
  const row = make("form", "rename")
  const input = make("input", "form-control form-control-sm")
  input.maxLength = 40
  input.value = names[speaker]
  input.setAttribute("aria-label", names[speaker] + " の名前")
  const done = make("button", "btn btn-sm btn-outline-secondary", "名前を保存")
  done.type = "submit"
  row.append(input, done)
  row.addEventListener("keydown", (event) => {
    if (event.key === "Escape") row.replaceWith(button)
  })
  row.addEventListener("submit", async (event) => {
    event.preventDefault()
    try {
      const answer = await ytllApi(`/api/videos/${videoId}/speakers`, { id: speaker, name: input.value })
      names = answer.speakers
      render()
    } catch (error) {
      say(error.message, true)
    }
  })
  button.replaceWith(row)
  input.select()
}

function buildRow(group) {
  const row = document.createElement("li")
  const time = make("button", "when", ytllClock(group.start))
  time.title = "ここから再生"
  time.setAttribute("aria-label", time.textContent + " から再生")
  time.addEventListener("click", () => seek(group.start))
  const words = make("div", "words")
  if (names[group.speaker]) {
    row.classList.add("voice")
    YtllVoice.paint(row, group.speaker)
    if (group.turn || resultPage) {
      const who = make("button", "voice-name", names[group.speaker])
      who.title = "名前を付ける"
      who.addEventListener("click", () => rename(who, group.speaker))
      words.append(who)
    } else row.classList.add("same")
  }
  const text = document.createElement("p")
  text.dir = "auto"
  row.updateWord = YtllTime.paint(text, group.text, settings.highlight === "none" ? [] : group.words, query())
  text.addEventListener("click", (event) => {
    const word = event.target.closest(".timed-word")
    if (word && !getSelection()?.toString().trim()) seek(Number(word.dataset.start) - 80)
  })
  const tr = make("p", "tr")
  tr.dir = "auto"
  YtllTime.paint(tr, group.tr, [], query())
  if (group.draft && group.tr) tr.prepend(make("span", "draft", "仮訳"))
  words.append(text, tr)
  const save = $("save-phrase").content.firstElementChild.cloneNode(true)
  const hint = save.title
  const key = group.start + "\n" + group.text
  row.markSaved = () => {
    const saved = marks.has(key)
    save.classList.toggle("saved", saved)
    save.title = saved ? "この字幕から保存済み。別の部分も選んで保存できます" : hint
    save.setAttribute("aria-description", save.title)
  }
  row.markSaved()
  save.addEventListener("mousedown", (event) => event.preventDefault()) // keep the selection
  save.addEventListener("click", async () => {
    const phrase = ytllPhrase(videoId, group, text, getSelection())
    try {
      const saved = await ytllApi("/api/phrases", phrase)
      if (phrase.video_id !== videoId) return
      marks.add(key)
      row.markSaved()
      $("saved").textContent = saved.new ? "フレーズを保存しました" : "このフレーズは保存済みです"
      chrome.storage.local.set({ ytllUpdated: Date.now() }).catch(() => {})
    } catch (error) {
      say(error.message, true)
    }
  })
  row.group = group
  row.append(time, words, save)
  return row
}

// The panel only needs the neighbours of the playhead. Searching still visits the full video.
function display(from) {
  const items = groups.slice(from, from + DISPLAY)
  const old = new Map(rows.map((row) => [row.group, row]))
  rows[current]?.updateWord(-1)
  rows[current]?.removeAttribute("aria-current")
  current = -1
  renderedFrom = from
  rows = items.map((group) => old.get(group) ?? buildRow(group))
  $("list").replaceChildren(...rows)
}

function render() {
  // Only reuse DOM nodes when scrolling the same view. Search rows keep
  // their object identity even after the user toggles word highlighting.
  rows = []
  groups = resultPage ? resultPage.rows : ytllGroup(cues, settings.length)
  const centre = resultPage ? 0 : ytllIndexAt(groups, ms)
  display(Math.max(0, Math.min(centre - Math.floor(DISPLAY / 2), groups.length - DISPLAY)))
  follow(ms)
}

const tracking = () => $("follow").checked && !query() && !$("lines").hidden
const header = document.querySelector("header")

function centerCurrent(behavior = "auto") {
  if (!tracking() || current < 0 || !innerHeight) return
  const top = getComputedStyle(header).position === "sticky" ? header.offsetHeight : 0
  const row = rows[current].getBoundingClientRect()
  // Only scroll this list. Scrolling the iframe into view can push the video off screen.
  scrollBy({ top: row.top - top - Math.max(0, (innerHeight - top - row.height) / 2), behavior })
}

// A seek while the list is folded, a resize or larger text can move the
// current line out of sight even when playback is paused.
function resizeList() {
  // Keep search reachable if there is room for a bilingual turn underneath.
  // At high zoom, allow scrolling so the header never covers the whole list.
  const lineHeight = parseFloat(getComputedStyle(document.body).lineHeight)
  header.style.position = innerHeight - header.offsetHeight < 5 * lineHeight ? "static" : ""
  centerCurrent("instant")
}
const layout = new ResizeObserver(resizeList)
layout.observe($("list"))
layout.observe(header)
addEventListener("resize", resizeList)

function follow(position) {
  ms = position
  const index = ytllIndexAt(groups, ms)
  if (
    tracking() &&
    index >= 0 &&
    ((index - renderedFrom < 3 && renderedFrom > 0) ||
      (index - renderedFrom >= DISPLAY - 3 && renderedFrom + rows.length < groups.length))
  ) {
    display(Math.max(0, Math.min(index - Math.floor(DISPLAY / 2), groups.length - DISPLAY)))
  }
  const row = index - renderedFrom
  const active = rows[row] && ms < groups[index].end ? row : -1
  rows[active]?.updateWord(ms)
  if (current === active) return
  rows[current]?.updateWord(-1)
  rows[current]?.removeAttribute("aria-current")
  current = active
  rows[current]?.setAttribute("aria-current", "true")
  centerCurrent()
}

function clearResults() {
  ++requestId
  clearTimeout(debounce)
  $("pager").hidden = true
  $("follow").disabled = false
  resultPage = null
}

async function search(offset = 0) {
  if (!query() || !videoId) return
  const generation = ++requestId
  const params = new URLSearchParams({ q: query(), offset, mode: "raw" })
  try {
    const data = await ytllApi("/api/videos/" + videoId + "/reader?" + params)
    if (generation !== requestId) return
    names = data.speakers ?? names
    resultPage = data
    $("pager").hidden = !data.count
    $("prev").disabled = !data.offset
    $("next").disabled = data.offset + data.rows.length >= data.count
    $("matches").textContent = data.offset + 1 + "–" + (data.offset + data.rows.length) + " / " + data.count
    say(data.count ? "検索結果 " + data.count.toLocaleString("ja-JP") + " 件" : "該当する字幕はありません")
    render()
    scrollTo(0, 0)
  } catch (error) {
    if (generation === requestId) say(error.message, true)
  }
}

function reset(id) {
  videoId = id
  marks.clear()
  if (id) loadMarks()
  captionKey = null
  clearResults()
  $("query").value = ""
  $("links").hidden = !id
  $("tools").hidden = !id || $("lines").hidden
  names = {}
  cues = []
  render()
  say("")
  if (!$("phrases").hidden) showPhrases()
}

async function refresh() {
  const tab = await videoTab()
  const request = { to: "content", type: "state", panel: !query() && !$("lines").hidden, known: captionKey }
  const state = tab && (await chrome.tabs.sendMessage(tab.id, request).catch(() => null))
  if (!state?.videoId) {
    if (videoId) {
      tabId = null
      reset(null)
      $("title").textContent = "YouTube の動画を開いてください"
    }
    return
  }
  tabId = tab.id
  ms = Math.floor(state.ms)
  if (state.videoId !== videoId) {
    reset(state.videoId)
    $("review").href = "http://127.0.0.1:4820/#practice/" + videoId
  }
  if ($("title").textContent !== state.title) $("title").textContent = state.title
  const filter = query() ? "?" + new URLSearchParams({ q: query() }) : ""
  const href = "http://127.0.0.1:4820/#read/" + videoId + "/" + ms + filter
  if ($("reader").href !== href) $("reader").href = href
  if (query() || $("lines").hidden) return
  if (state.cues) {
    names = state.status.speakers ?? {}
    cues = state.cues
    captionKey = state.captionKey
    render()
  } else follow(ms)
  if (state.offline) return say("字幕の更新を待っています。サーバーに接続できません。", true)
  const messages = Object.values(state.status.messages ?? {})
  if (!state.count && !state.recording && state.live) {
    messages.push("ライブ字幕を作るには拡張メニューの「タブの音声認識」で認識先を確認して開始してください。")
  } else if (!state.count && !messages.length) {
    messages.push(state.recording ? "再生中の話し声を待っています。" : "まだ字幕がありません。拡張メニューで音声を取り込めます。")
  }
  say(messages.join("　"))
}

$("query").addEventListener("input", (event) => {
  clearResults()
  if (!query()) {
    say("")
    render()
    return
  }
  $("follow").disabled = true
  if (!event.isComposing) debounce = setTimeout(() => search(), 180)
})
$("query").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.isComposing) {
    clearTimeout(debounce)
    search()
  }
})
$("follow").addEventListener("change", () => {
  if ($("follow").checked) render()
})
$("prev").onclick = () => resultPage && search(Math.max(0, resultPage.offset - resultPage.size))
$("next").onclick = () => resultPage && search(resultPage.offset + resultPage.size)

// ---- phrases ----------------------------------------------------------------------------------

async function loadMarks() {
  const request = ++marksRequest
  if (!videoId) return
  try {
    const saved = await ytllApi("/api/phrases?view=marks&video=" + videoId)
    if (request !== marksRequest || !videoId) return
    marks = new Set(saved.filter((item) => item.learning !== 0).map((item) => item.start + "\n" + item.source))
    for (const row of rows) row.markSaved()
  } catch {
    // A missing list of bookmarks shouldn't interrupt playback.
  }
}

let phraseRequest = 0
async function showPhrases(offset = 0) {
  const request = ++phraseRequest
  const here = document.querySelector("[name=range][value=video]")
  if (!videoId) document.querySelector("[name=range][value=all]").checked = true
  else if (here.disabled) here.checked = true
  here.disabled = !videoId
  const all = !here.checked
  const list = $("phrase-list")
  try {
    const params = new URLSearchParams({ view: "panel", offset })
    if (!all && videoId) params.set("video", videoId)
    const page = await ytllApi("/api/phrases?" + params)
    if (request !== phraseRequest) return
    say("")
    $("phrase-pager").hidden = page.count <= page.size
    $("phrase-prev").disabled = !offset
    $("phrase-next").disabled = offset + page.items.length >= page.count
    $("phrase-prev").onclick = () => showPhrases(Math.max(0, offset - page.size))
    $("phrase-next").onclick = () => showPhrases(offset + page.size)
    $("phrase-count").textContent = offset + 1 + "–" + (offset + page.items.length) + " / " + page.count
    list.replaceChildren(...page.items.map(phraseRow))
    scrollTo(0, 0)
    $("phrase-note").textContent = page.items.length
      ? ""
      : all
        ? "フレーズはまだありません。字幕の横のしおりを押すと保存できます。"
        : "この動画のフレーズはまだありません。字幕の横のしおりを押すと保存できます。"
  } catch (error) {
    if (request === phraseRequest) say(error.message, true)
  }
}

function phraseRow(phrase) {
  const row = document.createElement("li")
  const here = phrase.video_id && phrase.video_id === videoId
  const time = make(here ? "button" : "a", "when", phrase.video_id ? ytllClock(phrase.start) : "")
  if (here) {
    time.title = "ここから再生"
    time.addEventListener("click", () => seek(phrase.start - 300))
  } else if (phrase.video_id) {
    time.title = phrase.title
    time.target = "_blank"
    time.href = `http://127.0.0.1:4820/#read/${phrase.video_id}/${phrase.start}`
  }
  const words = make("div", "words")
  if (!here && phrase.title) words.append(make("p", "note", phrase.title))
  const text = make("p", "", phrase.text)
  text.lang = phrase.lang
  words.append(text, make("p", "tr", phrase.tr))
  if (phrase.note) words.append(make("p", "note", phrase.note))
  row.append(time, words)
  return row
}

for (const radio of document.querySelectorAll("[name=range]")) radio.addEventListener("change", () => showPhrases())

// ---- settings -------------------------------------------------------------------------------

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local") return
  if (changes.ytllUpdated) {
    loadMarks()
    if (!$("phrases").hidden) showPhrases()
  }
  if (!changes.settings) return
  const before = settings
  settings = ytllSettings(changes.settings.newValue)
  YtllTheme.set(settings.theme)
  if (settings.length !== before.length || settings.highlight !== before.highlight) render()
})

// ---- tabs -----------------------------------------------------------------------------------

const tabs = [$("tab-lines"), $("tab-phrases")]

function openTab(tab) {
  for (const each of tabs) {
    const on = each === tab
    each.setAttribute("aria-selected", String(on))
    each.tabIndex = on ? 0 : -1
    $(each.getAttribute("aria-controls")).hidden = !on
  }
  $("tools").hidden = !videoId || tab !== tabs[0]
  $("phrase-tools").hidden = tab !== tabs[1]
  say("")
  if (tab === tabs[1]) {
    ++requestId
    clearTimeout(debounce)
    showPhrases()
  } else {
    ++phraseRequest
    loadMarks()
    if (query()) search(resultPage?.offset ?? 0)
    else render()
  }
}

for (const tab of tabs) {
  tab.addEventListener("click", () => openTab(tab))
  tab.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return
    const other = tabs[1 - tabs.indexOf(tab)]
    openTab(other)
    other.focus()
  })
}

;(async () => {
  settings = ytllSettings((await chrome.storage.local.get("settings")).settings)
  YtllTheme.set(settings.theme)
  ytllApi("/api/ping").then(
    ({ settings: { theme } }) => theme !== settings.theme && ytllSave({ theme }),
    () => {},
  )
  let busy = false
  const update = async () => {
    if (busy) return
    busy = true
    try {
      await refresh()
    } catch (error) {
      say(error.message, true)
    } finally {
      busy = false
    }
  }
  update()
  setInterval(update, 700)
  setInterval(async () => {
    if (!videoId || !tabId || document.hidden || $("lines").hidden) return
    const currentTab = tabId
    const state = await chrome.tabs
      .sendMessage(currentTab, { to: "content", type: "playhead" })
      .catch(() => null)
    if (state?.videoId === videoId && currentTab === tabId) follow(state.ms)
  }, 100)
})()
