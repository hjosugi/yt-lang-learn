"use strict"
// Talks to the local server for the other parts, and owns the recording of a tab's sound.

const SERVER = "http://127.0.0.1:4820"

async function api(path, body) {
  let response
  try {
    response = await fetch(SERVER + path, {
      method: body === undefined ? "GET" : "POST",
      headers: { "X-YTLL": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    return { error: "サーバーに接続できません。ytll serve を実行してください", offline: true }
  }
  const value = await response.json().catch(() => null)
  return response.ok ? { value } : { error: value?.error ?? `サーバーのエラー (${response.status})` }
}

async function tellPage(tabId, on) {
  await chrome.tabs.sendMessage(tabId, { to: "content", type: "recording", on }).catch(() => {})
}

async function hasRecorder() {
  return (await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] })).length > 0
}

// The popup asks for the stream id, because opening it is what gives us the right to the tab.
async function startCapture({ streamId, tabId, videoId }) {
  await stopCapture()
  await chrome.offscreen.createDocument({
    url: "offscreen.html",
    reasons: ["USER_MEDIA"],
    justification: "再生中の音声から字幕を作るため",
  })
  const answer = await chrome.runtime.sendMessage({ to: "recorder", type: "start", streamId, videoId, tabId })
  if (answer?.error) {
    await chrome.offscreen.closeDocument()
    return answer
  }
  await chrome.storage.session.set({ capture: { tabId, videoId } })
  await chrome.action.setBadgeText({ text: "録", tabId })
  await tellPage(tabId, true)
  return { value: true }
}

async function stopCapture() {
  const { capture } = await chrome.storage.session.get("capture")
  await chrome.storage.session.remove("capture")
  if (await hasRecorder()) await chrome.offscreen.closeDocument()
  if (capture) {
    await chrome.action.setBadgeText({ text: "", tabId: capture.tabId }).catch(() => {})
    await tellPage(capture.tabId, false)
  }
  return { value: true }
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message.to !== "worker") return false
  const work = {
    api: () => api(message.path, message.body),
    "capture-start": () => startCapture(message),
    "capture-stop": () => stopCapture(),
    "capture-state": async () => {
      const { capture } = await chrome.storage.session.get("capture")
      return { value: Boolean(capture && capture.tabId === (message.tabId ?? sender.tab?.id) && (await hasRecorder())) }
    },
  }[message.type]
  if (!work) return false
  work().then(reply, error => reply({ error: String(error?.message ?? error) }))
  return true
})

chrome.tabs.onRemoved.addListener(async tabId => {
  const { capture } = await chrome.storage.session.get("capture")
  if (capture?.tabId === tabId) await stopCapture()
})

chrome.commands.onCommand.addListener(async (command, tab) => {
  if (tab?.id) await chrome.tabs.sendMessage(tab.id, { to: "content", type: command }).catch(() => {})
})
