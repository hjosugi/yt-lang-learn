"use strict"
const $ = (id) => document.getElementById(id)
let tab = null
let state = null
let capturing = false

function say(text, alert = false) {
  $("status").textContent = text
  $("status").classList.toggle("alert", alert)
}

async function refresh() {
  state = tab
    ? await chrome.tabs.sendMessage(tab.id, { to: "content", type: "state" }).catch(() => null)
    : null
  $("controls").hidden = !state?.videoId
  if (!state?.videoId) {
    $("title").textContent = "YouTube の動画を開いてください"
    say("")
    if (state === null && tab?.url?.startsWith("https://www.youtube.com/"))
      say("ページを再読み込みすると使えます。")
    return
  }
  $("title").textContent = state.title
  const answer = await chrome.runtime.sendMessage({ to: "worker", type: "capture-state", tabId: tab.id })
  capturing = Boolean(answer?.value)
  $("capture").textContent = capturing ? "音声の取り込みを止める" : "再生中の音声から字幕を作る"
  $("complete").disabled = state.live || state.offline
  $("capture").disabled = state.offline && !capturing
  if (state.offline)
    return say("履歴と聞き逃しは端末に一時保存します。同期には ytll serve を実行してください。", true)
  const messages = Object.values(state.status.messages ?? {})
  if (capturing && answer?.status) messages.unshift(answer.status)
  say(
    [state.count ? `字幕 ${state.count} 件` : "", ...messages].filter(Boolean).join(" / ") ||
      "確認しています",
  )
}

$("on").addEventListener("change", async (event) => {
  const { settings } = await chrome.storage.local.get("settings")
  await chrome.storage.local.set({ settings: { ...YTLL_DEFAULTS, ...settings, on: event.target.checked } })
})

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

// Must be called directly from the click, or the browser refuses to open the panel.
$("panel").addEventListener("click", () => {
  chrome.sidePanel.open({ windowId: tab.windowId }).then(
    () => window.close(),
    (error) => say(error.message, true),
  )
})
for (const type of ["miss", "replay"]) {
  $(type).addEventListener("click", async () => {
    try {
      await chrome.tabs.sendMessage(tab.id, { to: "content", type, slow: true })
      window.close()
    } catch {
      say("動画のタブを開き直してください。", true)
    }
  })
}
for (const name of ["history", "review", "practice", "read"]) {
  $(name).addEventListener("click", () => {
    const page =
      name === "read"
        ? "read/" + state.videoId + "/" + Math.floor(state.ms)
        : name === "practice"
          ? "practice/" + state.videoId
          : name
    chrome.tabs.create({ url: "http://127.0.0.1:4820/#" + page })
  })
}

;(async () => {
  chrome.runtime.sendMessage({ to: "worker", type: "sync" }).catch(() => {})
  ;[tab] = await chrome.tabs.query({ active: true, currentWindow: true })
  const { settings } = await chrome.storage.local.get("settings")
  $("on").checked = { ...YTLL_DEFAULTS, ...settings }.on
  await refresh()
  setInterval(refresh, 2000)
})()
