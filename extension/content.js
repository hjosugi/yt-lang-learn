"use strict"
// Draws two-language subtitles over the YouTube player and reports playback to the local server.
;(() => {
  const REPORT_MS = 5000
  let settings = ytllSettings()
  let videoId = null
  let rev = null
  let captionRange = null
  let captionKey = null
  let total = 0
  let cues = []
  let groups = []
  let pageStart = null
  let panelEnabled = null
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
  let lastCheck = 0
  let reportedPos = 0
  let reporting = false
  let recording = false
  let shown = ""
  let offline = false
  let wordClock = null
  let savedPhrases = new Set()
  let listeningMarks = new Set()
  let marksRequest = 0
  let notice = { text: "", until: 0 }
  // Why there are no subtitles. Said in full once, then kept as a small button that opens it again.
  let trouble = ""
  let troubleRetry = false
  let troubleTab = false
  let troubleFinal = false
  let retriedAt = 0
  let toldLost = false
  let told = ""
  let openUntil = 0
  let ready = false // the settings were read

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
    :host { position: absolute; inset: 0; pointer-events: none; font: 14px/1.6 Roboto, "Noto Sans CJK JP", sans-serif; }
    :host(.inline) { position: relative; display: block; }
    ${YtllCaption.CSS}
    .stack { position: absolute; left: 0; visibility: hidden; }
    .stack.placed { visibility: visible; pointer-events: auto; }
    .band { position: absolute; inset: auto 0 0; background: var(--box-solid); }
    .fixed .stack { inset: 0; margin: auto; align-content: safe center; overflow-y: auto; pointer-events: auto; }
    .fixed .tools { position: absolute; right: 0; bottom: var(--band-room); z-index: 1; margin: 0; padding: 0; }
    :host(.inline) .fixed .tools { bottom: 100%; }
    .fixed .stack:hover ~ .tools, .fixed .tools:hover { opacity: 1; }
    .fixed .move, .fixed .fold { display: none; }
    .fixed .stack { width: 100%; }
    .fixed .cue { background: transparent; text-shadow: none; }
    .fixed .cue.past { opacity: 1; }
    .stack .cue.pointed { outline: .1em dashed var(--target); outline-offset: -.1em; }
    .tools { display: flex; gap: 4px; margin-bottom: -.3em; padding-bottom: .3em; pointer-events: auto; opacity: 0; }
    .stack:hover .tools, .tools:focus-within, .stack.moving .tools { opacity: 1; }
    .tool { display: grid; place-items: center; width: 36px; height: 36px; padding: 0; border: 1px solid #8c8c8c;
      border-radius: 6px; background: #0f0f0f; color: #f1f1f1; cursor: pointer; }
    .tools { justify-content: center; max-width: 100%; flex-wrap: wrap; align-items:center; }
    .tools .bookmark, .tools .listen { display:flex; align-items:center; justify-content:center; gap:4px;
      width:auto; min-height:36px; height:auto; padding:4px 8px; font:600 14px/1.4 Roboto, "Noto Sans CJK JP", sans-serif; }
    .compact .tools .bookmark, .compact .tools .listen { padding-inline:4px; }
    .compact .tools .bookmark svg, .compact .tools .listen svg { display:none; }
    .tools .bookmark span, .tools .listen span { min-width: 7em; }
    .bookmark.saved svg { fill:currentColor; }
    .tool:hover { background: #3d3d3d; }
    .tool:focus-visible { outline: 2px solid #ff8a80; outline-offset: 2px; }
    .move { cursor: move; touch-action: none; }
    .unfold { display:flex; align-items:center; gap:4px; position:absolute; width:auto; padding-inline:8px;
      pointer-events:auto; transform:translateX(-50%); font:600 14px/1.4 Roboto,"Noto Sans CJK JP",sans-serif; }
    .notice { position: absolute; top: 12px; left: 12px; max-width: 70%; padding: 6px 12px; border-radius: 4px;
      background: rgb(8 8 8 / .9); color: #fff; display: flex; align-items: flex-start; gap: 8px;
      flex-wrap: wrap; justify-content: flex-end; }
    /* On a small player the words take the whole width and the buttons drop below them. */
    .notice { max-width: min(calc(100% - 24px), max(70%, 24em)); max-height: calc(100% - 24px);
      overflow-y: auto; box-sizing: border-box; }
    .notice > span { flex: 1 1 16em; min-width: 0; }
    .notice:has(.tool:not([hidden])) { pointer-events: auto; }
    .notice .tool { flex: none; width: 28px; height: 28px; pointer-events: auto; }
    .notice .tool.again, .chip { width: auto; height: auto; min-height: 28px; padding: 2px 8px; font: inherit; }
    .chip { position: absolute; top: 12px; left: 12px; pointer-events: auto; }
    [hidden] { display: none !important; }`

  /** Subtitles are moved by their middle and their lower edge, in percent of the player. */
  function movable(handle) {
    const place = (x, bottom) => {
      settings = {
        ...settings,
        x: Math.round(Math.min(98, Math.max(2, x))),
        bottom: Math.round(Math.min(92, Math.max(1, bottom))),
      }
      shown = ""
      draw()
    }
    const keep = () => ytllSave({ x: settings.x, bottom: settings.bottom })
    handle.addEventListener("pointerdown", (event) => {
      if (event.button) return
      event.preventDefault()
      handle.setPointerCapture(event.pointerId)
      const from = { x: settings.x, bottom: settings.bottom, left: event.clientX, top: event.clientY }
      const follow = (next) => {
        const { clientWidth, clientHeight } = ui.root
        place(
          from.x + ((next.clientX - from.left) / clientWidth) * 100,
          from.bottom - ((next.clientY - from.top) / clientHeight) * 100,
        )
      }
      ui.stack.classList.add("moving")
      handle.addEventListener("pointermove", follow)
      handle.addEventListener(
        "lostpointercapture",
        () => {
          handle.removeEventListener("pointermove", follow)
          ui?.stack.classList.remove("moving")
          keep()
        },
        { once: true },
      )
    })
    handle.addEventListener("keydown", (event) => {
      const step = { ArrowLeft: [-2, 0], ArrowRight: [2, 0], ArrowUp: [0, 2], ArrowDown: [0, -2] }[event.key]
      if (!step) return
      event.preventDefault()
      place(settings.x + step[0], settings.bottom + step[1])
      keep()
    })
  }

  function mount() {
    const host = player()
    if (!host) return false
    if (ui?.host === host && ui.root.isConnected) return true
    ui?.root.remove()
    const root = document.createElement("div")
    root.id = "ytll-overlay"
    const shadow = root.attachShadow({ mode: "open" })
    const style = document.createElement("style")
    style.textContent = CSS
    const frame = document.createElement("div")
    const stack = document.createElement("div")
    stack.className = "captions stack"
    const tools = document.createElement("div")
    tools.className = "tools"
    const move = ytllIconButton("ドラッグか矢印キーで字幕を動かす", "move")
    move.className = "tool move"
    const fold = ytllIconButton("字幕をたたむ", "fold")
    fold.className = "tool fold"
    const bookmark = ytllIconButton("フレーズに保存", "bookmark")
    const listen = ytllIconButton("今日の聞き取りに残す（Alt + M）", "listen")
    const label = document.createElement("span")
    label.textContent = "フレーズに保存"
    bookmark.append(label)
    const listenLabel = document.createElement("span")
    listenLabel.textContent = "聞き取りに残す"
    listen.append(listenLabel)
    bookmark.className = "tool bookmark"
    listen.className = "tool listen"
    bookmark.addEventListener("mousedown", (event) => event.preventDefault())
    // Keep the line the viewer pointed at while the clock advances under the buttons.
    const target = () => ui.pointed ?? ui.currentCue
    stack.addEventListener("pointerenter", loadMarks)
    tools.addEventListener("focusin", loadMarks)
    bookmark.addEventListener("click", () => savePhrase(target()))
    listen.addEventListener("click", () => markMiss(target()))
    frame.addEventListener("pointerleave", () => {
      stack.querySelector(".pointed")?.classList.remove("pointed")
      if (ui?.stack === stack) ui.pointed = null
    })
    tools.addEventListener("pointerenter", () => {
      ui.pointed ??= ui.currentCue
    })
    tools.append(bookmark, listen, move, fold)
    const unfold = ytllIconButton("字幕を開く", "subtitles")
    unfold.className = "tool unfold"
    unfold.append("字幕を開く")
    movable(move)
    fold.addEventListener("click", () => ytllSave({ folded: true }))
    unfold.addEventListener("click", () => ytllSave({ folded: false }))
    const message = document.createElement("div")
    message.className = "notice"
    message.setAttribute("role", "status")
    message.hidden = true
    const words = document.createElement("span")
    const again = document.createElement("button")
    again.type = "button"
    again.className = "tool again"
    again.textContent = "もう一度試す"
    again.addEventListener("click", retryCaptions)
    const dismiss = ytllIconButton("案内をたたむ", "close")
    dismiss.className = "tool"
    dismiss.addEventListener("click", () => {
      openUntil = 0
      draw()
      ui.chip.focus()
    })
    message.append(words, again, dismiss)
    const chip = document.createElement("button")
    chip.type = "button"
    chip.className = "tool chip"
    chip.title = "理由と次にすることを表示"
    chip.hidden = true
    chip.addEventListener("click", () => {
      openUntil = Infinity
      notice = { text: "", until: 0 }
      draw()
    })
    const band = document.createElement("div")
    band.className = "band"
    band.hidden = true
    frame.append(band, stack, unfold, message, chip)
    shadow.append(style, frame)
    // Selecting text in a subtitle must not pause the video or trigger YouTube's shortcuts.
    for (const type of ["click", "dblclick", "mousedown", "pointerdown", "keydown"]) {
      frame.addEventListener(type, (event) => event.stopPropagation())
    }
    stack.addEventListener("click", (event) => {
      const word = event.target.closest(".timed-word")
      if (!word || (shadow.getSelection?.() || getSelection())?.toString().trim()) return
      seek(Number(word.dataset.start) - 80, true)
    })
    host.append(root)
    ui = { host, root, frame, stack, tools, unfold, message, words, again, dismiss, chip, band, bookmark, label, listen, listenLabel }
    shown = ""
    return true
  }

  const nativeCaptions = document.createElement("style")
  nativeCaptions.textContent = "#movie_player .ytp-caption-window-container { display: none !important; }"

  // Reserve a strip inside the player, including in fullscreen. YouTube owns
  // the video's inline styles, so removing our rule restores its latest layout.
  const fitVideo = document.createElement("style")
  let fitted = null
  function clearBand() {
    fitted?.removeAttribute("data-ytll-fit")
    fitted = null
    fitVideo.remove()
  }

  function reserveBand(height, fixed, floor, size, inline) {
    const parent = inline || ui.host
    if (ui.root.parentElement !== parent) parent.append(ui.root)
    ui.root.classList.toggle("inline", Boolean(inline))
    ui.root.style.height = inline ? size + "px" : ""
    const bottom = inline ? 0 : floor + 8
    const room = size + bottom
    ui.frame.classList.toggle("fixed", fixed)
    if (fixed) {
      ui.frame.style.setProperty("--band-room", room + "px")
      if (ui.tools.parentNode !== ui.frame) ui.frame.append(ui.tools)
    } else if (ui.tools.parentNode !== ui.stack) ui.stack.prepend(ui.tools)
    ui.band.hidden = !fixed
    if (!fixed) {
      clearBand()
      ui.stack.style.top = ""
      return
    }
    const top = inline ? 0 : height - room
    if (inline) clearBand()
    else {
      if (video !== fitted) {
        clearBand()
        fitted = video
        fitted.setAttribute("data-ytll-fit", "")
      }
      const rule = `video[data-ytll-fit] { width: 100% !important; height: ${top}px !important;
        left: 0 !important; top: 0 !important; object-fit: contain !important; background: black !important; }
        .html5-video-player > #ytll-dock { bottom: ${room}px !important; }`
      if (fitVideo.textContent !== rule) fitVideo.textContent = rule
      if (!fitVideo.isConnected) document.head.append(fitVideo)
    }
    ui.band.style.height = size + "px"
    ui.band.style.bottom = bottom + "px"
    ui.band.style.setProperty("--box-solid", settings.boxColor)
    ui.stack.style.top = top + "px"
    ui.stack.style.bottom = bottom + "px"
    ui.stack.style.left = "0"
    ui.stack.style.maxHeight = size + "px"
    ui.stack.style.overflowY = "auto"
  }

  /** Room that YouTube's own controls take at the lower edge while they are shown. */
  function controls(host) {
    if (host.classList.contains("ytp-autohide")) return 0
    return host.querySelector(".ytp-chrome-bottom")?.offsetHeight ?? 0
  }

  function draw() {
    if (!ui) return
    const now = Date.now()
    layout()
    const message = ui.message
    // The server went away and the lines loaded before it did have run out.
    const lost = offline && video && cues.length && video.currentTime * 1000 > cues.at(-1).end
      ? "このPCの字幕サーバーに接続できません。このPCを再起動すると自動で起動します。" : ""
    if (lost && !toldLost) notice = { text: lost, until: now + 8000 }
    toldLost = Boolean(lost)
    const passing = notice.text && now < notice.until ? notice.text : ""
    // Starting capture is what a tab notice asks for, so it steps aside while that runs.
    const stuck = !passing && settings.on && !settings.folded && !inAd() && !(recording && troubleTab)
      ? trouble || lost : ""
    const lasting = stuck && now < openUntil ? stuck : ""
    // Like YouTube's own buttons, the small one leaves the picture alone while nobody is pointing.
    ui.chip.hidden = !stuck || Boolean(lasting) || ui.host.classList.contains("ytp-autohide")
    const chip = offline ? "字幕サーバー停止中（直し方）"
      : troubleRetry ? "字幕の再試行待ち（理由）"
      : troubleTab && !troubleFinal ? "字幕なし（出し方）" : "字幕なし（理由）"
    if (ui.chip.textContent !== chip) ui.chip.textContent = chip
    const text = passing || lasting
    message.hidden = !text
    const marked = listeningMarks.has((ui.pointed ?? ui.currentCue)?.start)
    const label = marked ? "聞き取り記録済" : "聞き取りに残す"
    if (ui.listenLabel.textContent !== label) {
      ui.listenLabel.textContent = label
      ui.listen.title = (marked ? "今日の聞き取りに記録済み" : "今日の聞き取りに残す") + "（Alt + M）"
      ui.listen.setAttribute("aria-label", ui.listen.title)
    }
    if (message.hidden) return
    if (ui.words.textContent !== text) ui.words.textContent = text
    ui.dismiss.hidden = !lasting
    ui.again.hidden = !lasting || !troubleRetry
    if (ui.tools.hidden) {
      message.style.top = "12px"
      return
    }
    const rect = ui.root.getBoundingClientRect()
    const tools = ui.tools.getBoundingClientRect()
    const stack = ui.stack.getBoundingClientRect()
    const above = Math.min(tools.top, stack.top) - rect.top
    const below = Math.max(tools.bottom, stack.bottom) - rect.top
    // Prefer the free side of the caption block. If neither side fits on a
    // very short player, the button itself shows the result of a save.
    const height = message.offsetHeight
    const top = above >= height + 8 ? Math.min(12, above - height - 4) : below + 4
    if (passing && top + height > rect.height && notice.onButton && ui.tools.matches(":hover, :focus-within")) {
      message.hidden = true
    } else {
      const y = top + height <= rect.height ? top : Math.max(0, tools.bottom - rect.top + 4)
      if (message.style.top !== y + "px") message.style.top = y + "px"
    }
  }

  function layout() {
    const host = ui.host
    const late = live || recording
    const failed = video?.error || host.classList.contains("ytp-error") ||
      host.querySelector(".ytp-error, yt-playability-error-supported-renderers")?.offsetHeight
    const enabled = settings.on && !failed && !inAd()
    const able = enabled && video && !replay
    const paged = settings.count > 1 && settings.advance === "page"
    const found = able ? ytllVisible(groups, video.currentTime * 1000, settings, late, pageStart) : []
    if (paged && found.length) pageStart = found[0].start
    const active = settings.folded ? [] : found
    ui.currentCue = active.length ? active[Math.max(0, ytllIndexAt(active, video.currentTime * 1000))] : null
    // Comments that other extensions send across the video stay under the subtitles. YouTube's own
    // menu stays above them.
    const height = host.clientHeight || 360
    const width = host.clientWidth || 640
    ui.frame.classList.toggle("compact", width < 400)
    updateBookmark()
    const [startX, endX] = YtllDock.captionSpace(width)
    const tooNarrow = endX - startX < Math.min(280, width / 2)
    const fixed = enabled && (settings.placement === "below" || tooNarrow) && !settings.folded
    // On a phone-sized player, squeezing two languages and controls into
    // the frame leaves barely any picture. Use the list's space below it.
    const inline = fixed && width < 640 ? YtllDock.belowPlayer() : null
    const menu = host.querySelector(".ytp-settings-menu")
    const layer = inline ? "auto" : menu && menu.style.display !== "none" && menu.offsetHeight ? "40" : "2147483647"
    if (ui.root.style.zIndex !== layer) ui.root.style.zIndex = layer
    ui.unfold.hidden = !(able && settings.folded && groups.length)
    // Keep YouTube's own captions when we have no line to offer, including while offline.
    const covered = found.length > 0 || Boolean(replay)
    if (covered && !nativeCaptions.isConnected) document.head.append(nativeCaptions)
    if (!covered && nativeCaptions.isConnected) nativeCaptions.remove()
    const floor = fixed ? Math.max(48, host.querySelector(".ytp-chrome-bottom")?.offsetHeight || 0) : controls(host)
    const fontSize = ytllFontSize(settings, height)
    // Grouping and settings invalidate 'shown'. A time tick only moves the active word.
    const key = [active.at(-1)?.start, active.length, height, width, floor, fixed, fitted === video,
      inline && innerHeight, startX, endX].join("|")
    ui.stack.classList.toggle("paused", Boolean(video?.paused))
    if (key === shown && (!ui.fittedCue || ui.fittedCue === ui.currentCue)) {
      if (video) wordClock?.(video.currentTime * 1000)
      return
    }
    wordClock = null
    shown = key
    ui.fittedCue = null
    const lines = Number(settings.source) + Number(settings.target)
    const perCue = lines * 1.4 + (settings.speaker ? 1.1 : 0) + 0.8
    // On a short player the controls must still fit below the scrollable subtitle band.
    const available = Math.max(0, Math.floor(height * 0.75) - floor - 8)
    const limit = inline ? Math.floor(innerHeight / 2) : Math.min(available, Math.floor(height / 2))
    const layout = [
      videoId, width, height, Boolean(inline), fontSize, settings.captionWidth, settings.font,
      settings.weight, settings.count, settings.speaker, settings.source, settings.target,
    ].join("|")
    if (ui.bandLayout !== layout) {
      ui.bandLayout = layout
      ui.bandSize = Math.ceil(fontSize * settings.count * perCue) + 12
    }
    const bandSize = Math.min(limit, ui.bandSize)
    reserveBand(height, fixed, floor, bandSize, inline)
    ui.unfold.style.left = `clamp(64px, ${settings.x}%, 100% - 64px)`
    ui.unfold.style.bottom = `${Math.min(height - 40, Math.max((height * settings.bottom) / 100, floor + 8))}px`
    ui.stack.classList.toggle("placed", active.length > 0)
    ui.tools.hidden = !active.length
    if (!active.length) {
      ui.pointed = null
      ui.stack.replaceChildren(...(fixed ? [] : [ui.tools]))
      return
    }
    YtllCaption.dress(ui.stack, settings)
    ui.stack.style.maxWidth = fixed ? "" : `min(var(--caption-width), ${endX - startX - 16}px)`
    if (!fixed) {
      ui.stack.style.maxHeight = ""
      ui.stack.style.overflowY = ""
    }
    ui.stack.style.fontSize = fontSize + "px"
    const look = { lang: status.lang, target: status.target, names: status.speakers }
    const clocks = []
    const boxes = active.map((cue, index) => {
      const past = !paged && index < active.length - 1
      const { node, clock } = YtllCaption.build(cue, settings, { ...look, past })
      // On the way up to the toolbar the pointer crosses earlier captions.
      // Switch rows only when it rests, not on each intermediate pointerenter.
      let hover
      const point = () => {
        clearTimeout(hover)
        if (!ui?.stack.contains(node)) return
        ui.stack.querySelector(".pointed")?.classList.remove("pointed")
        ui.pointed = cue
        node.classList.add("pointed")
        updateBookmark()
      }
      const aim = () => {
        if (!ui.pointed || ui.pointed === cue) return point()
        clearTimeout(hover)
        hover = setTimeout(point, 140)
      }
      node.addEventListener("pointerenter", aim)
      node.addEventListener("pointermove", () => {
        if (ui.pointed !== cue) aim()
      })
      node.addEventListener("pointerdown", point)
      node.addEventListener("pointerleave", () => clearTimeout(hover))
      if (clock) clocks.push(clock)
      return node
    })
    // Only the outline and the timed words change within a page. Keep the same
    // nodes so text selection, line breaks and the position of each cue stay put.
    let marked = -1
    wordClock = (ms) => {
      for (const update of clocks) update(ms)
      if (!paged) return
      const index = ytllIndexAt(active, ms)
      if (marked === index) return
      boxes[marked]?.removeAttribute("aria-current")
      marked = index
      const current = boxes[index]
      if (!current) return
      current.setAttribute("aria-current", "true")
      if (fixed && ui.stack.style.overflowY === "auto") {
        const top = current.offsetTop
        const bottom = top + current.offsetHeight
        if (top < ui.stack.scrollTop || bottom > ui.stack.scrollTop + ui.stack.clientHeight) {
          ui.stack.scrollTop = Math.min(top, Math.max(0, bottom - ui.stack.clientHeight))
        }
      }
    }
    // The buttons stay in place: replacing them would end a drag and lose the keyboard focus.
    for (const previous of ui.stack.querySelectorAll(".cue")) previous.remove()
    ui.stack.append(...boxes)
    // Keep whole neighbouring utterances only. If this page needs to
    // shrink, fit it again when a different cue becomes current.
    const fitAroundCurrent = (tooTall) => {
      if (boxes.length < 2 || !tooTall()) return
      if (paged) ui.fittedCue = ui.currentCue
      const index = paged ? active.indexOf(ui.currentCue) : boxes.length - 1
      let first = 0, last = boxes.length - 1
      while (first < last && tooTall()) {
        if (index - first > last - index) boxes[first++].remove()
        else boxes[last--].remove()
      }
    }
    if (fixed) {
      // Wrapped text can exceed the line estimate. Keep the extra room for this
      // layout so the picture doesn't jump back and forth with each sentence.
      const needed = Math.min(limit, ui.stack.scrollHeight)
      if (needed > bandSize) {
        ui.bandSize = needed
        reserveBand(height, fixed, floor, needed, inline)
      }
      fitAroundCurrent(() => ui.stack.scrollHeight > ui.stack.clientHeight)
      ui.stack.scrollTop = 0
      wordClock(video.currentTime * 1000)
      return
    }
    // Keep the current utterance readable at both high zoom and high placement.
    // Move the stack down or omit old lines before making the current one scrollable.
    const extra = ui.tools.offsetHeight
    const room = Math.max(0, height * 0.98 - floor - 8 - extra)
    fitAroundCurrent(() => ui.stack.offsetHeight - extra > room)
    ui.stack.scrollTop = 0
    if (ui.stack.offsetHeight - extra > room) {
      ui.stack.style.maxHeight = (room + extra) + "px"
      ui.stack.style.overflowY = "auto"
    }
    const top = height - ui.stack.offsetHeight - height * 0.02
    const bottom = Math.min(height - 40, Math.max((height * settings.bottom) / 100, floor + 8))
    ui.stack.style.bottom = Math.min(bottom, Math.max(0, top)) + "px"
    const half = ui.stack.offsetWidth / 2
    const middle = Math.min(endX - half - 8, Math.max(startX + half + 8, (width * settings.x) / 100))
    ui.stack.style.left = `${Math.max(0, middle - half)}px`
    wordClock(video.currentTime * 1000)
  }

  /** After our own "could not ...", the server's general "the operation failed" says nothing twice. */
  const reasonOf = (error) => ytllErrorText(error).replace(/^操作に失敗しました。/, "")

  /** Say in full what is new; a repeat of the same trouble, even at another time, stays folded. */
  function stuckOn(text, { retry = false, tab = false, final = false } = {}) {
    // Say that the press did something, even when the answer is the same.
    trouble = text && Date.now() - retriedAt < 30000 ? "もう一度試しましたが、" + text : text
    troubleRetry = retry
    troubleTab = tab
    troubleFinal = final
    const kind = text.replace(/\d{1,2}:\d{2}/g, "")
    if (!text || kind === told) return
    told = kind
    notice = { text: "", until: 0 } // outranks progress
    openUntil = (ui?.host.clientWidth ?? 0) < 500 ? 0 : Date.now() + 15000
  }

  async function retryCaptions() {
    const id = videoId
    trouble = told = ""
    retriedAt = Date.now()
    say("字幕をもう一度確認しています。")
    try {
      await ytllApi(`/api/videos/${id}/refresh`, {})
    } catch (error) {
      if (id === videoId) say(ytllErrorText(error))
    }
  }

  function say(text, seconds = Math.max(4, Math.ceil(text.length / 6)), onButton = false) {
    notice = { text, until: Date.now() + seconds * 1000, onButton }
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

  async function report(readOnly = false) {
    if (reporting || !videoId || !video || inAd()) return
    reporting = true
    lastCheck = Date.now()
    const id = videoId
    const sessionAtRequest = viewing
    try {
      const pos = position()
      let body
      if (!readOnly) {
        lastReport = lastCheck
        reportedPos = pos
        body = { pos, visible: settings.count, ...details(), ...cumulative() }
        if (viewing) viewing.metadata = { title: body.title, channel: body.channel, duration: body.duration }
      }
      const path = `/api/videos/${id}${readOnly ? "" : "/watch"}?near=${pos}${rev === null ? "" : `&rev=${rev}`}`
      const state = await ytllApi(path, body)
      if (id !== videoId) return
      offline = false
      rev = state.rev
      live = state.video.live === "is_live"
      const previousError = status.messages?.ai
      const previousProblem = status.problem
      const before = Object.values(status.messages ?? {}).join()
      status = {
        rev: state.rev,
        media: state.media,
        lang: state.video.lang,
        fixed_lang: state.video.fixed_lang,
        speaker_count: state.video.speaker_count,
        target: state.target,
        source: state.video.source,
        translating: state.translating,
        messages: state.status,
        problem: state.problem ?? "",
        problemTab: state.problem_tab ?? "",
        problemRetry: state.problem_retry ?? false,
        speakers: state.speakers ?? status.speakers ?? {},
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
      const problem = state.problem ?? ""
      stuckOn(cues.length ? "" : problem, {
        retry: state.problem_retry, tab: Boolean(state.problem_tab), final: state.problem_final,
      })
      const clockless = (text) => (text ?? "").replace(/\d{1,2}:\d{2}/g, "")
      if (settings.on && settings.target && state.status.ai && state.status.ai !== previousError)
        say("翻訳できません。拡張メニューの「翻訳を試す・変更する」を確認してください。", 8)
      else if (problem && cues.length && clockless(problem) !== clockless(previousProblem)) say(problem)
      else if (!problem && !cues.length && news.length && news.join() !== before) say(news.at(-1))
    } catch (error) {
      if (id !== videoId) return
      if (!readOnly && viewing && viewing === sessionAtRequest) viewing.reported = -1
      if (!cues.length) stuckOn(ytllErrorText(error))
      else if (!offline) say(ytllErrorText(error))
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

  function phraseKey(phrase) {
    return phrase.start + "\n" + Array.from(phrase.text.trim().replace(/\s+/g, " ")).slice(0, 500).join("")
  }

  function updateBookmark() {
    const cue = ui?.pointed ?? ui?.currentCue
    if (!cue) return
    const selection = ui.root.shadowRoot.getSelection?.() || getSelection()
    const source = selection?.isCollapsed ? null : selection?.anchorNode?.parentElement?.closest(".source")
    if (!source && ui.lastMarkCue === cue && ui.lastMarks === savedPhrases) return
    ui.lastMarkCue = source ? null : cue
    ui.lastMarks = savedPhrases
    const phrase = ytllPhrase(videoId, cue, ui.stack.contains(source) ? source : null, selection)
    const saved = savedPhrases.has(phraseKey(phrase))
    const excerpt = phrase.text !== cue.text
    const label = saved ? (excerpt ? "選択範囲保存済" : "フレーズ保存済")
      : excerpt ? "選択範囲を保存" : "フレーズに保存"
    if (ui.label.textContent === label) return
    ui.label.textContent = label
    ui.bookmark.classList.toggle("saved", saved)
    ui.bookmark.title = label
    ui.bookmark.setAttribute("aria-label", ui.bookmark.title)
  }

  async function loadMarks() {
    if (!videoId) return
    const request = ++marksRequest
    try {
      const result = await ytllApi("/api/phrases?view=marks&include=misses&video=" + videoId)
      if (request !== marksRequest) return
      const marks = result.phrases ?? result
      listeningMarks = new Set(result.misses)
      savedPhrases = new Set(marks.filter((item) => item.learning).map(phraseKey))
      updateBookmark()
    } catch {
      // Offline playback should not depend on bookmark status.
    }
  }

  async function savePhrase(pointed) {
    if (!video) return
    const selection = ui?.root.shadowRoot.getSelection?.() || getSelection()
    const selected = selection?.isCollapsed ? null : selection?.anchorNode?.parentElement?.closest(".source")
    const source = ui?.stack.contains(selected) && selected?.contains(selection?.focusNode) ? selected : null
    const cue = source?.cue || pointed || ui?.currentCue || groups[ytllIndexAt(groups, video.currentTime * 1000)]
    if (!cue) return say("保存できる字幕がまだありません")
    const phrase = ytllPhrase(videoId, cue, source, selection)
    try {
      const saved = await ytllApi("/api/phrases", phrase)
      if (phrase.video_id !== videoId) return
      marksRequest++
      savedPhrases.add(phraseKey(phrase))
      if (ui) ui.lastMarkCue = null
      updateBookmark()
      const excerpt = Array.from(phrase.text)
      const text = excerpt.slice(0, 28).join("") + (excerpt.length > 28 ? "…" : "")
      const done = saved.new ? "フレーズに保存しました" : "保存済み"
      say(ui?.host.clientWidth < 400 ? done : done + "　" + text, 4, Boolean(pointed))
      chrome.storage.local.set({ ytllUpdated: Date.now() }).catch(() => {})
    } catch (error) {
      say("フレーズを保存できませんでした。" + reasonOf(error))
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

  async function markMiss(pointed) {
    if (!videoId || !video || inAd()) return
    const cue = pointed ?? ui?.currentCue
    const pos = cue?.start ?? Math.round(video.currentTime * 1000)
    const id = videoId
    try {
      const result = await ytllApi(`/api/videos/${id}/miss`, { pos, end: cue?.end })
      if (id !== videoId) return
      const marked = listeningMarks.has(pos)
      if (!result.queued) {
        marksRequest++
        listeningMarks.add(pos)
      }
      const done = result.queued ? "復習用にこのPCへ一時保存しました。後で自動で保存します"
        : marked ? "今日の聞き取りに記録済みです"
        : cues.length ? "今日の聞き取りに残しました" : "聞き逃しを残しました。字幕ができるまでは出題されません"
      say(ui?.host.clientWidth < 400 ? done : ytllClock(pos) + "　" + done, 4, Boolean(pointed))
    } catch (error) {
      say("聞き取りに残せませんでした。" + reasonOf(error))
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
    marksRequest++
    savedPhrases.clear()
    listeningMarks.clear()
    rev = null
    captionKey = null
    lastClip = null
    captionRange = null
    total = 0
    cues = []
    groups = []
    pageStart = null
    if (ui) ui.pointed = ui.currentCue = null
    status = {}
    live = false
    watched = 0
    lastPos = 0
    lastReport = 0
    lastCheck = reportedPos = 0
    shown = ""
    notice = { text: "", until: 0 }
    trouble = told = ""
    openUntil = 0
    retriedAt = 0
    toldLost = false
  }

  // Background tabs may throttle the rendering timer for longer than the
  // recorder's safety window. The playing video still emits timeupdate.
  function sendPlayhead(event) {
    if (!recording || !video || (event && event.target !== video) || !alive() || currentId() !== videoId) return
    const state = {
      t: video.currentTime * 1000,
      wall: Date.now(),
      rate: video.playbackRate,
      playing: playing(),
    }
    chrome.runtime.sendMessage({ to: "recorder", type: "player", videoId, player: state }).catch(() => {})
  }

  function tick() {
    if (!alive()) return stop() // the extension was reloaded: leave the page as it was
    const id = currentId()
    if (id !== videoId) {
      if (videoId && recording) {
        recording = false
        chrome.runtime.sendMessage({ to: "worker", type: "capture-stop", videoId }).catch(() => {})
      }
      flush()
      reset(id)
    }
    const host = id ? player() : null
    video = host?.querySelector("video") ?? null
    if (Boolean(video) !== panelEnabled) {
      panelEnabled = Boolean(video)
      chrome.runtime.sendMessage({ to: "worker", type: "video-panel", enabled: panelEnabled }).catch(() => {})
    }
    if (ready) YtllDock.show(settings, video ? host : null)
    if (!video) {
      clearBand()
      endReplay(false)
      nativeCaptions.remove()
      ui?.root.remove()
      ui = null
      wordClock = null
      return
    }
    if (!mount()) return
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
      sendPlayhead()
      // The menu is usually closed while listening, so trouble with the sound shows on the video.
      chrome.runtime.sendMessage({ to: "worker", type: "capture-state" }).then((answer) => {
        if (recording && answer?.problem && answer.status) say(answer.status, 3)
      }, () => {})
    }
    // Watched time is recorded even while subtitles are hidden: the history is about videos.
    const pos = position()
    const current = groups[ytllIndexAt(groups, pos)]
    const updating = current?.updating && pos <= current.end + 2000 && !status.messages?.ai
    const wait = offline ? 15000 : recording || updating ? 1000 : live || !cues.length ? 2000 : REPORT_MS
    const moved = captionRange && (pos < captionRange[0] || pos >= captionRange[1])
    if (moved || (captionRange && pos > captionRange[1] - 25000)) {
      rev = null
      if (moved && !offline && !reporting && !inAd()) report()
    }
    const since = Date.now() - lastReport
    const jumped = !video.seeking && (pos < reportedPos - 2000 || pos > reportedPos + 25000)
    if (since >= wait || (!offline && jumped && since >= 375)) report()
    // While the viewer is waiting, check the revision without recording a second watch.
    else if (!offline && !document.hidden && settings.on && settings.target &&
      (updating || status.translating) && Date.now() - lastCheck >= 375) report(true)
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
      const messages = { ...status.messages }
      if (!recording) delete messages.capture
      reply({
        videoId,
        hasVideo: Boolean(video),
        status: { ...status, messages },
        live,
        recording,
        offline,
        count: total,
        title: videoId ? details().title : "",
        ms: position(),
        playerHeight: ui?.host.clientHeight,
        listBelow: YtllDock.narrow(),
        belowOnly: YtllDock.belowOnly(),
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
      ytllSave({ on: !settings.on || settings.folded, folded: false })
    } else if (message.type === "save-phrase") {
      savePhrase()
    }
    return false
  }

  function onStorage(changes, area) {
    if (area === "local" && changes.ytllUpdated && ui?.stack.matches(":hover")) loadMarks()
    if (area === "local" && changes.settings) {
      const next = ytllSettings(changes.settings.newValue)
      if (settings.advance !== next.advance || settings.length !== next.length || settings.count !== next.count) {
        pageStart = null
      }
      settings = next
      regroup()
      draw()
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
    document.removeEventListener("timeupdate", sendPlayhead, true)
    removeEventListener("pagehide", flush)
    nativeCaptions.remove()
    clearBand()
    YtllDock.remove()
    ui?.root.remove()
  }

  chrome.runtime.onMessage.addListener(onMessage)
  chrome.storage.onChanged.addListener(onStorage)
  document.addEventListener("keydown", onKey, true)
  document.addEventListener("timeupdate", sendPlayhead, true)
  addEventListener("pagehide", flush)
  chrome.storage.local.get("settings").then((saved) => {
    settings = ytllSettings(saved.settings)
    ready = true
    tick()
  })
  // A reload of the page does not stop a recording that is already running.
  chrome.runtime.sendMessage({ to: "worker", type: "capture-state" }).then(
    (answer) => (recording = Boolean(answer?.value)),
    () => {},
  )
})()
