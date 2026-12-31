// Edit src/extension/menu.ts, then run npm run build.
"use strict"

interface MenuElements {
  on: HTMLInputElement
  "auto-size": HTMLInputElement
  "font-size": HTMLInputElement
  placement: HTMLSelectElement
  count: HTMLSelectElement
  usage: HTMLAnchorElement
  recognition: HTMLDetailsElement
  capture: HTMLButtonElement
  "api-choice": HTMLSelectElement
  "api-setup": HTMLDetailsElement
}
type MenuId = keyof MenuElements | "use-api" | "api-price" | "api-live" | "result" | "open-side" | "open-tab" | "recognition-edit" | "current-recognition"
  | "audio" | "audio-settings" | "locations" | "video-actions" | "recording" | "progress" | "status" | "server-help" | "method" | "translation"

function $<K extends MenuId>(id: K) {
  return document.getElementById(id) as K extends keyof MenuElements ? MenuElements[K] : HTMLElement
}
let tab: chrome.tabs.Tab & { id: number }
let state: PlayingTab | null
let settings: MenuSettings
let savedRevision = 0
let capturing = false
let apiAvailable = false
let defaultProvider: ServerSettings["capture_provider"] = "local"
let override: ServerSettings["capture_provider"] | undefined
let serverReady = false
let busy = false

function say(message: string, error = false) {
  $("result").textContent = message
  $("result").hidden = !message
  $("result").classList.toggle("error", error)
}

function show() {
  $("on").checked = settings.on && !settings.folded
  $("placement").value = settings.placement
  $("count").value = settings.count === 1 ? "1" : settings.count + "-" + settings.advance
  $("auto-size").checked = !settings.fontSize
  if (document.activeElement !== $("font-size")) $("font-size").value = String(ytllFontSize(settings, state?.playerHeight))
  const list = state?.belowOnly && settings.list === "inside" ? "left" : settings.list
  for (const button of document.querySelectorAll<HTMLButtonElement>("[data-list]")) {
    button.hidden = Boolean(state?.belowOnly && button.dataset.list === "inside")
    button.setAttribute("aria-pressed", String(button.dataset.list === list && !settings.listFolded))
  }
}

async function save(values: Partial<MenuSettings>) {
  settings = await ytllSave(values)
  show()
}

$("on").onchange = () => save({ on: $("on").checked, folded: false })
$("placement").onchange = () => save({ placement: $("placement").value })
$("count").onchange = () => {
  const [count, advance = settings.advance] = $("count").value.split("-")
  save({ count: Number(count), advance })
}
$("auto-size").onchange = () => save({ fontSize: $("auto-size").checked ? 0 : Number($("font-size").value), size: 100 })
$("font-size").onchange = () => {
  if ($("font-size").reportValidity()) save({ fontSize: $("font-size").valueAsNumber })
  else $("font-size").value = String(ytllFontSize(settings, state?.playerHeight))
}

// Return to the live plan view without leaving old balances in duplicate tabs.
$("usage").onclick = async (event) => {
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  const url = $("usage").href
  const tabs = await chrome.tabs.query({ currentWindow: true, url: "http://127.0.0.1/*" })
  const open = tabs.find((item) => item.url === url)
  if (!open) return chrome.tabs.create({ url })
  if (open.id === undefined) return
  await chrome.tabs.reload(open.id)
  await chrome.tabs.update(open.id, { active: true })
}

for (const button of document.querySelectorAll<HTMLButtonElement>("[data-page]")) {
  button.onclick = () => chrome.tabs.create({ url: `popup.html?tab=${tab.id}#${button.dataset.page}` })
}
for (const button of document.querySelectorAll<HTMLButtonElement>("[data-list]")) {
  button.onclick = () => {
    chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => {})
    save({ list: button.getAttribute("aria-pressed") === "true" ? "none" : button.dataset.list ?? "none", listFolded: false })
  }
}
$("open-side").onclick = async () => {
  try {
    if ($("open-side").getAttribute("aria-pressed") === "true" && chrome.sidePanel.close) {
      await chrome.sidePanel.close({ tabId: tab.id })
      return refresh()
    }
    await chrome.sidePanel.open({ tabId: tab.id })
    await save({ list: "none" })
    window.close()
  } catch (error) {
    say(error instanceof Error ? error.message : String(error), true)
  }
}
$("open-tab").onclick = async () => {
  chrome.sidePanel.close?.({ tabId: tab.id }).catch(() => {})
  await save({ list: "none" })
  const open = await panelTab()
  if (open) await chrome.tabs.update(open.tabId, { active: true })
  else await chrome.tabs.create({ url: `panel.html?tab=${tab.id}` })
}

const worker = (
  type: "capture-state" | "capture-start" | "capture-stop" | "sync",
  values?: { streamId: string, videoId: string, useApi: boolean },
): Promise<CaptureResponse> => chrome.runtime.sendMessage({ to: "worker", type, tabId: tab.id, ...values })

$("recognition").ontoggle = () => {
  if (!$("recognition").open || !state?.videoId) return
  if (!$("result").classList.contains("error")) say("")
  const request: RecognitionApi = async (path, patch) => {
    try {
      return await ytllApi(path, patch)
    } catch (error) {
      checkConnection?.()
      throw error
    }
  }
  YtllRecognition.edit($("recognition-edit"), state.videoId, request, (video, result) => {
    savedRevision = video.rev ?? 0
    $("current-recognition").textContent = YtllRecognition.summary(video)
    $("recognition").open = false
    $("recognition-edit").replaceChildren()
    $("recognition").querySelector("summary")?.focus()
    say(result)
  })
}

async function panelTab() {
  const url = chrome.runtime.getURL(`panel.html?tab=${tab.id}`)
  const tabs = await chrome.runtime.getContexts({ contextTypes: ["TAB"], documentUrls: [url] })
  return tabs[0]
}

async function refresh() {
  const [current, capture, panel, other, layout] = await Promise.all([
    chrome.tabs.sendMessage<unknown, PlayingTab>(tab.id, { to: "content", type: "state" }).catch(() => null),
    worker("capture-state"),
    chrome.runtime.getContexts({ contextTypes: ["SIDE_PANEL"], windowIds: [tab.windowId] }),
    panelTab(),
    chrome.sidePanel.getLayout?.().catch(() => null),
  ])
  if (busy) return
  if (state?.videoId !== current?.videoId || capturing !== Boolean(capture?.value)) {
    say("")
    override = undefined
  }
  if (state?.videoId !== current?.videoId) {
    savedRevision = 0
    $("recognition").open = false
    $("recognition-edit").replaceChildren()
  }
  state = current
  $("recognition").hidden = !state?.hasVideo
  // The tab polls independently and may still report the settings from before a save.
  if (!$("recognition").open && (state?.status?.rev ?? 0) >= savedRevision) {
    $("current-recognition").textContent = YtllRecognition.summary(state?.status)
  }
  capturing = Boolean(capture?.value)
  $("audio").hidden = !capturing && !ytllNeedsAudio(state)
  showApiChoice()
  $("locations").hidden = $("video-actions").hidden = !state?.hasVideo
  $("open-side").setAttribute("aria-pressed", String(panel.length > 0))
  $("open-tab").textContent = other ? "別タブへ移動" : "別タブ"
  const side = layout?.side
  const bothLeft = side === "left" && !state?.listBelow
  document.querySelector('[data-list="left"]')!.textContent =
    state?.listBelow ? "動画の下" : bothLeft ? "左サイドバー（動画）" : "左サイドバー"
  $("open-side").textContent = side === "left" ? (bothLeft ? "左サイドバー（ブラウザ）" : "左サイドバー")
    : side === "right" ? "右サイドバー" : "ブラウザのサイドバー"
  const apiError = state?.status?.messages?.speech_api
  if (capturing) $("recording").textContent = capture?.useApi && !apiError
    ? "OpenAI API で音声取り込み中" : "このPCで音声取り込み中"
  $("recording").classList.toggle("active", capturing)
  if (capturing) $("api-live").hidden = !capture?.useApi || Boolean(apiError)
  $("capture").className = capturing ? "btn btn-primary" : "btn btn-outline-secondary"
  const messages = [capture?.status, ...Object.values(state?.status?.messages ?? {})].filter(Boolean)
  $("progress").hidden = !messages.length
  $("status").textContent = messages.join("　")
  if (capturing && apiError) say(apiError, true)
  else if (capturing && capture?.problem && capture.status) say(capture.status, true)
  else if (state?.offline && $("server-help").hidden) {
    const notice = "動画の字幕は自動で再接続します。最大15秒ほどお待ちください。"
    if ($("result").hidden || $("result").classList.contains("error")) say(notice, true)
    else {
      $("progress").hidden = false
      $("status").textContent = [notice, ...messages].join("　")
    }
  }
  else if (state?.status?.messages?.ai) say(state.status.messages.ai, true)
  else if (!state && tab.url?.startsWith("https://www.youtube.com/")) say("ページを再読み込みしてください。")
  else if ($("result").classList.contains("error") && !failure) say("")
  show()
}

function showApiChoice() {
  if (busy) return
  const disconnected = !serverReady || Boolean(state?.offline)
  const choose = !disconnected && apiAvailable && !capturing && !$("audio").hidden
  $("audio-settings").hidden = capturing
  $("api-setup").hidden = disconnected || apiAvailable || capturing || $("audio").hidden
  if ($("api-setup").hidden) $("api-setup").open = false
  $("use-api").hidden = !choose
  $("capture").disabled = !capturing && disconnected
  $("api-choice").disabled = !choose
  $("api-choice").value = choose ? override ?? defaultProvider : "local"
  $("recording").hidden = choose
  if (capturing) {
    $("capture").textContent = "取り込みを停止"
    return
  }
  const remote = $("api-choice").value === "openai"
  $("capture").textContent = remote ? "OpenAI に送信して開始" : "このPCで開始"
  $("api-live").hidden = !remote
  $("recording").textContent = disconnected ? "字幕の接続待ち" : "このPC（Whisper）"
}

$("api-choice").onchange = () => {
  override = $("api-choice").value === "openai" ? "openai" : "local"
  showApiChoice()
}

let failure = false
let checkConnection: (() => Promise<void>) | undefined
$("capture").onclick = async () => {
  failure = false
  say("")
  busy = true
  $("capture").disabled = $("api-choice").disabled = true
  const stopping = capturing
  let starting = !capturing
  try {
    const videoId = state?.videoId ?? ""
    if (!capturing && !videoId) return
    const useApi = !$("use-api").hidden && $("api-choice").value === "openai"
    $("capture").textContent = capturing ? "停止中…" : useApi ? "OpenAI への送信を準備中…" : "準備中…"
    const streamId = capturing ? "" : await chrome.tabCapture.getMediaStreamId({ targetTabId: tab.id })
    starting = false
    const result = capturing ? await worker("capture-stop") : await worker("capture-start", {
      streamId, videoId, useApi,
    })
    if (result.error) throw new Error(result.error)
    say("")
  } catch (error) {
    failure = true
    override = "local"
    say(starting ? "取り込みを開始できませんでした。音声は送信していません。動画のタブで拡張メニューを開き直してください。"
      : error instanceof Error ? error.message : String(error), true)
  } finally {
    busy = false
    await refresh()
    if (stopping && !failure && !capturing) say("音声の取り込みを停止しました。")
  }
}

;(async () => {
  const [active] = await chrome.tabs.query({ active: true, currentWindow: true })
  if (!active || active.id === undefined) return
  tab = { ...active, id: active.id }
  settings = ytllSettings((await chrome.storage.local.get("settings")).settings)
  YtllTheme.set(settings.theme)
  show()
  await refresh()
  setInterval(refresh, 2000)
  worker("sync").catch(() => {})
  checkConnection = ytllWatchServer(() => ytllApi("/api/ping"), (result) => {
    $("method").hidden = $("translation").hidden = !result
    serverReady = Boolean(result)
    apiAvailable = Boolean(result?.speech_api)
    defaultProvider = result?.settings.capture_provider === "openai" ? "openai" : "local"
    showApiChoice()
    if (!result) return
    $("api-price").textContent = `音声1時間あたり約${result.speech_hour_usd}米ドル。`
    const { settings: server, translation_check: last, ai: available } = result
    YtllTheme.set(server.theme)
    const names = { claude: "Claude Code", codex: "Codex", hermes: "Hermes", muse: "Muse Code", local: "端末内翻訳", auto: "自動切り替え" }
    const date = last && new Date(last.at * 1000).toLocaleString("ja-JP", {month:"numeric",day:"numeric",hour:"numeric",minute:"2-digit"})
    const unsupported = server.ai === "local" && state?.status?.lang && (state.status.lang.split("-")[0] !== "en" || state.status.target !== "ja")
    $("method").textContent = server.ai === "off" ? "新しい字幕の翻訳はオフ"
      : unsupported ? "端末内翻訳はこの動画に未対応"
      : !available.length ? names[server.ai] + (server.ai === "local" ? "　モデルが必要です" : "　利用できません。設定を確認してください")
      : names[server.ai] + "　" + (last ? (server.ai === "auto" ? names[last.provider] + " " : "") + date + " 試訳成功" : "試訳は未確認")
  })
})()
