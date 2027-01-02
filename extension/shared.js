// Used by the content script, the popup and the side panel.
"use strict"

const YTLL_DEFAULTS = {
  on: true,
  folded: false, // only a small button is left on the video
  source: true, // the lines to show
  target: true,
  speaker: true,
  order: "source", // which language is on top
  length: "sense", // sense | short | standard | long: what makes one subtitle
  count: 1, // how many subtitles are visible at once
  advance: "page", // page | line: replace the whole group or follow one line at a time
  linger: 1.5, // seconds a subtitle stays after it was spoken
  hideTarget: false, // show the translation only while paused or pointed at
  font: "gothic", // a name from caption.js, or a font installed on this computer
  weight: 500,
  size: 100, // preserve the old scale while automatic sizing is selected
  fontSize: 0, // 0 follows the player, otherwise CSS pixels
  placement: "over",
  captionWidth: 96, // maximum width as a percentage of the player
  x: 50, // percent of the player's width, the middle of the subtitles
  bottom: 9, // percent of the player's height below the subtitles
  sourceColor: "#ffffff",
  targetColor: "#ffe08a",
  boxColor: "#080808",
  boxOpacity: 94, // comments that other extensions send across the video must not shine through
  highlight: "fill", // fill | underline | color | none: how the spoken word is marked
  highlightColor: "#bf0025",
  theme: "auto", // auto | light | dark: the choice kept by the server, for places that cannot ask it
  list: "none", // none | left | inside: where the list of subtitles stays on YouTube's page
  listFolded: false,
  listWidth: 460, // px
  listBox: { x: 2, y: 4, w: 32, h: 70 }, // percent of the player
}

/** Settings saved by an older version still mean what they meant. */
function ytllSettings(saved = {}) {
  const { show, ...rest } = saved ?? {}
  const made = { ...YTLL_DEFAULTS, ...rest }
  made.count = [2, 3].includes(Number(made.count)) ? Number(made.count) : 1
  if (!Number.isInteger(made.fontSize) || made.fontSize < 12 || made.fontSize > 96) made.fontSize = 0
  if (show && !("source" in rest)) {
    made.source = show !== "target"
    made.target = show !== "source"
  }
  if (typeof made.highlight === "boolean") made.highlight = made.highlight ? "fill" : "none"
  return made
}

function ytllFontSize(settings, height = 720) {
  return settings.fontSize || Math.max(18, Math.round(((height || 720) * 0.042 * settings.size) / 100))
}

/** Change some settings and keep the others as they are now, wherever they were changed last. */
async function ytllSave(change) {
  const { settings } = await chrome.storage.local.get("settings")
  const next = { ...ytllSettings(settings), ...change }
  await chrome.storage.local.set({ settings: next })
  return next
}

// Neighbouring subtitles are joined while the result stays under both limits.
const YTLL_LENGTHS = {
  sense: { chars: 110, ms: 9000 },
  short: { chars: 0, ms: 0 },
  standard: { chars: 84, ms: 7000 },
  long: { chars: 190, ms: 15000 },
}
const YTLL_STOP = /[.!?\u2026\u3002\uff01\uff1f]["'\u2019\u201d)\u300d\u300f]*$/

const YTLL_WIDE = /[\u3000-\u9fff\uac00-\ud7af\uff00-\uffef]/g

// A translation belongs to the whole line. A selected phrase keeps the line
// as context so its own meaning can be added independently during review.
function ytllPhrase(videoId, cue, source, selection) {
  const picked =
    source?.contains(selection?.anchorNode) && source.contains(selection.focusNode)
      ? selection.toString().trim()
      : ""
  const text = picked && cue.text.includes(picked) ? picked : cue.text
  return {
    video_id: videoId,
    start: cue.start,
    end: cue.end,
    text,
    tr: text === cue.text ? cue.tr : "",
    context: cue.text,
  }
}

/** Text length where a full-width character counts as two. */
function ytllWidth(text) {
  return text.length + (text.match(YTLL_WIDE)?.length ?? 0)
}

function ytllJoin(left, right) {
  if (!left || !right) return left || right
  const tight = /[\u3000-\u9fff\uff00-\uffef]$/.test(left) || /^[\u3000-\u9fff\uff00-\uffef]/.test(right)
  return tight ? left + right : `${left} ${right}`
}

/** Whether `cue` goes on saying what `last` began. */
function ytllContinues(last, cue, length) {
  const limit = YTLL_LENGTHS[length] ?? YTLL_LENGTHS.sense
  const pause = cue.start - last.end
  const size = ytllWidth(last.text) + ytllWidth(cue.text)
  // Nobody finishes another person's subtitle.
  if (cue.turn || (cue.speaker && last.speaker && cue.speaker !== last.speaker)) return false
  if (pause >= 1000 || Boolean(last.tr) !== Boolean(cue.tr)) return false
  if (Boolean(last.updating) !== Boolean(cue.updating)) return false
  if (cue.end - last.start > limit.ms || size > limit.chars) return false
  // A whole sentence stands alone, unless both are as short as "Yeah. Right."
  return length !== "sense" || !YTLL_STOP.test(last.text) || (size <= 28 && pause < 400 && cue.end - last.start <= 2500)
}

/**
 * Join subtitles to the length the viewer chose. A pause of a second or more, another speaker, or a
 * neighbour whose translation is not ready yet, always starts a new one.
 */
function ytllGroup(cues, length) {
  const groups = []
  for (const cue of cues) {
    const last = groups.at(-1)
    if (last && ytllContinues(last, cue, length)) {
      last.text = ytllJoin(last.text, cue.text)
      if (cue.words?.length) {
        const offset = Array.from(last.text).length - Array.from(cue.text).length
        last.words = (last.words || []).concat(
          cue.words.map(([a, b, s, e]) => [a, b, s + offset, e + offset]),
        )
      }
      last.tr = ytllJoin(last.tr, cue.tr)
      last.end = Math.max(last.end, cue.end)
      if (cue.speaker) last.speaker = cue.speaker
    } else {
      const other = last?.speaker && cue.speaker && cue.speaker !== last.speaker
      groups.push({
        start: cue.start,
        end: cue.end,
        text: cue.text,
        tr: cue.tr,
        ...(cue.updating ? { updating: true } : {}),
        ...(cue.words ? { words: cue.words } : {}),
        ...(cue.speaker ? { speaker: cue.speaker } : {}),
        // The first voice of a video is worth naming too.
        ...(cue.turn || other || (cue.speaker && !last) ? { turn: true } : {}),
      })
    }
  }
  return groups
}

/** How long a subtitle takes to read, in ms. */
function ytllReading(cue) {
  return Math.min(3500, 800 + 70 * ytllWidth(cue.tr || cue.text))
}

/** The subtitles on screen at `ms`. `late` is for sound that becomes text after it was heard. */
function ytllVisible(groups, ms, { count, linger, advance }, late = false, pageStart = null) {
  const index = ytllIndexAt(groups, ms)
  if (index < 0) return []
  const last = groups[index]
  const next = groups[index + 1]
  const stay = last.end + (late ? Math.max(12, linger) : linger) * 1000
  // An answer can be over in half a second. It stays until there was time to read it.
  const until = Math.max(stay, last.start + ytllReading(last))
  if (ms > Math.max(last.end, Math.min(until, next && !late ? next.start : Infinity))) return []
  if (count > 1 && advance === "page") {
    // The server returns a moving window. Keep page boundaries tied to a
    // subtitle, even when older entries disappear from the front of that window.
    const anchor = pageStart === null ? -1 : ytllIndexAt(groups, pageStart)
    const offset = groups[anchor]?.start === pageStart ? anchor : 0
    const first = offset + Math.floor((index - offset) / count) * count
    let from = index
    let to = index + 1
    while (from > Math.max(0, first) && groups[from].start - groups[from - 1].end < 25000) from--
    while (to < Math.min(groups.length, first + count) && groups[to].start - groups[to - 1].end < 25000) to++
    return groups.slice(from, to)
  }
  let from = Math.max(0, index - count + 1)
  while (from > 0 && from > index - 2 && ms < groups[from - 1].start + ytllReading(groups[from - 1])) from--
  return groups.slice(from, index + 1).filter((cue) => ms - cue.end < 25000)
}

/** Buttons on YouTube live in two shadow roots. Their labels stay available to keyboard and screen reader users. */
function ytllIconButton(label, icon) {
  const paths = {
    bookmark: "M6 4h12v17l-6-4-6 4z",
    listen: "M3 14v-2a9 9 0 0 1 18 0v2M3 12h4v8H5a2 2 0 0 1-2-2zM21 12h-4v8h2a2 2 0 0 0 2-2z",
    list: "M4 6h1m4 0h11M4 12h1m4 0h11M4 18h1m4 0h11",
    close: "M6 6l12 12M6 18 18 6",
    collapse: "M20 3v18M14 6l-6 6 6 6",
    fold: "M5 9l7 7 7-7",
    move: "M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3M18 9l3 3-3 3",
    subtitles: "M3 5h18v14H3zM6 12h4m3 0h5M6 15h7m3 0h2",
  }
  const button = document.createElement("button")
  button.type = "button"
  button.title = label
  button.setAttribute("aria-label", label)
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg")
  svg.setAttribute("aria-hidden", "true")
  svg.setAttribute("viewBox", "0 0 24 24")
  svg.setAttribute("width", "20")
  svg.setAttribute("height", "20")
  const path = document.createElementNS(svg.namespaceURI, "path")
  path.setAttribute("d", paths[icon])
  path.setAttribute("stroke", "currentColor")
  path.setAttribute("stroke-width", "2")
  path.setAttribute("stroke-linecap", "round")
  path.setAttribute("stroke-linejoin", "round")
  path.setAttribute("fill", "none")
  svg.append(path)
  button.append(svg)
  return button
}

/** Index of the last subtitle that has started at `ms`, or -1. */
function ytllIndexAt(cues, ms) {
  let low = 0
  let high = cues.length
  while (low < high) {
    const middle = (low + high) >> 1
    if (cues[middle].start <= ms) low = middle + 1
    else high = middle
  }
  return low - 1
}

function ytllClock(ms) {
  const s = Math.max(0, Math.floor(ms / 1000))
  const tail = `${String(Math.floor(s / 60) % 60).padStart(s >= 3600 ? 2 : 1, "0")}:${String(s % 60).padStart(2, "0")}`
  return s >= 3600 ? `${Math.floor(s / 3600)}:${tail}` : tail
}

function ytllNeedsAudio(state) {
  const source = state?.status?.source
  return Boolean(state?.hasVideo && (state.live || !source || /^(asr|live)/.test(source)))
}

/** Ask the local server, through the service worker. Throws with a message for the viewer. */
async function ytllApi(path, body) {
  const answer = await chrome.runtime.sendMessage({ to: "worker", type: "api", path, body })
  if (!answer) throw new Error("拡張機能の応答がありません。ページを再読み込みしてください。")
  if (answer.error) throw new Error(answer.error)
  return answer.value
}

// A seek should never count the skipped interval as something the viewer heard.
function ytllSpan(spans, pos, delta, rate) {
  const last = spans.at(-1)
  const duration = Math.round(Math.max(0, delta) * rate)
  if (last && pos >= last[1] && pos - last[1] <= duration + 450) {
    last[1] = pos
  } else {
    spans.push([Math.max(0, pos - duration), pos])
  }
}

if (typeof module !== "undefined") {
  module.exports = {
    ytllSpan,
    ytllGroup,
    ytllIndexAt,
    ytllClock,
    ytllJoin,
    ytllWidth,
    ytllVisible,
    ytllSettings,
    ytllFontSize,
    YTLL_DEFAULTS,
  }
}
