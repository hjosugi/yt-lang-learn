"use strict"
  // Draws two-language subtitles over the YouTube player and reports playback to the local server.
;(() => {
  const REPORT_MS = 5000
  let settings = { ...YTLL_DEFAULTS }
  let videoId = null
  let rev = null
  let captionRange = null
  let captionKey = null
  let total = 0
  let cues = []
  let groups = []
  let live = false
  let status = {}
  let video = null
  let ui = null
  let watched = 0
  let viewing = null
  let replay = null
  let lastClip = null
  let activeAt = 0
  let lastProgress = 0
  let advancing = false
  let lastTick = 0
  let lastPos = 0
  let lastReport = 0
  let reporting = false
  let recording = false
  let shown = ""
  let offline = false
  let wordClock = null
  let notice = { text: "", until: 0 }

  const alive = () => {
    try {
      return Boolean(chrome.runtime?.id)
    } catch {
      return false
    }
  }

  function currentId() {
    if (location.pathname === "/watch") {
      const id = new URLSearchParams(location.search).get("v")
      return id && /^[\w-]{11}$/.test(id) ? id : null
    }
    return location.pathname.match(/^\/(?:live|shorts)\/([\w-]{11})/)?.[1] ?? null
  }

  function player() {
    if (location.pathname.startsWith("/shorts/")) {
      const reel = document.querySelector("ytd-reel-video-renderer[is-active] .html5-video-player")
      if (reel) return reel
    }
    return document.getElementById("movie_player") ?? document.querySelector(".html5-video-player")
  }
  // A pending seek before loadedmetadata can read either 0 or the future seek
  // position. Range checks and /watch must agree, even while a player reloads.
  const position = () => (video?.readyState >= 1 ? Math.floor(video.currentTime * 1000) : lastPos)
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
    .cue.past { background: rgba(8, 8, 8, .85); color: #e6e6e6; }
    .target { color: #ffe08a; }
    .timed-word.speaking { color:#fff; background:#bf0025; border-radius:.16em; box-shadow:0 0 0 .06em #bf0025; }
    .timed-word { cursor:pointer; }
    .timed-word:hover, .timed-word.speaking { text-decoration:underline; text-underline-offset:.12em; }
    .cue.past .source { opacity:.88; }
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
      stack.addEventListener(type, (event) => event.stopPropagation())
    }
    stack.addEventListener("click", (event) => {
      const word = event.target.closest(".timed-word")
      if (!word || (shadow.getSelection?.() || getSelection())?.toString().trim()) return
      seek(Number(word.dataset.start) - 80, true)
    })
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
    return groups.slice(Math.max(0, index - settings.count + 1), index + 1).filter((c) => ms - c.end < 25000)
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
    ui.message.hidden = !(notice.text && now < notice.until)
    if (!ui.message.hidden && ui.message.textContent !== notice.text) ui.message.textContent = notice.text
    const active = settings.on && video && !inAd() && !replay ? visibleCues(video.currentTime * 1000) : []
    // Keep YouTube's own captions when we have no line to offer, including while offline.
    if ((active.length || replay) && !nativeCaptions.isConnected) document.head.append(nativeCaptions)
    if (!active.length && !replay && nativeCaptions.isConnected) nativeCaptions.remove()
    const height = ui.root.clientHeight || 360
    // Grouping and settings invalidate 'shown'. A time tick only moves the active word.
    const key = [active.at(-1)?.start, active.length, height, ui.root.clientWidth].join("|")
    ui.stack.classList.toggle("paused", Boolean(video?.paused))
    if (key === shown) {
      if (video) wordClock?.(video.currentTime * 1000)
      return
    }
    wordClock = null
    shown = key
    ui.stack.style.bottom = `${settings.bottom}%`
    ui.stack.style.maxHeight = ""
    ui.stack.style.overflowY = ""
    ui.stack.style.fontSize = `${Math.max(12, (height * 0.042 * settings.size) / 100).toFixed(1)}px`
    ui.stack.replaceChildren(
      ...active.map((cue, index) => {
        const box = document.createElement("div")
        box.className = index < active.length - 1 ? "cue past" : "cue"
        const parts = []
        // Without a translation the original is better than an empty screen.
        if (settings.show !== "target" || !cue.tr) {
          const source = line(cue.text, "source", status.lang)
          source.cue = cue
          if (settings.highlight && index === active.length - 1 && cue.words?.length) {
            wordClock = YtllTime.paint(source, cue.text, cue.words)
            wordClock(video.currentTime * 1000)
          }
          parts.push(source)
        }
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
    // Keep the current utterance readable at both high zoom and high placement.
    // Move the stack down or omit old lines before making the current one scrollable.
    if (active.length) {
      const room = height * 0.95
      while (ui.stack.children.length > 1 && ui.stack.offsetHeight > room) {
        ui.stack.firstElementChild.remove()
      }
      if (ui.stack.offsetHeight > room) {
        ui.stack.style.maxHeight = room + "px"
        ui.stack.style.overflowY = "auto"
      }
      const available = height - ui.stack.offsetHeight - height * 0.02
      ui.stack.style.bottom = Math.min((height * settings.bottom) / 100, Math.max(0, available)) + "px"
    }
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

  function cumulative() {
    if (!viewing || viewing.reported === lastProgress) return {}
    viewing.reported = lastProgress
    return {
      session: viewing.id,
      seq: ++viewing.seq,
      started: viewing.started,
      at: viewing.at,
      first: viewing.first,
      pos: lastPos,
      total: Math.round(watched),
      spans: viewing.spans,
    }
  }

  async function report() {
    if (reporting || !videoId || !video || inAd()) return
    reporting = true
    lastReport = Date.now()
    const id = videoId
    const sessionAtRequest = viewing
    try {
      const pos = position()
      const body = { pos, ...details(), ...cumulative() }
      if (viewing) viewing.metadata = { title: body.title, channel: body.channel, duration: body.duration }
      const path = `/api/videos/${id}/watch?near=${pos}${rev === null ? "" : `&rev=${rev}`}`
      const state = await ytllApi(path, body)
      if (id !== videoId) return
      offline = false
      rev = state.rev
      live = state.video.live === "is_live"
      const before = Object.values(status.messages ?? {}).join()
      status = {
        media: state.media,
        lang: state.video.lang,
        target: state.target,
        source: state.video.source,
        messages: state.status,
      }
      if (!state.media) lastClip = null
      if (state.cues) {
        captionRange = state.window ?? null
        captionKey = [id, state.rev, state.target, ...(captionRange ?? [])].join("/")
        total = state.total ?? state.cues.length
        cues = state.cues
        regroup()
      }
      const news = Object.values(state.status)
      if (!cues.length && news.length && news.join() !== before) say(news.at(-1))
    } catch (error) {
      if (id !== videoId) return
      if (viewing && viewing === sessionAtRequest) viewing.reported = -1
      if (!offline) say(error.message, 8)
      offline = true
    } finally {
      reporting = false
    }
  }

  /** Leaving a video: hand in the seconds since the last report. */
  function flush() {
    if (!videoId || !viewing || !alive()) return
    const body = { ...viewing.metadata, ...cumulative() }
    if (body.session) ytllApi(`/api/videos/${videoId}/watch?ack=1`, body).catch(() => {})
  }

  function regroup() {
    groups = ytllGroup(cues, settings.length)
    shown = ""
  }

  // ---- phrases, moving between subtitles ----------------------------------------------------

  async function savePhrase() {
    if (!video) return
    const selection = ui?.root.shadowRoot.getSelection?.() || getSelection()
    const selected = selection?.isCollapsed ? null : selection?.anchorNode?.parentElement?.closest(".source")
    const source = ui?.stack.contains(selected) && selected?.contains(selection?.focusNode) ? selected : null
    const cue = source?.cue || groups[ytllIndexAt(groups, video.currentTime * 1000)]
    if (!cue) return say("保存できる字幕がまだありません")
    const phrase = ytllPhrase(videoId, cue, source, selection)
    try {
      const saved = await ytllApi("/api/phrases", phrase)
      say(saved.new ? `「${phrase.text}」を保存しました` : "このフレーズは保存済みです")
    } catch (error) {
      say(error.message)
    }
  }

  function seek(ms, play) {
    if (!video || inAd() || !Number.isFinite(ms)) return
    const seconds = Math.max(0, ms / 1000)
    if (live && (!video.seekable.length || seconds < video.seekable.start(0))) {
      say("この配信はここまで巻き戻せません。")
      return
    }
    endReplay(false)
    video.currentTime = seconds
    if (play) video.play().catch(() => say("動画の再生ボタンを押してください。"))
  }

  function step(direction) {
    if (!video || !groups.length) return
    const ms = video.currentTime * 1000
    const index = ytllIndexAt(groups, ms)
    // "Back" repeats the current subtitle first, and goes further back when pressed again.
    const back = index >= 0 && ms - groups[index].start > 1200 ? index : index - 1
    const goal = groups[direction > 0 ? index + 1 : Math.max(0, back)]
    if (goal) seek(goal.start, false)
  }

  async function markMiss() {
    if (!videoId || !video || inAd()) return
    const pos = Math.round(video.currentTime * 1000)
    try {
      const result = await ytllApi(`/api/videos/${videoId}/miss`, { pos })
      say(
        ytllClock(pos) +
          (result.queued ? "　復習用に端末へ一時保存しました" : "　聞き逃しを復習に追加しました"),
      )
    } catch (error) {
      say(error.message)
    }
  }

  function endReplay(pause) {
    if (!replay) return
    const current = replay
    replay = null
    if (current.audio) {
      current.audio.onended = current.audio.onerror = null
      current.audio.pause()
      current.audio.removeAttribute("src")
    }
    if (pause) current.video.pause()
    if (!current.local && current.video.playbackRate === current.rate)
      current.video.playbackRate = current.original
    if (pause) say("聞き直し終了", 1.5)
  }

  function buffered(video, start, end) {
    const ranges = video.buffered
    for (let i = 0; i < ranges.length; i++) {
      if (ranges.start(i) <= start && ranges.end(i) >= end) return true
    }
    return false
  }

  function replayVideo(active) {
    if (replay !== active) return
    active.local = false
    active.progress = performance.now()
    active.video.currentTime = active.start
    active.video.playbackRate = active.rate
    active.video.play().catch(() => {
      if (replay === active) {
        endReplay(false)
        say("再生できません。動画の再生ボタンを押してください。")
      }
    })
  }

  // Repeating a paused line should not restart ffmpeg on every keypress.
  // Hold one short clip, including its in-flight request, only in this tab.
  function savedAudio(start, end) {
    const key = [videoId, start, end].join("/")
    if (lastClip?.key === key) return lastClip.data
    const data = ytllApi("/api/videos/" + videoId + "/clip", { start, end })
    lastClip = { key, data, until: performance.now() + 60000 }
    data.catch(() => {
      if (lastClip?.data === data) lastClip = null
    })
    return data
  }

  // On a newly opened timestamp, the preceding second may be missing from YouTube's buffer.
  // Also preserve the exact paused position for a learner who stopped to listen again.
  async function replayLocal(active) {
    const { video, start, end, rate } = active
    active.local = true
    active.hold = video.currentTime
    video.pause()
    say("保存した音声を準備中…", 3)
    try {
      const data = await savedAudio(Math.round(start * 1000), Math.round(end * 1000))
      if (replay !== active) return
      if (!video.paused || Math.abs(video.currentTime - active.hold) > 0.25 || inAd()) return endReplay(false)
      const audio = (active.audio = new Audio())
      audio.src = data
      audio.defaultPlaybackRate = audio.playbackRate = rate
      audio.volume = video.volume
      audio.muted = video.muted
      audio.onended = () => {
        if (replay === active) endReplay(true)
      }
      audio.onerror = () => {
        if (replay === active) {
          lastClip = null
          endReplay(false)
          say("保存した音声を再生できません。")
        }
      }
      await audio.play()
      if (replay === active) say("保存した音声　" + rate + "×", 1.5)
    } catch {
      if (replay !== active) return
      if (active.audio) {
        active.audio.onended = active.audio.onerror = null
        active.audio.pause()
        active.audio = null
      }
      replayVideo(active)
    }
  }

  function listenAgain(rate) {
    if (!video || inAd()) return
    endReplay(false)
    const ms = video.currentTime * 1000
    const cue = cues[ytllIndexAt(cues, Math.max(0, ms - 900))]
    const close = cue && ms < cue.end + 3500
    const start = Math.max(0, (close ? cue.start - 550 : ms - 6000) / 1000)
    const end = (close ? cue.end : ms) / 1000
    if (live && (!video.seekable.length || start < video.seekable.start(0))) {
      say("この配信は巻き戻せません。Alt + M で聞き逃しを残せます。")
      return
    }
    if (end <= start) return
    const active = { video, start, end, original: video.playbackRate, rate, progress: performance.now() }
    replay = active
    if (
      status.media &&
      !offline &&
      !live &&
      !recording &&
      end - start <= 30 &&
      (video.paused || !buffered(video, start, end))
    )
      replayLocal(active)
    else replayVideo(active)
    draw()
  }

  function updateReplay(now) {
    if (!replay) return
    if (video !== replay.video || inAd()) return endReplay(false)
    if (replay.local) {
      if (!video.paused || Math.abs(video.currentTime - replay.hold) > 0.25) return endReplay(false)
      if (replay.audio) {
        replay.audio.volume = video.volume
        replay.audio.muted = video.muted
        if (!replay.audio.paused && replay.audio.readyState >= 3) replay.progress = now
      }
    } else {
      if (!video.seeking && (video.paused || video.currentTime >= replay.end - 0.1)) return endReplay(true)
      if (playing()) replay.progress = now
    }
    if (now - replay.progress > 10000) {
      endReplay(true)
      say("読み込みが止まりました。動画の再生ボタンで続けられます。")
    }
  }

  function onKey(event) {
    if (!videoId || event.repeat || event.ctrlKey || event.metaKey || !event.altKey || event.shiftKey) return
    const at = event.composedPath()[0]
    if (at?.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(at?.tagName ?? "")) return
    if (event.code === "KeyM") markMiss()
    else if (event.code === "KeyR") listenAgain(0.8)
    else if (event.code === "Comma") step(-1)
    else if (event.code === "Period") step(1)
    else return
    event.preventDefault()
    event.stopPropagation()
  }

  // ---- running --------------------------------------------------------------------------------

  function reset(id) {
    endReplay(false)
    nativeCaptions.remove()
    viewing = null
    activeAt = lastProgress = 0
    advancing = false
    lastTick = 0
    videoId = id
    rev = null
    captionKey = null
    lastClip = null
    captionRange = null
    total = 0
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
      if (videoId && recording) {
        recording = false
        chrome.runtime.sendMessage({ to: "worker", type: "capture-stop" }).catch(() => {})
      }
      flush()
      reset(id)
    }
    if (!id) {
      ui?.root.remove()
      ui = null
      return
    }
    video = player()?.querySelector("video") ?? null
    if (!mount() || !video) {
      endReplay(false)
      nativeCaptions.remove()
      return
    }
    const now = performance.now()
    if (lastClip && now >= lastClip.until) lastClip = null
    const moving = playing()
    if (moving) {
      const delta = advancing && lastTick ? Math.min(1000, now - lastTick) : 0
      lastPos = Math.floor(video.currentTime * 1000)
      if (!viewing || now - activeAt > 1800000 || viewing.spans.length >= 4096) {
        if (viewing) flush()
        watched = 0
        lastReport = 0
        viewing = {
          id: crypto.randomUUID(),
          seq: 0,
          started: Math.floor(Date.now() / 1000),
          first: lastPos,
          metadata: details(),
          spans: [],
        }
      }
      watched += delta
      activeAt = now
      viewing.at = Math.floor(Date.now() / 1000)
      lastProgress++
      ytllSpan(viewing.spans, lastPos, delta, video.playbackRate)
    }
    if (!moving && advancing) flush()
    advancing = moving
    lastTick = now
    updateReplay(now)
    if (recording) {
      const state = {
        t: video.currentTime * 1000,
        wall: Date.now(),
        rate: video.playbackRate,
        playing: playing(),
      }
      chrome.runtime.sendMessage({ to: "recorder", type: "player", videoId, player: state }).catch(() => {})
    }
    // Watched time is recorded even while subtitles are hidden: the history is about videos.
    const wait = offline ? 15000 : recording ? 1000 : live || !cues.length ? 2000 : REPORT_MS
    const pos = position()
    const moved = captionRange && (pos < captionRange[0] || pos >= captionRange[1])
    if (moved || (captionRange && pos > captionRange[1] - 25000)) {
      rev = null
      if (moved && !offline && !reporting && !inAd()) report()
    }
    if (Date.now() - lastReport >= wait) report()
    draw()
  }

  function onMessage(message, _sender, reply) {
    if (message.to !== "content") return false
    if (message.type === "playhead") {
      reply({ videoId, ms: position() })
      return false
    }
    if (message.type === "state") {
      // Share the overlay's current window with the panel. Never send a
      // transcript to popup/status polls or resend an unchanged window.
      const sendCues = message.panel && captionKey && message.known !== captionKey
      reply({
        videoId,
        status,
        live,
        recording,
        offline,
        count: total,
        title: videoId ? details().title : "",
        ms: position(),
        ...(sendCues ? { captionKey, cues } : {}),
      })
    } else if (message.type === "miss") {
      markMiss()
      reply({ ok: true })
    } else if (message.type === "replay") {
      listenAgain(message.slow ? 0.8 : 1)
      reply({ ok: true })
    } else if (message.type === "recording") {
      recording = message.on
    } else if (message.type === "seek" && video) {
      seek(message.ms, message.play)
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

  const wordTimer = setInterval(() => {
    if (wordClock && video && !document.hidden && !video.paused) wordClock(video.currentTime * 1000)
  }, 40)
  const timer = setInterval(tick, 125)

  function stop() {
    clearInterval(timer)
    clearInterval(wordTimer)
    endReplay(false)
    lastClip = null
    document.removeEventListener("keydown", onKey, true)
    removeEventListener("pagehide", flush)
    nativeCaptions.remove()
    ui?.root.remove()
  }

  chrome.runtime.onMessage.addListener(onMessage)
  chrome.storage.onChanged.addListener(onStorage)
  document.addEventListener("keydown", onKey, true)
  addEventListener("pagehide", flush)
  chrome.storage.local.get("settings").then((saved) => {
    settings = { ...YTLL_DEFAULTS, ...saved.settings }
    tick()
  })
  // A reload of the page does not stop a recording that is already running.
  chrome.runtime.sendMessage({ to: "worker", type: "capture-state" }).then(
    (answer) => (recording = Boolean(answer?.value)),
    () => {},
  )
})()
