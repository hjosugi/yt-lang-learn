"use strict"
// One colour for each voice, on a light and on a dark ground. The name always stands next to it.
const YtllVoice = (() => {
  const COLORS = [
    ["#0a5fa8", "#8ecbff"],
    ["#9a4a00", "#ffb77a"],
    ["#1c6b34", "#8fe0a4"],
    ["#a3246b", "#ff9fd0"],
    ["#6440b5", "#c9b6ff"],
    ["#006a6a", "#7fe0dc"],
  ]

  function paint(node, speaker) {
    if (!speaker) return node.style.removeProperty("--voice")
    const [light, dark] = COLORS[(speaker - 1) % COLORS.length]
    node.style.setProperty("--voice", `light-dark(${light}, ${dark})`)
  }

  return { COLORS, paint }
})()
if (typeof module !== "undefined") module.exports = YtllVoice
