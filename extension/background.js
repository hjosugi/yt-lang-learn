"use strict"
// Talks to the local server for the other parts, and owns the recording of a tab's sound.

const SERVER = "http://127.0.0.1:4820"

async function request(path, body) {
  let response
  try {
    response = await fetch(SERVER + path, {
      method: body === undefined ? "GET" : "POST",
      signal: AbortSignal.timeout(8000),
      headers: { "X-YTLL": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch {
    return { error: "このPCの字幕サーバーに接続できません。このPCを再起動すると自動で起動します。", offline: true, retry: true }
  }
  if (
    response.ok &&
    /^\/api\/videos\/[\w-]{11}\/clip$/.test(path) &&
    response.headers.get("content-type") === "audio/wav"
  ) {
    // Chrome's extension messages carry JSON. Encode only this user-requested short clip.
    const bytes = new Uint8Array(await response.arrayBuffer())
    if (!bytes.length || bytes.length > 1_500_000) return { error: "音声の長さを確認してください" }
    let binary = ""
    for (let i = 0; i < bytes.length; i += 8192) binary += String.fromCharCode(...bytes.subarray(i, i + 8192))
    return { value: "data:audio/wav;base64," + btoa(binary) }
  }
  const value = await response.json().catch(() => null)
  return response.ok && value !== null
    ? { value }
    : {
      error: value?.error ?? "サーバーで処理できませんでした。少し待ってから、もう一度試してください。",
      retry: response.status >= 500,
    }
}

// Keep just the latest cumulative snapshot per viewing until the server acknowledges it.
// tab ids can be reused. Use the per-viewing random id and sequence instead.
let changes = Promise.resolve()
let draining = false
let retryAfter = 0

function ordered(change) {
  const pending = changes.then(change)
  changes = pending.catch(() => {})
  return pending
}

function acknowledge(key, seq) {
  return ordered(async () => {
    const current = (await chrome.storage.local.get(key))[key]
    if (current && current.seq <= seq) await chrome.storage.local.remove(key)
  })
}

async function flushLibrary() {
  if (draining || Date.now() < retryAfter) return
  draining = true
  try {
    const all = await chrome.storage.local.get(null)
    for (const [key, item] of Object.entries(all)) {
      if (!key.startsWith("ytll-pending-")) continue
      const answer = await request(item.path, item.body)
      if (answer.offline) break
      if (!answer.error) await acknowledge(key, item.seq)
    }
  } finally {
    retryAfter = Date.now() + 15000
    draining = false
  }
}

async function api(path, body) {
  const action = path.match(/^\/api\/videos\/([\w-]{11})\/(watch|miss)(?:\?|$)/)
  const save = action && (action[2] === "miss" || body?.session)
  let key, seq
  if (save) {
    const [, id, kind] = action
    key = "ytll-pending-" + (kind === "watch" ? body.session : id + "-" + body.pos)
    seq = body.seq || 0
    const syncPath = "/api/videos/" + id + (kind === "watch" ? "/sync" : "/miss")
    await ordered(async () => {
      const pending = (await chrome.storage.local.get(key))[key]
      if (!pending || pending.seq < seq) {
        await chrome.storage.local.set({ [key]: { path: syncPath, seq, body } })
      }
    })
  }
  const result = await request(path, body)
  if (!result.error) {
    if (save) await acknowledge(key, seq)
    flushLibrary().catch(() => {})
  } else if (result.retry && !result.offline && save && action[2] === "miss") {
    // Kept above and sent again later, but the cause may need the viewer, so it is not hidden.
    return { error: result.error.replace(/^操作に失敗しました。/, "") + "控えは残してあり、後で自動でもう一度保存します。" }
  } else if (result.offline && save && action[2] === "miss") {
    return { value: { queued: true } }
  }
  return result
}

async function tellPage(tabId, on) {
  await chrome.tabs.sendMessage(tabId, { to: "content", type: "recording", on }).catch(() => {})
}

async function hasRecorder() {
  return (await chrome.runtime.getContexts({ contextTypes: ["OFFSCREEN_DOCUMENT"] })).length > 0
}

async function showCapture(tabId, active) {
  if (active) {
    await chrome.action.setBadgeBackgroundColor({ tabId, color: "#cc0000" })
    await chrome.action.setBadgeTextColor({ tabId, color: "#ffffff" })
  }
  await chrome.action.setBadgeText({ tabId, text: active ? "REC" : "" })
  await chrome.action.setTitle({ tabId, title: active ? "このタブの音声を取り込み中。開いて停止" : "yt-lang-learn" })
}

// The popup asks for the stream id, because opening it is what gives us the right to the tab.
async function startCapture({ streamId, tabId, videoId, useApi }) {
  await stopCapture()
  await chrome.offscreen.createDocument({
    url: "offscreen.html",
    reasons: ["USER_MEDIA"],
    justification: "再生中の音声から字幕を作るため",
  })
  const session = useApi === true ? crypto.randomUUID() : ""
  const answer = await chrome.runtime.sendMessage({ to: "recorder", type: "start", streamId, videoId, tabId, session })
  if (!answer?.value) {
    await chrome.offscreen.closeDocument()
    return answer ?? { error: "録音を開始できませんでした。ページを再読み込みして、もう一度試してください。" }
  }
  if (session) {
    const activation = await request(`/api/videos/${videoId}/speech`, { session, start: true })
    if (!activation.value?.ok) {
      await chrome.offscreen.closeDocument()
      return { error: activation.error || "音声認識APIを開始できませんでした。" }
    }
  }
  await chrome.storage.session.set({ capture: { tabId, videoId, session } })
  await showCapture(tabId, true)
  await tellPage(tabId, true)
  return { value: true }
}

async function stopCapture(tabId, videoId) {
  const { capture } = await chrome.storage.session.get("capture")
  if (tabId != null && (capture?.tabId !== tabId || (videoId && capture.videoId !== videoId))) return
  await chrome.storage.session.remove("capture")
  const stopping = capture?.session
    ? request(`/api/videos/${capture.videoId}/speech`, { session: capture.session, start: false })
    : null
  if (await hasRecorder()) {
    await chrome.runtime.sendMessage({ to: "recorder", type: "finish" }).catch(() => {})
    await chrome.offscreen.closeDocument()
  }
  if (capture) {
    await showCapture(capture.tabId, false).catch(() => {})
    await tellPage(capture.tabId, false)
  }
  await stopping
  return { value: true }
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message.to !== "worker") return false
  const work = {
    api: () => api(message.path, message.body),
    // Register a panel for this video tab only. A window-wide default would
    // leave an empty transcript beside every other website.
    "video-panel": () => chrome.sidePanel.setOptions({
      tabId: sender.tab.id,
      path: "panel.html",
      enabled: message.enabled,
    }),
    sync: async () => {
      retryAfter = 0
      await flushLibrary()
      return { value: true }
    },
    "capture-start": () => startCapture(message),
    "capture-stop": () => stopCapture(sender.tab?.id ?? message.tabId, message.videoId),
    "capture-state": async () => {
      const { capture } = await chrome.storage.session.get("capture")
      const value = Boolean(
        capture && capture.tabId === (message.tabId ?? sender.tab?.id) && (await hasRecorder()),
      )
      const info = value
        ? await chrome.runtime.sendMessage({ to: "recorder", type: "status" }).catch(() => null)
        : null
      return { value, useApi: Boolean(value && capture.session), status: info?.status || "", problem: info?.problem }
    },
  }[message.type]
  if (!work) return false
  work().then(reply, (error) => reply({ error: String(error?.message ?? error) }))
  return true
})

chrome.runtime.onStartup.addListener(() => flushLibrary().catch(() => {}))
chrome.tabs.onUpdated.addListener(async (tabId, change, tab) => {
  if (!change.url && change.status !== "loading") return
  // Outside the permitted YouTube origin tab.url may be absent, and the
  // previous page's content script can no longer turn off its panel.
  if (!tab.url?.startsWith("https://www.youtube.com/")) {
    chrome.sidePanel.setOptions({ tabId, enabled: false }).catch(() => {})
  }
  const { capture } = await chrome.storage.session.get("capture")
  if (capture?.tabId !== tabId) return
  // Stop before placing any subsequent tab's audio into this video's timeline.
  // A loading event often carries no change.url at all, including
  // refreshing or jumping within the same video. Check the current tab.
  const address = change.url ?? tab.url
  const url = address && new URL(address)
  const id =
    url && url.origin === "https://www.youtube.com"
      ? url.pathname === "/watch"
        ? url.searchParams.get("v")
        : url.pathname.match(/^\/(?:shorts|live)\/([\w-]{11})/)?.[1]
      : null
  if (id !== capture.videoId) await stopCapture(tabId, capture.videoId)
})

chrome.tabs.onRemoved.addListener(async (tabId) => {
  const { capture } = await chrome.storage.session.get("capture")
  if (capture?.tabId === tabId) await stopCapture(tabId, capture.videoId)
})

chrome.commands.onCommand.addListener(async (command, tab) => {
  if (tab?.id) await chrome.tabs.sendMessage(tab.id, { to: "content", type: command }).catch(() => {})
})
