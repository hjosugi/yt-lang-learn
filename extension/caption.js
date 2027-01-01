"use strict"
// Draws subtitles the way the viewer chose. The video and the preview in the popup share this.
const YtllCaption = (() => {
  const FONTS = {
    gothic: '"YouTube Noto", Roboto, "Noto Sans CJK JP", "Noto Sans JP", sans-serif',
    ud: '"BIZ UDPGothic", "BIZ UDGothic", "UD Shin Go", "Noto Sans CJK JP", sans-serif',
    round: '"Zen Maru Gothic", "Kosugi Maru", "Rounded Mplus 1c", "Hiragino Maru Gothic ProN", ui-rounded, sans-serif',
    mincho: '"Noto Serif CJK JP", "Noto Serif JP", "Hiragino Mincho ProN", "Yu Mincho", serif',
  }

  const CSS = `
    .captions { display: grid; grid-template-columns: minmax(0, 1fr); justify-items: center; gap: .3em; width: max-content;
      max-width: min(var(--caption-width), calc(100% - 16px));
      text-align: center; font-family: var(--font); font-weight: var(--weight); line-height: 1.4; }
    .cue { pointer-events: auto; box-sizing: border-box; max-width: 100%; padding: .2em .65em .25em; border-inline-start: .16em solid var(--voice, transparent);
      border-radius: .16em; background: var(--box); text-shadow: var(--edge); user-select: text; cursor: text;
      overflow-wrap: anywhere; text-wrap: balance; word-break: auto-phrase; }
    .cue[aria-current] { outline: .08em solid var(--source); outline-offset: -.08em; }
    .cue.past { opacity: .82; }
    .who, .draft { font-size: max(12px, .72em); font-weight: 700; line-height: 1.5; }
    .who { color: var(--voice); }
    .draft { margin-inline-end: .5em; white-space: nowrap; }
    .source { color: var(--source); }
    .target { color: var(--target); }
    .dash::before { content: "– " / ""; }
    .timed-word { cursor: pointer; }
    .timed-word:hover { text-decoration: underline; text-underline-offset: .12em; }
    .fill .speaking { background: var(--mark); color: var(--on-mark); border-radius: .14em;
      box-shadow: 0 0 0 .06em var(--mark); text-shadow: none; }
    .underline .speaking { text-decoration: underline .12em var(--mark); text-underline-offset: .16em; }
    .color .speaking { color: var(--mark); }
    .target.veiled { visibility: hidden; }
    .paused .target.veiled, .cue:hover .target.veiled { visibility: visible; }`

  const channels = (hex) => [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16))

  function luminance(hex) {
    const [r, g, b] = channels(hex).map((value) => {
      const c = value / 255
      return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
    })
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }

  function contrast(one, other) {
    const [low, high] = [luminance(one), luminance(other)].sort((a, b) => a - b)
    return (high + 0.05) / (low + 0.05)
  }

  /** Put the chosen look on the element that holds the subtitles. */
  function dress(stack, settings) {
    const { boxColor, boxOpacity, highlightColor } = settings
    const edge = `0 0 .12em ${boxColor}, 0 0 .12em ${boxColor}, 0 0 .2em ${boxColor}`
    const values = {
      "--caption-width": `${settings.captionWidth}%`,
      "--font": FONTS[settings.font] ?? `${JSON.stringify(settings.font)}, ${FONTS.gothic}`,
      "--weight": settings.weight,
      "--source": settings.sourceColor,
      "--target": settings.targetColor,
      "--box": `rgb(${channels(boxColor).join(" ")} / ${boxOpacity}%)`,
      // A thin box lets the picture through, so the letters get an edge in its colour instead.
      "--edge": boxOpacity < 70 ? edge : "none",
      "--mark": highlightColor,
      "--on-mark": contrast(highlightColor, "#ffffff") >= 4.5 ? "#ffffff" : "#0f0f0f",
      // Which of its two shades a voice gets.
      "color-scheme": luminance(boxColor) > 0.3 ? "light" : "dark",
    }
    for (const [name, value] of Object.entries(values)) stack.style.setProperty(name, value)
    for (const name of ["fill", "underline", "color"]) {
      stack.classList.toggle(name, settings.highlight === name)
    }
  }

  function line(kind, text, lang) {
    const node = document.createElement("div")
    node.className = kind
    node.textContent = text
    node.dir = "auto"
    if (lang) node.lang = lang
    return node
  }

  /** One subtitle. `clock` lights up the spoken word, when its times are known. */
  function build(cue, settings, { lang = "", target = "", names = {}, past = false } = {}) {
    const node = document.createElement("div")
    node.className = past ? "cue past" : "cue"
    let clock = null
    const lines = []
    // Without a translation the original is better than an empty screen.
    if (settings.source || !cue.tr) {
      const source = line("source", cue.text, lang)
      source.cue = cue
      if (settings.highlight !== "none" && !past && cue.words?.length) {
        clock = YtllTime.paint(source, cue.text, cue.words)
      }
      lines.push(source)
    }
    if (settings.target && cue.tr) {
      const translation = line("target", cue.tr, target)
      if (cue.draft) {
        const label = document.createElement("span")
        label.className = "draft"
        label.lang = "ja"
        label.textContent = "仮訳"
        translation.prepend(label)
      }
      if (settings.hideTarget && settings.source) translation.classList.add("veiled")
      lines.push(translation)
    }
    if (settings.order === "target") lines.reverse()
    const name = settings.speaker ? names[cue.speaker] : ""
    if (name) YtllVoice.paint(node, cue.speaker)
    if (cue.turn) {
      if (name) node.append(line("who", name))
      // The usual sign for another person where nobody knows who it is.
      else for (const each of lines) each.classList.add("dash")
    }
    node.append(...lines)
    return { node, clock }
  }

  return { CSS, FONTS, build, contrast, dress }
})()
if (typeof module !== "undefined") module.exports = YtllCaption
