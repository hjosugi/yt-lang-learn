"use strict"

// Caption offsets are Unicode code points, independent of UTF-16 surrogate pairs.
// Use the media clock. Slow playback, seeks and pauses need no special timing math.
const YtllTime = (() => {
  function paint(root, text, words = [], emphasis = "") {
    const chars = Array.from(text)
    const fold = (value) => value.toLowerCase().replace(/[‘’]/g, "'")
    const from = emphasis ? fold(text).indexOf(fold(emphasis)) : -1
    const start = from < 0 ? -1 : Array.from(text.slice(0, from)).length
    const end = start < 0 ? -1 : start + Array.from(emphasis).length
    const pieces = document.createDocumentFragment()
    let at = 0,
      active = null
    const timed = []
    function add(stop, word = null) {
      if (stop <= at) return
      const item = word ? document.createElement("span") : pieces
      if (word) {
        item.className = "timed-word"
        item.dataset.start = word[0]
        timed.push({ start: word[0], end: word[1], node: item })
        pieces.append(item)
      }
      if (start >= stop || end <= at) item.append(chars.slice(at, stop).join(""))
      else {
        const mark = document.createElement("mark")
        mark.textContent = chars.slice(Math.max(at, start), Math.min(end, stop)).join("")
        item.append(
          chars.slice(at, Math.max(at, start)).join(""),
          mark,
          chars.slice(Math.min(stop, end), stop).join(""),
        )
      }
      at = stop
    }
    for (const word of words) {
      if (word[2] < at || word[3] > chars.length || word[3] <= word[2]) continue
      add(word[2])
      add(word[3], word)
    }
    add(chars.length)
    root.replaceChildren(pieces)
    return (ms) => {
      const now = timed.findLast((w) => w.start <= ms && ms < w.end)?.node
      if (active === now) return
      active?.classList.remove("speaking")
      now?.classList.add("speaking")
      active = now
    }
  }

  return { paint }
})()
if (typeof module !== "undefined") module.exports = YtllTime
