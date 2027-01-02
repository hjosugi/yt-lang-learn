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
let retryOffset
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
      say(ytllErrorText(error), true)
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
  words.append(text, tr)
  const save = $("save-phrase").content.firstElementChild.cloneNode(true)
  const hint = save.title
  const key = group.start + "\n" + group.text
  row.markSaved = () => {
    const saved = marks.has(key)
    save.classList.toggle("saved", saved)
    save.setAttribute("aria-label", time.textContent + (saved ? " から保存済み。別の部分をフレーズに保存" : " の字幕をフレーズに保存"))
    save.title = saved ? "この字幕から保存済み。別の部分も選んで保存できます" : hint
    save.setAttribute("aria-description", save.title)
  }
  row.markSaved()
  save.addEventListener("mousedown", (event) => event.preventDefault()) // keep the selection
  save.addEventListener("click", async () => {
    const selection = getSelection()
    const phrase = ytllPhrase(videoId, group, text, selection)
    row.querySelector(".save-error, .save-note")?.remove()
    // A saved excerpt must not turn into a second, whole-line bookmark by accident.
    const picked = selection?.toString().trim()
    const range = picked ? selection.getRangeAt(0) : null
    if ((marks.has(key) && !picked) || (picked && phrase.text !== picked)) {
      const note = make("p", "note save-note", picked
        ? "保存する部分を原文から選んでください。"
        : "別の部分を保存するには原文から選んでください。削除は「フレーズ」の「フレーズを開く」からできます。")
      note.setAttribute("role", "status")
      row.append(note)
      return
    }
    save.disabled = true
    save.setAttribute("aria-busy", "true")
    try {
      const saved = await ytllApi("/api/phrases", phrase)
      if (phrase.video_id !== videoId) return
      marks.add(key)
      row.markSaved()
      // A slow save must not clear a different phrase selected in the meantime.
      if (range && selection.rangeCount && selection.getRangeAt(0) === range && selection.toString().trim() === picked) {
        selection.removeAllRanges()
      }
      if (pointed === save) aimAt(null)
      else if (range && tracking()) {
        follow(ms)
        centerCurrent()
      }
      $("saved").textContent = saved.new ? "フレーズを保存しました" : "このフレーズは保存済みです"
      chrome.storage.local.set({ ytllUpdated: Date.now() }).catch(() => {})
    } catch (error) {
      if (phrase.video_id !== videoId) return
      const failure = make("p", "note save-error", "保存できませんでした。" + ytllErrorText(error))
      failure.setAttribute("role", "alert")
      row.append(failure)
      pauseTracking()
    } finally {
      save.disabled = false
      save.removeAttribute("aria-busy")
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
  if (current < 0) centerCurrent()
}

const selecting = () => {
  const selection = getSelection()
  return selection && !selection.isCollapsed && $("list").contains(selection.anchorNode)
}
const following = () => $("follow").checked && $("paused").hidden && !query() && !$("lines").hidden
let pointed = null
const tracking = () => following() && !selecting() && !pointed?.isConnected
const header = document.querySelector("header")

// A new line can move another bookmark under a stationary pointer. Hold only
// after an actual pointer movement, not when scrolling passes under it.
function aimAt(button) {
  if (pointed === button) return
  const held = pointed?.isConnected
  pointed = button
  if (held && tracking()) {
    follow(ms)
    centerCurrent()
  }
}
document.addEventListener("pointermove", (event) => {
  if (event.pointerType === "mouse") aimAt(event.target.closest("#list button"))
})
document.documentElement.addEventListener("pointerleave", () => aimAt(null))
addEventListener("blur", () => aimAt(null))

function showPaused(paused) {
  $("paused").hidden = !paused
  if (paused) {
    const first = rows[0]?.group.start ?? 0
    $("earlier").hidden = !first
    $("earlier").href = "http://127.0.0.1:4820/#read/" + videoId + "/" + Math.max(0, first - 1)
  }
}

function pauseTracking() {
  if (following() && rows.length && document.documentElement.scrollHeight > innerHeight) {
    $("follow").checked = false
    showPaused(true)
  }
}
// A scrollbar drag has no wheel or key event. Ignore our own instant jumps.
let trackedY = 0
addEventListener("scroll", () => {
  if (Math.abs(scrollY - trackedY) > 1) pauseTracking()
})
addEventListener("wheel", (event) => {
  if (!event.ctrlKey && event.deltaY) pauseTracking()
}, { passive: true })
addEventListener("touchmove", pauseTracking, { passive: true })
$("list").addEventListener("focusin", (event) => {
  if (event.target.matches(":focus-visible:not(li)")) pauseTracking()
})
$("toggle-tools").addEventListener("keydown", (event) => {
  if (event.key !== "Tab" || event.shiftKey || !$("tools").hidden || !following()) return
  // Enter the transcript at the playhead. Shift+Tab can still reach older lines.
  const time = playheadRow()?.querySelector(".when")
  if (!time) return
  event.preventDefault()
  time.focus()
})
addEventListener("keydown", (event) => {
  if (event.target === $("query") || event.defaultPrevented) return
  if (["PageUp", "PageDown", "Home", "End", "ArrowUp", "ArrowDown"].includes(event.key)) pauseTracking()
})
$("resume").onclick = () => {
  pointed = null
  showPaused(false)
  $("follow").checked = true
  render()
  // Start the next Tab at the playhead, even with older rows above it.
  const target = playheadRow() ?? $("toggle-tools")
  if (target.tagName === "LI") target.tabIndex = -1
  target.focus({ preventScroll: true })
}

// Live words arrive after the sound. Keep the latest available line in view
// without marking it as still being spoken.
function playheadRow() {
  return rows[Math.max(0, ytllIndexAt(groups, ms) - renderedFrom)]
}

function centerCurrent() {
  if (!tracking() || !rows.length || !innerHeight) return
  const sticky = getComputedStyle(header).position === "fixed"
  if (!sticky && !$("tools").hidden) return
  const top = sticky ? header.offsetHeight : 0
  const row = playheadRow()?.getBoundingClientRect()
  if (!row) return
  // Only scroll this list. Scrolling the iframe into view can push the video off screen.
  scrollBy({ top: row.top - top - Math.max(0, (innerHeight - top - row.height) / 2), behavior: "instant" })
  trackedY = scrollY
}

// A seek while the list is folded, a resize or larger text can move the
// current line out of sight even when playback is paused.
function resizeList() {
  // Keep search reachable if there is room for a bilingual turn underneath.
  // At high zoom, allow scrolling so the header never covers the whole list.
  const lineHeight = parseFloat(getComputedStyle(document.body).lineHeight)
  const wasSticky = getComputedStyle(header).position === "fixed"
  header.style.position = innerHeight - header.offsetHeight < 5 * lineHeight ? "static" : ""
  const inset = header.style.position === "static" ? "" : header.offsetHeight + "px"
  document.body.style.paddingTop = inset
  document.documentElement.style.scrollPaddingTop = inset
  if (wasSticky && header.style.position === "static" && !$("tools").hidden) {
    scrollTo(0, 0)
    trackedY = scrollY
  }
  centerCurrent()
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
  retryOffset = undefined
  clearTimeout(debounce)
  $("list").hidden = false
  $("pager").hidden = true
  $("follow").disabled = false
  resultPage = null
}

function showTools(open) {
  const button = $("toggle-tools")
  // Without a single line there is nothing to search, follow or practise.
  button.hidden = !videoId || $("lines").hidden || !cues.length
  button.setAttribute("aria-expanded", String(open))
  button.textContent = open ? "閉じる" : "検索・表示"
  $("tools").hidden = button.hidden || !open
}

$("toggle-tools").onclick = () => {
  const opening = $("tools").hidden
  showTools(opening)
  if (opening) {
    $("query").focus({ preventScroll: true })
    resizeList()
    if (getComputedStyle(header).position !== "fixed") {
      scrollTo(0, 0)
      trackedY = scrollY
    }
  } else {
    // A hidden search must never leave the list filtered or stop playback tracking.
    const filtered = query()
    $("query").value = ""
    clearResults()
    showPaused(!$("follow").checked)
    say("")
    if (filtered) render()
    $("toggle-tools").focus({ preventScroll: true })
    resizeList()
  }
}
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && !event.isComposing && !$("tools").hidden && !event.target.closest(".rename")) {
    event.preventDefault()
    $("toggle-tools").click()
  }
})

async function search(offset) {
  if (!query() || !videoId) return
  const generation = ++requestId
  $("list").hidden = $("pager").hidden = true
  say("検索中…")
  // The reader can centre the first page around the last match before playback.
  const params = new URLSearchParams({ q: query(), mode: "raw" })
  if (offset == null) params.set("at", Math.max(0, Math.floor(ms)))
  else params.set("offset", offset)
  try {
    const data = await ytllApi("/api/videos/" + videoId + "/reader?" + params)
    if (generation !== requestId) return
    retryOffset = undefined
    names = data.speakers ?? names
    resultPage = data
    $("list").hidden = false
    $("pager").hidden = !data.count
    $("prev").disabled = !data.offset
    $("next").disabled = data.offset + data.rows.length >= data.count
    $("matches").textContent = data.offset + 1 + "–" + (data.offset + data.rows.length) + " / " + data.count
    say(data.count ? "検索結果 " + data.count.toLocaleString("ja-JP") + " 件" : "該当する字幕はありません")
    render()
    scrollTo(0, 0)
    if (offset == null && data.index > 0 && getComputedStyle(header).position === "fixed") {
      const row = rows[data.index].getBoundingClientRect()
      scrollBy(0, Math.max(0, row.bottom - innerHeight))
    }
  } catch (error) {
    if (generation !== requestId) return
    retryOffset = offset
    say("字幕を検索できませんでした。" + ytllErrorText(error) + " Enter で再試行できます。", true)
    $("query").focus()
  }
}

function reset(id) {
  videoId = id
  readingY = null
  marks.clear()
  if (id) loadMarks()
  captionKey = null
  clearResults()
  $("query").value = ""
  $("links").hidden = !id
  showPaused(false)
  $("follow").checked = true
  showTools(false)
  names = {}
  cues = []
  render()
  say("")
  if (!$("phrases").hidden) showPhrases()
}

async function refresh() {
  const tab = await videoTab()
  const request = { to: "content", type: "state", panel: tracking(), known: captionKey }
  const state = tab && (await chrome.tabs.sendMessage(tab.id, request).catch(() => null))
  if (!state?.videoId) {
    if (videoId) {
      tabId = null
      reset(null)
      $("title").textContent = "YouTube の動画を開いてください"
    }
    if (!$("lines").hidden && (place === "left" || place === "inside")) say($("title").textContent)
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
  if (state.cues && (tracking() || !rows.length)) {
    names = state.status.speakers ?? {}
    cues = state.cues
    captionKey = state.captionKey
    showTools($("toggle-tools").getAttribute("aria-expanded") === "true")
    render()
  } else follow(ms)
  document.documentElement.classList.toggle("offline", Boolean(state.offline))
  if (state.offline) return say("このPCの字幕サーバーに接続できません。このPCを再起動すると自動で起動します。", true)
  const { capture, ...status } = state.status.messages ?? {}
  const messages = Object.values(status)
  const problem = state.status.problem
  if (problem) messages.sort((a, b) => (b === problem) - (a === problem))
  if (capture && !state.count) messages.push(capture)
  if (!state.count && !state.recording && state.live) {
    messages.push("ライブ字幕を作るには拡張メニューの「タブの音声認識」で認識先を確認して開始してください。")
  } else if (!state.count && !messages.length) {
    messages.push(state.recording
      ? "再生中の話し声を待っています。"
      : "この動画の字幕はまだありません。拡張メニューでタブの音声を取り込めます。")
  }
  say(messages.join("\n"), Boolean(problem) && !state.count)
}

$("query").addEventListener("input", (event) => {
  showPaused(!$("follow").checked && !query())
  clearResults()
  if (!query()) {
    say("")
    render()
    return
  }
  $("follow").disabled = true
  $("list").hidden = true
  say("検索中…")
  if (!event.isComposing) debounce = setTimeout(() => search(), 180)
})
$("query").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.isComposing) {
    clearTimeout(debounce)
    search(retryOffset)
  }
})
$("follow").addEventListener("change", () => {
  showPaused(!$("follow").checked)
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
let phraseOffset = 0
async function showPhrases(offset = 0, refreshOnly = false) {
  const request = ++phraseRequest
  phraseOffset = offset
  const here = document.querySelector("[name=range][value=video]")
  if (!videoId) document.querySelector("[name=range][value=all]").checked = true
  else if (here.disabled) here.checked = true
  here.disabled = !videoId
  const all = !here.checked
  const list = $("phrase-list")
  if (!refreshOnly) {
    list.replaceChildren()
    $("phrase-pager").hidden = $("phrase-more").hidden = true
    $("phrase-note").textContent = "読み込み中…"
  }
  try {
    const params = new URLSearchParams({ view: "panel", offset })
    if (!all && videoId) params.set("video", videoId)
    const page = await ytllApi("/api/phrases?" + params)
    if (request !== phraseRequest) return
    if (offset && !page.items.length) {
      return showPhrases(Math.max(0, Math.ceil(page.count / page.size) - 1) * page.size)
    }
    say("")
    $("phrase-pager").hidden = page.count <= page.size
    $("phrase-prev").disabled = !offset
    $("phrase-next").disabled = offset + page.items.length >= page.count
    $("phrase-more").hidden = $("phrase-next").disabled
    $("phrase-prev").onclick = () => showPhrases(Math.max(0, offset - page.size))
    $("phrase-more").onclick = $("phrase-next").onclick = () => showPhrases(offset + page.size)
    $("phrase-count").textContent = offset + 1 + "–" + (offset + page.items.length) + " / " + page.count
    list.replaceChildren(...page.items.map(phraseRow))
    if (!refreshOnly) scrollTo(0, 0)
    // No subtitles, no bookmark button to point at.
    const how = cues.length ? "字幕の横のしおりを押すと保存できます。" : ""
    $("phrase-note").textContent = page.items.length
      ? ""
      : all
        ? "フレーズはまだありません。" + how
        : "この動画のフレーズはまだありません。" + how
  } catch (error) {
    if (request === phraseRequest) {
      $("phrase-note").textContent = ""
      say("フレーズを読み込めませんでした。" + ytllErrorText(error) + " 「フレーズ」をもう一度押すと再試行できます。", true)
    }
  }
}

function phraseRow(phrase) {
  const row = document.createElement("li")
  const here = phrase.video_id && phrase.video_id === videoId
  const time = make(here ? "button" : "a", "when", phrase.video_id ? ytllClock(phrase.start) : "")
  if (here) {
    time.title = "ここから再生"
    time.setAttribute("aria-label", time.textContent + " から再生")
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

// The library can edit or delete phrases without going through extension storage.
addEventListener("focus", () => {
  if ($("phrases").hidden) loadMarks()
  else showPhrases(phraseOffset, true)
})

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
let readingY = null

function openTab(tab) {
  if (!$("lines").hidden) readingY = !$("follow").checked && !query() ? scrollY : null
  for (const each of tabs) {
    const on = each === tab
    each.setAttribute("aria-selected", String(on))
    each.tabIndex = on ? 0 : -1
    $(each.getAttribute("aria-controls")).hidden = !on
  }
  showTools($("toggle-tools").getAttribute("aria-expanded") === "true")
  showPaused(tab === tabs[0] && !$("follow").checked && !query())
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
    else if (readingY !== null && !$("follow").checked) {
      resizeList()
      scrollTo({ top: readingY, behavior: "instant" })
      readingY = null
    } else render()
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
      say(ytllErrorText(error), true)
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
