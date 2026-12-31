// One transport per active scene. The playhead and the highlighted word share the media clock.
import { action, clock, el, link, say, watch } from "./app.js"

const paths = {
  refresh: "M20 4v6h-6M20 10a8.5 8.5 0 1 0 0 5",
  bookmark: "M6 4h12v17l-6-4-6 4z",
  check: "M4 12l5 5L20 6",
  folder: "M2 7V5a1 1 0 0 1 1-1h6l2 3h10a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1zM2 10h20",
  back: "M5 5v14m14-14L8 12l11 7z",
  forward: "M19 5v14M5 5l11 7-11 7z",
  play: "M7 4v16l13-8z",
  pause: "M7 5v14M17 5v14",
  replay: "M3 4v6h6M4 10a8.5 8.5 0 1 1 1.5 8",
  repeat: "m15 2 4 4-4 4M19 6H7a4 4 0 0 0-4 4v2m6 10-4-4 4-4M5 18h12a4 4 0 0 0 4-4v-2",
  previous: "m15 5-7 7 7 7",
  next: "m9 5 7 7-7 7",
  close: "M5 5l14 14M19 5 5 19",
  plus: "M12 4v16M4 12h16",
  search: "M17 17l5 5M18 10a8 8 0 1 1-16 0 8 8 0 1 1 16 0",
}

export function icon(name) {
  const ns = "http://www.w3.org/2000/svg"
  const graphic = document.createElementNS(ns, "svg")
  graphic.setAttribute("viewBox", "0 0 24 24")
  graphic.setAttribute("aria-hidden", "true")
  graphic.setAttribute("class", "glyph")
  const path = document.createElementNS(ns, "path")
  for (const [attr, value] of Object.entries({
    d: paths[name],
    stroke: "currentColor",
    "stroke-width": name === "pause" ? "5" : "2",
    "stroke-linecap": name === "pause" ? "butt" : "round",
    "stroke-linejoin": "round",
    fill: name === "play" ? "currentColor" : "none",
  }))
    path.setAttribute(attr, value)
  graphic.append(path)
  return graphic
}

let active = null

export function stopSound() {
  active?.stop()
  active = null
}

// playback.wav returns 24 kHz, 16-bit mono PCM. Only cut a known format;
// everything else still plays through the original /clip endpoint.
const BYTES_PER_MS = 24 * 2
function samplesOf(buffer) {
  const bytes = new DataView(buffer)
  if (bytes.byteLength < 44 || bytes.getUint32(0) !== 0x52494646 || bytes.getUint32(8) !== 0x57415645)
    return null
  let pcm = false
  for (let at = 12; at + 8 <= bytes.byteLength; ) {
    const tag = bytes.getUint32(at)
    const n = bytes.getUint32(at + 4, true)
    if (tag === 0x666d7420) {
      // fmt
      if (n < 16 || at + 8 + n > bytes.byteLength) return null
      pcm =
        bytes.getUint16(at + 8, true) === 1 &&
        bytes.getUint16(at + 10, true) === 1 &&
        bytes.getUint32(at + 12, true) === 24000 &&
        bytes.getUint16(at + 20, true) === 2 &&
        bytes.getUint16(at + 22, true) === 16
    }
    if (tag === 0x64617461 && pcm) {
      // data has a placeholder size when ffmpeg writes to a pipe.
      const left = bytes.byteLength - at - 8
      const length = n === 0xffffffff ? left : n
      if (length > left || !length || length % 2) return null
      return new DataView(buffer, at + 8, length)
    }
    at += 8 + n + (n % 2)
  }
  return null
}

function audioPeaks(bytes) {
  if (!bytes) return []
  const samples = bytes.byteLength / 2
  const steps = Math.min(200, samples)
  const peaks = []
  let peak = 1
  for (let bar = 0; bar < steps; bar++) {
    let level = 0
    for (let i = Math.floor((bar * samples) / steps); i < Math.floor(((bar + 1) * samples) / steps); i++)
      level = Math.max(level, Math.abs(bytes.getInt16(i * 2, true)))
    peaks.push(level)
    peak = Math.max(level, peak)
  }
  return peaks.map((n) => Math.sqrt(n / peak))
}

// Calculate the envelope once per resize or new clip. Playback only moves a clip boundary.
function waveform(canvas) {
  const ctx = canvas.getContext("2d")
  let path, width, height, played, remaining, lastX
  function layout(peaks) {
    width = canvas.clientWidth
    height = canvas.clientHeight
    if (!width || !height) return
    const scale = window.devicePixelRatio || 1
    canvas.width = Math.round(width * scale)
    canvas.height = Math.round(height * scale)
    ctx.setTransform(scale, 0, 0, scale, 0, 0)
    const style = getComputedStyle(canvas)
    played = style.color
    remaining = style.borderTopColor
    const bars = Math.max(1, Math.min(peaks.length, Math.floor(width / 4)))
    path = new Path2D()
    lastX = -1
    for (let index = 0; index < bars; index++) {
      let level = 0
      const end = Math.floor(((index + 1) * peaks.length) / bars)
      for (let i = Math.floor((index * peaks.length) / bars); i < end; i++) level = Math.max(level, peaks[i])
      const h = Math.max(2, level * (height - 4))
      path.rect((index * width) / bars, (height - h) / 2, Math.max(1, width / bars - 1.6), h)
    }
  }
  function draw(fraction) {
    if (!path || !width || !height) return
    const x = Math.max(0, Math.min(width - 2, Math.round(fraction * width)))
    if (x === lastX) return
    lastX = x
    ctx.clearRect(0, 0, width, height)
    ctx.fillStyle = remaining
    ctx.fill(path)
    ctx.save()
    ctx.beginPath()
    ctx.rect(0, 0, x, height)
    ctx.clip()
    ctx.fillStyle = played
    ctx.fill(path)
    ctx.restore()
    ctx.fillStyle = played
    ctx.fillRect(x, 0, 2, height)
  }
  return { layout, draw }
}

// Short-lived cache for revisiting a passage. Cleared on page change. Never written to disk.
const clips = new Map()
let clipRequests = new AbortController()
export function clearClips() {
  clipRequests.abort()
  clipRequests = new AbortController()
  clips.clear()
}

// Copy the small WAV header, then reference the exact samples of the selected
// words. Native looping cannot leak into the following word, even on a hidden tab.
function cutClip(pcm, start, end) {
  const from = start * BYTES_PER_MS
  const to = end * BYTES_PER_MS
  if (!pcm || from < 0 || to <= from || to > pcm.byteLength + BYTES_PER_MS) return null
  const length = Math.min(pcm.byteLength, to) - from
  if (length <= 0) return null
  const head = new DataView(pcm.buffer.slice(0, pcm.byteOffset))
  head.setUint32(4, head.byteLength - 8 + length, true)
  head.setUint32(head.byteLength - 4, length, true)
  const samples = new DataView(pcm.buffer, pcm.byteOffset + from, length)
  return { peaks: audioPeaks(samples), parts: [head, samples] }
}

async function clip(id, start, end, localOnly = false) {
  const key = [id, start, end].join("/")
  const signal = clipRequests.signal
  const hit =
    clips.get(key) ?? Array.from(clips.values()).find((c) => c.id === id && c.start <= start && c.end >= end)
  if (hit) {
    clips.delete(hit.key)
    clips.set(hit.key, hit)
    if (hit.key === key) return hit.pending
    const data = await hit.pending
    signal.throwIfAborted()
    const cut = cutClip(data.pcm, start - hit.start, end - hit.start)
    if (cut) return cut
    if (clips.has(key)) return clips.get(key).pending
  }
  if (localOnly) return null
  // A manual click during prefetch joins the same request, even before decoding is complete.
  const pending = decode(id, start, end, signal)
  clips.set(key, { id, key, start, end, pending })
  if (clips.size > 6) clips.delete(clips.keys().next().value)
  pending.catch(() => {
    if (clips.get(key)?.pending === pending) clips.delete(key)
  })
  return pending
}

async function decode(id, start, end, signal) {
  const result = await fetch("/api/videos/" + id + "/clip", {
    method: "POST",
    signal,
    headers: { "X-YTLL": "1", "Content-Type": "application/json" },
    body: JSON.stringify({ start, end }),
  })
  if (!result.ok) {
    const detail = await result.json().catch(() => null)
    const message = typeof detail?.error === "string" && detail.error.trim()
    throw new Error(
      message || `音声の取得に失敗しました（HTTP ${result.status}）。再生を押して再試行してください。`,
    )
  }
  const buffer = await result.arrayBuffer()
  const pcm = samplesOf(buffer)
  return { peaks: audioPeaks(pcm), parts: [buffer], pcm }
}

function interval(scene, exact) {
  const start = Math.max(0, scene.start - (exact ? 0 : 700))
  const end = Math.min(start + 30000, Math.max(start + (exact ? 150 : 1500), scene.end + (exact ? 0 : 550)))
  return { start, end }
}

export function preloadNext(id, scene) {
  const { start, end } = interval(scene, true)
  clip(id, start, end).catch(() => {}) // actual playback will retry and report any failure
}

function timeOf(ms) {
  const rounded = Math.max(0, Math.round(ms / 100) * 100)
  return clock(rounded) + "." + Math.floor((rounded % 1000) / 100)
}

function tool(name, title, work) {
  return el("button.tool", { type: "button", title, "aria-label": title, onclick: work }, icon(name))
}

export function spokenText(node, controls) {
  if (!controls || !node.querySelector(".timed-word")) return
  node.classList.add("seekable")
  node.addEventListener("click", (event) => {
    const token = event.target.closest(".timed-word")
    if (token && !getSelection()?.toString()) controls.fromWord(Number(token.dataset.start))
  })
}

// Convert the actual DOM selection to Unicode code points before the reader
// repaints a row. Identical words in a sentence can have different timestamps.
export function selectedSpan(parent, selection = getSelection()) {
  if (!selection?.rangeCount || selection.isCollapsed) return null
  const range = selection.getRangeAt(0)
  if (!parent.contains(range.startContainer) || !parent.contains(range.endContainer)) return null
  const prefix = document.createRange()
  prefix.selectNodeContents(parent)
  prefix.setEnd(range.startContainer, range.startOffset)
  const text = range.toString().trim()
  if (!text) return null
  const start = Array.from(prefix.toString() + range.toString().match(/^\s*/u)[0]).length
  return { start, end: start + Array.from(text).length, text }
}

function excerpt(scene, span) {
  if (!span || !scene.words?.length) return null
  const letters = Array.from(scene.context || scene.text)
  if (letters.slice(span.start, span.end).join("") !== span.text) return null
  const words = scene.words.filter((w) => w[2] < span.end && w[3] > span.start)
  if (!words.length) return null
  // Don't present a partial alignment as if it covered every selected word.
  const covers = (at, end) => !/[\p{L}\p{N}]/u.test(letters.slice(at, end).join(""))
  let at = span.start
  for (const word of words) {
    if (!covers(at, word[2])) return null
    at = word[3]
  }
  if (!covers(at, span.end)) return null
  const start = Math.max(scene.start, words[0][0] - 80)
  const end = Math.min(scene.end, words.at(-1)[1] + 100)
  if (end <= start || end - start > 30000 || (start === scene.start && end === scene.end)) return null
  return { ...scene, start, end, words }
}

// Prepare the selected words from the already loaded sentence. Nothing is
// requested or played just because the user selected text to save or copy.
export function passagePlayer(scene, offline, options) {
  let portion = null
  let short = false
  let preview = null
  function discardPreview() {
    preview?.dispose()
    preview = null
  }
  const full = () => transport(scene, offline, { ...options, onDispose: discardPreview })
  const part = () => transport(portion, true, { ...options, exact: true, staged: true, ended: () => {} })
  let player = full()
  if (!player) return null
  const choose = action(
    "選んだ部分を再生",
    async () => {
      // Avoid painting the browser's selection on top of the word highlight.
      if (getSelection()?.toString().trim() === choose.title) getSelection().removeAllRanges()
      mount(!short)
      await player.startOver()
    },
    false,
    true,
  )
  choose.hidden = true
  function mount(usePart) {
    if (short === usePart) return
    short = usePart
    const next = usePart ? (preview ?? part()) : full()
    preview = null
    player.dispose()
    player.node.replaceWith(next.node)
    player = next
    choose.textContent = usePart ? "文全体を再生" : "選んだ部分を再生"
  }
  return {
    get node() {
      return player.node
    },
    choose,
    selection(span) {
      mount(false)
      discardPreview()
      portion = offline ? excerpt(scene, span) : null
      if (portion) preview = part()
      choose.hidden = !portion
      choose.title = portion ? span.text : ""
    },
    dispose: () => player.dispose(),
    position: () => player.position(),
    startOver: (normal) => player.startOver(normal),
    toggle() { player.toggle() },
    fromWord(ms) {
      mount(false)
      return player.fromWord(ms)
    },
  }
}

export function transport(
  scene,
  offline,
  {
    tick = () => {},
    ended = () => {},
    warm = false,
    exact = false,
    prefs = {},
    staged = false,
    navigation,
    onPlaying,
    inlinePreview = false,
    onDispose,
  } = {},
) {
  if (!scene.video_id) return null
  const { start, end } = interval(scene, exact)
  const title = clock(scene.start) + " – " + clock(scene.end)
  const external = link(watch(scene.video_id, start), "YouTube で " + clock(start) + " から開く ↗")
  const container = el("div.transport")
  const range = el("time.timecode", { title: "動画内の再生範囲" }, timeOf(start) + " – " + timeOf(end))
  let frame = 0,
    pending = null,
    destroyed = false,
    peaks = [],
    observer = null
  const go = el(
    "button.play",
    {
      type: "button",
      "aria-label": offline ? "再生" : "YouTube で再生",
      title: offline ? "再生" : "YouTube で再生",
    },
    icon("play"),
  )
  const track = el("div.track")
  const label = el("span.elapsed")
  const audio = el("audio", { hidden: true, preload: "auto" })
  const wave = el("canvas", { "aria-hidden": "true" })
  const graph = offline ? waveform(wave) : null
  const slider = el("input.scrub", {
    type: "range",
    min: 0,
    max: end - start,
    step: 10,
    value: 0,
    "aria-label": "再生位置",
  })
  const speed = el(
    "select.speed",
    { "aria-label": "再生速度", title: "再生速度" },
    ...[0.5, 0.65, 0.75, 0.8, 0.9, 1, 1.1, 1.25, 1.5, 2].map((r) =>
      el("option", { value: String(r), selected: r === (prefs.speed ?? 1) }, r + "×"),
    ),
  )
  const loop = el(
    "button.loop",
    { type: "button", "aria-pressed": String(Boolean(prefs.loop)), title: "この区間を繰り返す" },
    icon("repeat"),
    "リピート",
  )
  const restart = tool("replay", "最初から再生", () => startOver())
  restart.append("最初から")
  const source = el("div.media-host")
  const closeEmbed = el("button.btn.btn-outline-secondary.btn-sm", {
    type: "button", hidden: true, onclick: () => { stop(); go.focus() },
  }, "埋め込みを閉じる")
  let currentUrl = null
  function releaseUrl() {
    if (currentUrl) URL.revokeObjectURL(currentUrl)
    currentUrl = null
  }
  function update() {
    const ms = audio.currentTime * 1000
    const len = Number.isFinite(audio.duration) ? audio.duration * 1000 : end - start
    if (Number(slider.max) !== Math.round(len)) slider.max = Math.round(len)
    slider.value = ms
    const text = timeOf(ms) + " / " + timeOf(len)
    if (text !== label.textContent) {
      slider.setAttribute("aria-valuetext", text)
      label.textContent = text
    }
    graph.draw(Math.min(1, ms / Math.max(1, len)))
    tick(start + ms)
  }
  function animate() {
    if (!container.isConnected) return stop()
    update()
    if (!audio.paused) frame = requestAnimationFrame(animate)
  }
  function symbol(playing) {
    if (!offline) return
    const text = playing ? "一時停止" : "再生"
    go.title = text
    go.setAttribute("aria-label", text)
    go.replaceChildren(icon(playing ? "pause" : "play"))
    onPlaying?.(playing)
  }
  function stop() {
    cancelAnimationFrame(frame)
    audio.pause()
    source.replaceChildren()
    closeEmbed.hidden = true
    if (!staged) tick(-1)
    symbol(false)
    if (!container.isConnected) releaseUrl()
  }
  function dispose() {
    destroyed = true
    stop()
    observer?.disconnect()
    releaseUrl()
    if (active === controls) active = null
    onDispose?.()
  }
  async function prepare(localOnly = false) {
    if (!offline || audio.src) return
    if (!pending)
      pending = (async () => {
        const data = await clip(scene.video_id, start, end, localOnly)
        if (!data || destroyed || (!localOnly && !container.isConnected)) return
        peaks = data.peaks
        currentUrl = URL.createObjectURL(new Blob(data.parts, { type: "audio/wav" }))
        audio.src = currentUrl
        audio.defaultPlaybackRate = audio.playbackRate = Number(speed.value)
        audio.loop = Boolean(prefs.loop)
        if (container.isConnected) {
          graph.layout(peaks)
          graph.draw(0)
        }
      })().finally(() => {
        pending = null
      })
    return pending
  }
  async function play(rewind = false, normal = false, seek = null) {
    if (active !== controls) stopSound()
    active = controls
    try {
      if (!offline) {
        source.replaceChildren(
          el("iframe", {
            src:
              "https://www.youtube-nocookie.com/embed/" +
              scene.video_id +
              "?autoplay=1&cc_load_policy=0&start=" +
              Math.floor(start / 1000) +
              "&end=" +
              Math.ceil(end / 1000),
            allow: "autoplay; encrypted-media",
            title: "YouTube " + title,
          }),
        )
        // Presence of the iframe is observable, its playback state is not.
        closeEmbed.hidden = false
        return
      }
      go.disabled = true
      if (staged) {
        // The main player's controls may have changed since the selection.
        staged = false
        await pending?.catch(() => {})
        if (destroyed || active !== controls || !container.isConnected) return
        speed.value = String(prefs.speed ?? 1)
        audio.loop = Boolean(prefs.loop)
        loop.setAttribute("aria-pressed", String(audio.loop))
      }
      await prepare()
      if (destroyed || active !== controls || !container.isConnected) return
      if (normal) speed.value = "1"
      prefs.speed = Number(speed.value)
      audio.playbackRate = Number(speed.value)
      if (seek !== null) audio.currentTime = Math.max(0, (seek - start - 80) / 1000)
      else if ((rewind || audio.ended) && audio.currentTime !== 0) audio.currentTime = 0
      await audio.play()
    } catch (error) {
      if (!destroyed && error.name !== "AbortError") say(error.message, true)
    } finally {
      go.disabled = false
    }
  }
  function startOver(normal = false) {
    return play(true, normal)
  }
  const controls = {
    node: container,
    startOver,
    toggle() {
      if (go.disabled) return
      return audio.paused ? play() : audio.pause()
    },
    play,
    stop,
    dispose,
    fromWord: (ms) => play(false, false, ms),
    position: () => (audio.src ? start + audio.currentTime * 1000 : -1),
    word(direction) {
      if (!offline || !scene.words?.length) return false
      const pos = controls.position()
      const word =
        direction === 1
          ? scene.words.find((w) => w[0] > pos + 85)
          : scene.words.findLast((w) => w[0] < pos - 100) || scene.words[0]
      if (word) controls.fromWord(word[0])
      return true
    },
  }
  go.onclick = controls.toggle
  if (offline) {
    slider.oninput = () => {
      if (audio.src) {
        audio.currentTime = Number(slider.value) / 1000
        update()
      }
    }
    speed.onchange = () => {
      audio.defaultPlaybackRate = audio.playbackRate = prefs.speed = Number(speed.value)
    }
    loop.onclick = () => {
      audio.loop = prefs.loop = !audio.loop
      loop.setAttribute("aria-pressed", String(audio.loop))
    }
    audio.onplay = () => {
      symbol(true)
      cancelAnimationFrame(frame)
      animate()
    }
    audio.onpause = () => {
      if (destroyed) return
      cancelAnimationFrame(frame)
      symbol(false)
    }
    audio.onended = () => {
      update()
      tick(-1)
      ended()
    }
    audio.onloadedmetadata = () => {
      releaseUrl()
      slider.disabled = false
      if (Number.isFinite(audio.duration)) {
        slider.max = Math.round(audio.duration * 1000)
        const text = timeOf(audio.currentTime * 1000) + " / " + timeOf(audio.duration * 1000)
        label.textContent = text
        slider.setAttribute("aria-valuetext", text)
      }
    }
    audio.onseeked = () => {
      if (!destroyed && (!active || active === controls)) update()
    }
    slider.disabled = true
    track.append(wave, slider)
    label.textContent = timeOf(0) + " / " + timeOf(end - start)
    observer = new ResizeObserver(() => {
      if (!container.isConnected) return
      graph.layout(peaks)
      graph.draw(audio.currentTime / (audio.duration || 1))
    })
    observer.observe(wave)
    if (navigation) container.append(navigation(go))
    container.append(
      el("div.transport-main", {}, navigation ? null : go, track, label),
      el("div.transport-tools", {}, range, el("div.transport-buttons", {}, restart, speed, loop), external),
      audio,
    )
    if (staged) prepare(true).catch(() => {})
    else if (warm)
      queueMicrotask(() => {
        if (container.isConnected)
          prepare().catch((e) => {
            if (!destroyed && container.isConnected && e.name !== "AbortError") say(e.message, true)
          })
      })
  } else {
    if (navigation) {
      container.append(navigation(go), source, el("div.transport-tools", {}, range, closeEmbed, external))
    } else if (inlinePreview) {
      // The phrase row already owns both play and close.
      container.append(el("div.transport-tools", {}, range, external), source)
    } else {
      go.append("再生")
      go.classList.add("online")
      container.append(el("div.transport-tools", {}, go, range, closeEmbed, external), source)
    }
  }
  container.controller = controls
  return controls
}
