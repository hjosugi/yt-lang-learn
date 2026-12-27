"use strict"
const $ = id => document.getElementById(id)
const form = $("form")
let settings = { ...YTLL_DEFAULTS }
let tabId = null
let videoId = null
let rev = null
let cues = []
let groups = []
let rows = []
let current = -1

function say(text, alert = false) {
  $("status").textContent = text
  $("status").classList.toggle("alert", alert)
}

// ---- transcript -----------------------------------------------------------------------------

function buildRow(group) {
  const row = document.createElement("li")
  const time = document.createElement("button")
  time.textContent = ytllClock(group.start)
  time.title = "ここから再生"
  time.addEventListener("click", () => {
    chrome.tabs.sendMessage(tabId, { to: "content", type: "seek", ms: group.start }).catch(() => {})
  })
  const words = document.createElement("div")
  const text = document.createElement("p")
  text.textContent = group.text
  const tr = document.createElement("p")
  tr.className = "tr"
  tr.textContent = group.tr
  words.append(text, tr)
  const save = document.createElement("button")
  save.textContent = "保存"
  save.title = "フレーズに保存 (文の一部を選んでから押すと、その部分だけ)"
  save.addEventListener("mousedown", event => event.preventDefault()) // keep the selection
  save.addEventListener("click", async () => {
    const picked = getSelection().toString().trim()
    const part = picked && group.text.includes(picked) ? picked : group.text
    try {
      await ytllApi("/api/phrases", {
        video_id: videoId, start: group.start, end: group.end, text: part, tr: group.tr, context: group.text,
      })
      save.textContent = "保存済み"
      save.disabled = true
    } catch (error) {
      say(error.message, true)
    }
  })
  row.append(time, words, save)
  return row
}

function render() {
  const old = new Map(groups.map((g, i) => [`${g.start}|${g.text}|${g.tr}`, rows[i]]))
  groups = ytllGroup(cues, settings.length)
  rows = groups.map(g => old.get(`${g.start}|${g.text}|${g.tr}`) ?? buildRow(g))
  $("list").replaceChildren(...rows)
  current = -1
  filter()
}

function filter() {
  const wanted = $("query").value.trim().toLowerCase()
  groups.forEach((g, i) => {
    rows[i].hidden = Boolean(wanted) && !`${g.text}\n${g.tr}`.toLowerCase().includes(wanted)
  })
}

function follow(ms) {
  const index = ytllIndexAt(groups, ms)
  if (index === current) return
  rows[current]?.removeAttribute("aria-current")
  current = index
  rows[current]?.setAttribute("aria-current", "true")
  if ($("follow").checked && !$("query").value && !$("lines").hidden) {
    // The heading stays on top of the list, so keep the current row clear of it.
    document.documentElement.style.scrollPaddingTop = `${document.querySelector("header").offsetHeight}px`
    rows[current]?.scrollIntoView({ block: "center" })
  }
}

async function refresh() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  const state = tab ? await chrome.tabs.sendMessage(tab.id, { to: "content", type: "state" }).catch(() => null) : null
  if (!state?.videoId) return
  tabId = tab.id
  if (state.videoId !== videoId) {
    videoId = state.videoId
    rev = null
    cues = []
    render()
  }
  $("title").textContent = state.title
  try {
    const answer = await ytllApi(`/api/videos/${videoId}${rev === null ? "" : `?rev=${rev}`}`)
    rev = answer.rev
    if (answer.cues) {
      cues = answer.cues
      render()
    }
    say(Object.values(answer.status).join(" / ") || (cues.length ? `字幕 ${cues.length} 件` : "字幕を確認しています"))
  } catch (error) {
    say(error.message, true)
  }
  follow(state.ms)
}

$("query").addEventListener("input", filter)

// ---- settings -------------------------------------------------------------------------------

const UNITS = { linger: "秒", size: "%", bottom: "%" }

function showSettings() {
  for (const field of form.elements) {
    if (field.type === "checkbox") field.checked = settings[field.name]
    else if (field.name in settings) field.value = settings[field.name]
  }
  for (const [name, unit] of Object.entries(UNITS)) form.elements[`${name}-value`].value = `${settings[name]}${unit}`
}

form.addEventListener("input", async event => {
  const field = event.target
  let value = field.type === "checkbox" ? field.checked : field.value
  if (typeof YTLL_DEFAULTS[field.name] === "number") value = Number(value)
  settings = { ...settings, [field.name]: value }
  showSettings()
  await chrome.storage.local.set({ settings })
})

chrome.storage.onChanged.addListener((changes, area) => {
  if (area !== "local" || !changes.settings) return
  const before = settings.length
  settings = { ...YTLL_DEFAULTS, ...changes.settings.newValue }
  showSettings()
  if (settings.length !== before || changes.settings.oldValue?.length !== settings.length) render()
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
  tab.addEventListener("keydown", event => {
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
  setInterval(async () => {
    if (busy) return
    busy = true
    await refresh().finally(() => (busy = false))
  }, 700)
})()
