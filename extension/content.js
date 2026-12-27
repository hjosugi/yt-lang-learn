"use strict"
// Draws two-language subtitles over the YouTube player and reports playback to the local server.
;(() => {
  const REPORT_MS = 5000
  let settings = { ...YTLL_DEFAULTS }
  let videoId = null
  let rev = null
  let cues = []
  let groups = []
  let live = false
  let status = {}
  let video = null
  let ui = null
  let watched = 0
  let lastTick = 0
  let lastPos = 0
  let lastReport = 0
  let reporting = false
  let recording = false
  let shown = ""
  let offline = false
  let notice = { text: "", until: 0 }

  const alive = () => {
    try {
      return Boolean(chrome.runtime?.id)
    } catch {
      return false
    }
  }

  function currentId() {
    if (location.pathname === "/watch") return new URLSearchParams(location.search).get("v")
    return location.pathname.match(/^\/(?:live|shorts)\/([\w-]{11})/)?.[1] ?? null
  }

  const player = () => document.querySelector("#movie_player") ?? document.querySelector(".html5-video-player")
  const inAd = () => Boolean(player()?.classList.contains("ad-showing"))
  /** Really moving: neither paused, nor waiting for data, nor showing an advertisement. */
  const playing = () => Boolean(video && !video.paused && !video.seeking && video.readyState >= 3 && !inAd())

  // ---- drawing ------------------------------------------------------------------------

  const CSS = `
    :host { position: absolute; inset: 0; z-index: 40; pointer-events: none; }
    .stack { position: absolute; left: 50%; transform: translateX(-50%); width: max-content; max-width: 88%;
      display: grid; gap: .35em; text-align: center; font-family: "YouTube Noto", Roboto, "Noto Sans CJK JP", sans-serif;
      line-height: 1.4; color: #fff; }
    .cue { pointer-events: auto; padding: .15em .6em .2em; background: rgba(8, 8, 8, .78); border-radius: 4px;
      user-select: text; cursor: text; overflow-wrap: anywhere; text-wrap: balance; word-break: auto-phrase; }
    .cue.past { opacity: .72; }
    .target { color: #ffe08a; }
    .target.veiled { visibility: hidden; }
    .stack.paused .target.veiled, .cue:hover .target.veiled { visibility: visible; }
    .notice { position: absolute; top: 12px; left: 12px; max-width: 70%; padding: 6px 12px; border-radius: 4px;
      background: rgba(8, 8, 8, .86); color: #fff; font: 14px/1.6 Roboto, "Noto Sans CJK JP", sans-serif; }
    [hidden] { display: none; }`

  function mount() {
    const host = player()
    if (!host) return false
    if (ui?.root.parentElement === host) return true
    ui?.root.remove()
    const root = document.createElement("div")
    root.id = "ytll-overlay"
    const shadow = root.attachShadow({ mode: "open" })
    const style = document.createElement("style")
    style.textContent = CSS
    const stack = document.createElement("div")
    stack.className = "stack"
    const message = document.createElement("div")
    message.className = "notice"
    message.setAttribute("role", "status")
    message.hidden = true
    shadow.append(style, stack, message)
    // Selecting text in a subtitle must not pause the video or trigger YouTube's shortcuts.
    for (const type of ["click", "dblclick", "mousedown", "pointerdown"]) {
      stack.addEventListener(type, event => event.stopPropagation())
    }
    host.append(root)
    ui = { root, stack, message }
    shown = ""
    return true
  }

  const nativeCaptions = document.createElement("style")
  nativeCaptions.textContent = "#movie_player .ytp-caption-window-container { display: none !important; }"

  function visibleCues(ms) {
    const index = ytllIndexAt(groups, ms)
    if (index < 0) return []
    const last = groups[index]
    // Sound is turned into text after it was heard, so live subtitles arrive late and stay longer.
    const linger = live || recording ? Math.max(12, settings.linger) : settings.linger
    const next = groups[index + 1]
    const until = Math.min(last.end + linger * 1000, next && !(live || recording) ? next.start : Infinity)
    if (ms > Math.max(last.end, until)) return []
    return groups.slice(Math.max(0, index - settings.count + 1), index + 1).filter(c => ms - c.end < 25000)
  }

  function line(text, kind, lang) {
    const element = document.createElement("div")
    element.className = kind
    element.textContent = text
    if (lang) element.lang = lang
    return element
  }

  function draw() {
    if (!ui) return
    const now = Date.now()
    ui.message.hidden = !(settings.on && notice.text && now < notice.until)
    if (!ui.message.hidden && ui.message.textContent !== notice.text) ui.message.textContent = notice.text
    const active = settings.on && video && !inAd() ? visibleCues(video.currentTime * 1000) : []
    const height = ui.root.clientHeight || 360
    const key = JSON.stringify([active, settings, height])
    ui.stack.classList.toggle("paused", Boolean(video?.paused))
    if (key === shown) return
    shown = key
    ui.stack.style.bottom = `${settings.bottom}%`
    ui.stack.style.fontSize = `${Math.max(12, (height * 0.042 * settings.size) / 100).toFixed(1)}px`
    ui.stack.replaceChildren(
      ...active.map((cue, index) => {
        const box = document.createElement("div")
        box.className = index < active.length - 1 ? "cue past" : "cue"
        const parts = []
        // Without a translation the original is better than an empty screen.
        if (settings.show !== "target" || !cue.tr) parts.push(line(cue.text, "source", status.lang))
        if (settings.show !== "source" && cue.tr) {
          const target = line(cue.tr, "target", status.target)
          if (settings.hideTarget && settings.show === "both") target.classList.add("veiled")
          parts.push(target)
        }
        if (settings.order === "target") parts.reverse()
        box.append(...parts)
        return box
      }),
    )
  }

  function say(text, seconds = 4) {
    notice = { text, until: Date.now() + seconds * 1000 }
  }

  // ---- talking to the server ------------------------------------------------------------

  function details() {
    const meta = document.querySelector("ytd-watch-metadata h1, #title h1")
    const owner = document.querySelector("ytd-watch-metadata ytd-channel-name a, #owner ytd-channel-name a")
    const length = video?.duration
    return {
      title: meta?.textContent.trim() || document.title.replace(/^\(\d+\)\s*/, "").replace(/ - YouTube$/, ""),
      channel: owner?.textContent.trim() ?? "",
      duration: !live && Number.isFinite(length) ? Math.floor(length) : 0,
    }
  }

  async function report() {
    if (reporting || !videoId || !video || inAd()) return
    reporting = true
    lastReport = Date.now()
    const id = videoId
    const sent = watched
    watched = 0
    try {
      // While YouTube reloads the player its time reads 0, which is not where the viewer is.
      const pos = video.readyState >= 1 ? Math.floor(video.currentTime * 1000) : lastPos
      const body = { pos, watched: Math.round(sent), playing: playing(), ...details() }
      const path = `/api/videos/${id}/watch${rev === null ? "" : `?rev=${rev}`}`
      const state = await ytllApi(path, body)
      if (id !== videoId) return
      offline = false
      rev = state.rev
      live = state.video.live === "is_live"
      const before = Object.values(status.messages ?? {}).join()
      status = { lang: state.video.lang, target: state.target, source: state.video.source, messages: state.status }
      if (state.cues) {
        cues = state.cues
        regroup()
      }
      const news = Object.values(state.status)
      if (!cues.length && news.length && news.join() !== before) say(news.at(-1))
    } catch (error) {
      watched += sent
      if (!offline) say(error.message, 8)
      offline = true
    } finally {
      reporting = false
    }
  }

  /** Leaving a video: hand in the seconds since the last report. */
  function flush() {
    if (!videoId || watched < 500 || !alive()) return
    const body = { pos: lastPos, watched: Math.round(watched) }
    watched = 0
    ytllApi(`/api/videos/${videoId}/watch`, body).catch(() => {})
  }

  function regroup() {
    groups = ytllGroup(cues, settings.length)
    shown = ""
  }

  // ---- phrases, moving between subtitles ----------------------------------------------------

  async function savePhrase() {
    if (!video) return
    const cue = groups[ytllIndexAt(groups, video.currentTime * 1000)]
    if (!cue) return say("保存できる字幕がまだありません")
    const picked = ui?.root.shadowRoot.getSelection?.()?.toString().trim() || getSelection()?.toString().trim()
    const part = picked && cue.text.includes(picked) ? picked : cue.text
    try {
      const saved = await ytllApi("/api/phrases", {
        video_id: videoId, start: cue.start, end: cue.end, text: part, tr: cue.tr, context: cue.text,
      })
      say(saved.new ? `フレーズに保存しました: ${part}` : "このフレーズは保存済みです")
    } catch (error) {
      say(error.message)
    }
  }

  function step(direction) {
    if (!video || !groups.length) return
    const ms = video.currentTime * 1000
    const index = ytllIndexAt(groups, ms)
    // "Back" repeats the current subtitle first, and goes further back when pressed again.
    const back = index >= 0 && ms - groups[index].start > 1200 ? index : index - 1
    const goal = groups[direction > 0 ? index + 1 : Math.max(0, back)]
    if (goal) video.currentTime = goal.start / 1000
  }

  function onKey(event) {
    if (!settings.on || !videoId || event.ctrlKey || event.metaKey || !event.altKey || event.shiftKey) return
    const at = event.composedPath()[0]
    if (at?.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at?.tagName ?? "")) return
    if (event.code === "Comma") step(-1)
    else if (event.code === "Period") step(1)
    else return
    event.preventDefault()
    event.stopPropagation()
  }

  // ---- running --------------------------------------------------------------------------------

  function reset(id) {
    videoId = id
    rev = null
    cues = []
    groups = []
    status = {}
    live = false
    watched = 0
    lastPos = 0
    lastReport = 0
    shown = ""
    notice = { text: "", until: 0 }
  }

  function tick() {
    if (!alive()) return stop() // the extension was reloaded: leave the page as it was
    const id = currentId()
    if (id !== videoId) {
      flush()
      reset(id)
    }
    if (!id) {
      ui?.root.remove()
      ui = null
      return
    }
    video = player()?.querySelector("video") ?? null
    if (!mount() || !video) return
    const now = performance.now()
    if (playing()) {
      if (lastTick) watched += Math.min(1000, now - lastTick)
      lastPos = Math.floor(video.currentTime * 1000)
    }
    lastTick = now
    if (settings.on && !nativeCaptions.isConnected) document.head.append(nativeCaptions)
    if (!settings.on && nativeCaptions.isConnected) nativeCaptions.remove()
    if (recording) {
      const state = { t: video.currentTime * 1000, wall: Date.now(), rate: video.playbackRate, playing: playing() }
      chrome.runtime.sendMessage({ to: "recorder", type: "player", videoId, player: state }).catch(() => {})
    }
    // Watched time is recorded even while subtitles are hidden: the history is about videos.
    const wait = offline ? 15000 : live || recording || !cues.length ? 2000 : REPORT_MS
    if (Date.now() - lastReport >= wait) report()
    draw()
  }

  function onMessage(message, _sender, reply) {
    if (message.to !== "content") return false
    if (message.type === "state") {
      reply({
        videoId, status, live, recording, offline, count: cues.length, title: videoId ? details().title : "",
        ms: video ? video.currentTime * 1000 : 0,
      })
    } else if (message.type === "recording") {
      recording = message.on
    } else if (message.type === "seek" && video) {
      video.currentTime = message.ms / 1000
    } else if (message.type === "toggle-subtitles") {
      chrome.storage.local.set({ settings: { ...settings, on: !settings.on } })
    } else if (message.type === "save-phrase") {
      savePhrase()
    }
    return false
  }

  function onStorage(changes, area) {
    if (area === "local" && changes.settings) {
      settings = { ...YTLL_DEFAULTS, ...changes.settings.newValue }
      regroup()
    }
  }

  const timer = setInterval(tick, 200)

  function stop() {
    clearInterval(timer)
    document.removeEventListener("keydown", onKey, true)
    removeEventListener("pagehide", flush)
    nativeCaptions.remove()
    ui?.root.remove()
  }

  chrome.runtime.onMessage.addListener(onMessage)
  chrome.storage.onChanged.addListener(onStorage)
  document.addEventListener("keydown", onKey, true)
  addEventListener("pagehide", flush)
  chrome.storage.local.get("settings").then(saved => {
    settings = { ...YTLL_DEFAULTS, ...saved.settings }
    tick()
  })
  // A reload of the page does not stop a recording that is already running.
  chrome.runtime.sendMessage({ to: "worker", type: "capture-state" }).then(
    answer => (recording = Boolean(answer?.value)),
    () => {},
  )
})()
