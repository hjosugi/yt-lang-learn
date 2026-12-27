"use strict"
const $ = (id) => document.getElementById(id)
const form = $("form")
let settings = { ...YTLL_DEFAULTS }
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
let debounce
const DISPLAY = 19
const query = () => $("query").value.trim()

function say(text, alert = false) {
  if ($("status").textContent !== text) $("status").textContent = text
  $("status").classList.toggle("alert", alert)
}

// ---- transcript -----------------------------------------------------------------------------

function buildRow(group) {
  const row = document.createElement("li")
  const time = document.createElement("button")
  time.textContent = ytllClock(group.start)
  time.title = "ここから再生"
  time.setAttribute("aria-label", time.textContent + " から再生")
  time.addEventListener("click", () => {
    chrome.tabs
      .sendMessage(tabId, { to: "content", type: "seek", ms: group.start, play: true })
      .catch(() => {})
  })
  const words = document.createElement("div")
  const text = document.createElement("p")
  text.dir = "auto"
  row.updateWord = YtllTime.paint(text, group.text, settings.highlight ? group.words : [], query())
  text.addEventListener("click", (event) => {
    const word = event.target.closest(".timed-word")
    if (!word || getSelection()?.toString().trim()) return
    chrome.tabs
      .sendMessage(tabId, {
        to: "content",
        type: "seek",
        ms: Math.max(0, Number(word.dataset.start) - 80),
        play: true,
      })
      .catch(() => {})
  })
  const tr = document.createElement("p")
  tr.className = "tr"
  tr.dir = "auto"
  YtllTime.paint(tr, group.tr, [], query())
  words.append(text, tr)
  const save = document.createElement("button")
  save.textContent = "保存"
  save.title = "フレーズに保存 (文の一部を選んでから押すと、その部分だけ)"
  save.addEventListener("mousedown", (event) => event.preventDefault()) // keep the selection
  save.addEventListener("click", async () => {
    const phrase = ytllPhrase(videoId, group, text, getSelection())
    try {
      await ytllApi("/api/phrases", phrase)
      save.textContent = "保存済み"
      // Allow a second selection from the same sentence.
      setTimeout(() => {
        save.textContent = "保存"
      }, 1500)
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

function follow(position) {
  ms = position
  const index = ytllIndexAt(groups, ms)
  const track = $("follow").checked && !query() && !$("lines").hidden
  if (
    track &&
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
  if (track && current >= 0) {
    const header = document.querySelector("header")
    document.documentElement.style.scrollPaddingTop =
      getComputedStyle(header).position === "sticky" ? header.offsetHeight + "px" : "0"
    rows[current].scrollIntoView({ block: "center" })
  }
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
  captionKey = null
  clearResults()
  $("query").value = ""
  $("reader").hidden = !id
  cues = []
  render()
  say("")
}

async function refresh() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  const request = { to: "content", type: "state", panel: !query() && !$("lines").hidden, known: captionKey }
  const state = tab && (await chrome.tabs.sendMessage(tab.id, request).catch(() => null))
  $("practice").hidden = !state?.videoId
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
  const href = "http://127.0.0.1:4820/#read/" + videoId + "/" + ms
  if ($("reader").href !== href) $("reader").href = href
  if (query() || $("lines").hidden) return
  if (state.cues) {
    cues = state.cues
    captionKey = state.captionKey
    render()
  } else follow(ms)
  if (state.offline) return say("字幕の更新を待っています。サーバーに接続できません。", true)
  const count = state.count || cues.length
  say(
    Object.values(state.status.messages ?? {}).join(" / ") ||
      (count ? "字幕 " + count.toLocaleString("ja-JP") + " 区間" : "字幕を確認しています"),
  )
}

for (const type of ["miss", "replay"]) {
  $(type).addEventListener("click", () => {
    if (tabId === null) return
    chrome.tabs
      .sendMessage(tabId, { to: "content", type, slow: true })
      .catch(() => say("動画のタブを開き直してください。", true))
  })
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

// ---- settings -------------------------------------------------------------------------------

const UNITS = { linger: "秒", size: "%", bottom: "%" }

function showSettings() {
  for (const field of form.elements) {
    if (field.type === "checkbox") field.checked = settings[field.name]
    else if (field.name in settings) field.value = settings[field.name]
  }
  for (const [name, unit] of Object.entries(UNITS))
    form.elements[`${name}-value`].value = `${settings[name]}${unit}`
}

form.addEventListener("input", async (event) => {
  const field = event.target
  let value = field.type === "checkbox" ? field.checked : field.value
  if (typeof YTLL_DEFAULTS[field.name] === "number") value = Number(value)
  settings = { ...settings, [field.name]: value }
  if (field.name === "length" || field.name === "highlight") render()
  showSettings()
  await chrome.storage.local.set({ settings })
})

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes.settings) return
  const before = settings
  settings = { ...YTLL_DEFAULTS, ...changes.settings.newValue }
  showSettings()
  if (settings.length !== before.length || settings.highlight !== before.highlight) render()
})

// ---- tabs -----------------------------------------------------------------------------------

const tabs = [$("tab-lines"), $("tab-settings")]

function openTab(tab) {
  for (const each of tabs) {
    const on = each === tab
    each.setAttribute("aria-selected", String(on))
    each.tabIndex = on ? 0 : -1
    $(each.getAttribute("aria-controls")).hidden = !on
  }
  $("tools").hidden = tab !== tabs[0]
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
  settings = { ...YTLL_DEFAULTS, ...(await chrome.storage.local.get("settings")).settings }
  showSettings()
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
