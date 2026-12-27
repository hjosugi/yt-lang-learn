// Used by the content script, the popup and the side panel.
"use strict"

const YTLL_DEFAULTS = {
  on: true,
  show: "both", // both | source | target
  order: "source", // which language is on top
  length: "standard", // short | standard | long: how much text makes one subtitle
  count: 1, // how many subtitles are visible at once
  linger: 1.5, // seconds a subtitle stays after it was spoken
  size: 100, // percent
  bottom: 9, // percent of the player's height below the subtitles
  highlight: true, // underline the spoken word when a timing is available
  hideTarget: false, // show the translation only while paused or pointed at
}

// Neighbouring subtitles are joined while the result stays under both limits.
const YTLL_LENGTHS = {
  short: { chars: 0, ms: 0 },
  standard: { chars: 84, ms: 7000 },
  long: { chars: 190, ms: 15000 },
}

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

/**
 * Join subtitles to the length the viewer chose. A pause of a second or more, or a neighbour
 * whose translation is not ready yet, always starts a new one.
 */
function ytllGroup(cues, length) {
  const limit = YTLL_LENGTHS[length] ?? YTLL_LENGTHS.standard
  const groups = []
  for (const cue of cues) {
    const last = groups.at(-1)
    if (
      last &&
      cue.start - last.end < 1000 &&
      cue.end - last.start <= limit.ms &&
      ytllWidth(last.text) + ytllWidth(cue.text) <= limit.chars &&
      Boolean(last.tr) === Boolean(cue.tr)
    ) {
      last.text = ytllJoin(last.text, cue.text)
      if (cue.words?.length) {
        const offset = Array.from(last.text).length - Array.from(cue.text).length
        last.words = (last.words || []).concat(
          cue.words.map(([a, b, s, e]) => [a, b, s + offset, e + offset]),
        )
      }
      last.tr = ytllJoin(last.tr, cue.tr)
      last.end = Math.max(last.end, cue.end)
    } else {
      groups.push({
        start: cue.start,
        end: cue.end,
        text: cue.text,
        tr: cue.tr,
        ...(cue.words ? { words: cue.words } : {}),
      })
    }
  }
  return groups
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

/** Ask the local server, through the service worker. Throws with a message for the viewer. */
async function ytllApi(path, body) {
  const answer = await chrome.runtime.sendMessage({ to: "worker", type: "api", path, body })
  if (!answer) throw new Error("拡張機能から応答がありません")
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
  module.exports = { ytllSpan, ytllGroup, ytllIndexAt, ytllClock, ytllJoin, ytllWidth, YTLL_DEFAULTS }
}
