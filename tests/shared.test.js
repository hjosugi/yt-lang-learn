const test = require("node:test")
const assert = require("node:assert")
const { ytllGroup, ytllIndexAt, ytllClock } = require("../extension/shared.js")

const cue = (start, end, text, tr = "") => ({ start, end, text, tr })

test("the chosen length decides how much is joined", () => {
  const cues = Array.from({ length: 12 }, (_, i) =>
    cue(i * 2000, i * 2000 + 1900, "eight words are in this line right now", "訳"),
  )
  const count = (length) => ytllGroup(cues, length).length
  assert.equal(count("short"), 12)
  assert.ok(count("long") < count("standard") && count("standard") < count("short"))
})

test("pauses and missing translations are never joined over", () => {
  assert.equal(ytllGroup([cue(0, 500, "a", "あ"), cue(1600, 2000, "b", "い")], "long").length, 2)
  assert.equal(ytllGroup([cue(0, 500, "a", "あ"), cue(600, 900, "b")], "long").length, 2)
})

test("joining keeps both languages and leaves the input alone", () => {
  const cues = [cue(0, 500, "I would", "私は"), cue(500, 900, "go", "行く")]
  assert.deepEqual(ytllGroup(cues, "long"), [cue(0, 900, "I would go", "私は行く")])
  assert.equal(cues[0].text, "I would")
})

test("the subtitle at a time", () => {
  const cues = [cue(1000, 2000, "a"), cue(3000, 4000, "b")]
  assert.deepEqual(
    [0, 1000, 2500, 3000, 9000].map((ms) => ytllIndexAt(cues, ms)),
    [-1, 0, 0, 1, 1],
  )
})

test("clock", () => assert.deepEqual([ytllClock(65000), ytllClock(3665000)], ["1:05", "1:01:05"]))

test("played spans stay separate after seeking and coalesce under speed changes", () => {
  const { ytllSpan } = require("../extension/shared.js")
  const spans = []
  ytllSpan(spans, 1000, 0, 1)
  ytllSpan(spans, 1200, 200, 1)
  ytllSpan(spans, 1600, 200, 2)
  ytllSpan(spans, 49000, 200, 1)
  ytllSpan(spans, 200, 200, 0.8)
  assert.deepEqual(spans, [
    [1000, 1600],
    [48800, 49000],
    [40, 200],
  ])
})

test("joining carries real word offsets across emoji, spaces and CJK", () => {
  const left = { ...cue(0, 1000, "🎥 Okay"), words: [[200, 800, 2, 6]] }
  const right = { ...cue(1000, 2000, "go"), words: [[1100, 1900, 0, 2]] }
  const merged = ytllGroup([left, right], "long")[0]
  assert.equal(merged.text, "🎥 Okay go")
  assert.deepEqual(merged.words, [
    [200, 800, 2, 6],
    [1100, 1900, 7, 9],
  ])
  assert.deepEqual(right.words, [[1100, 1900, 0, 2]])
  const japanese = ytllGroup(
    [cue(0, 210, "朝"), { ...cue(210, 600, "です"), words: [[210, 600, 0, 2]] }],
    "standard",
  )[0]
  assert.deepEqual(japanese.words, [[210, 600, 1, 3]])
})

test("a sentence is one subtitle, and nobody finishes another person's", () => {
  const texts = (cues) => ytllGroup(cues, "sense").map((group) => group.text)
  assert.deepEqual(
    texts([cue(0, 900, "I would like"), cue(900, 1800, "to go."), cue(1800, 2900, "But it is getting late.")]),
    ["I would like to go.", "But it is getting late."],
  )
  assert.deepEqual(texts([cue(0, 400, "Yeah."), cue(500, 900, "Right.")]), ["Yeah. Right."])
  assert.deepEqual(texts([cue(0, 400, "I think"), { ...cue(400, 900, "no way"), turn: true }]), [
    "I think",
    "no way",
  ])
  const voices = ytllGroup(
    [
      { ...cue(0, 400, "I think"), speaker: 1 },
      { ...cue(400, 700, "it is"), speaker: 1 },
      { ...cue(700, 900, "no"), speaker: 2 },
    ],
    "long",
  )
  assert.deepEqual(
    voices.map((group) => [group.text, group.speaker, group.turn]),
    [
      ["I think it is", 1, true],
      ["no", 2, true],
    ],
  )
})

test("a short answer stays until it was read, a normal one leaves on time", () => {
  const { ytllVisible } = require("../extension/shared.js")
  const cues = [cue(0, 3000, "Long before that."), cue(3000, 3400, "No."), cue(3400, 6000, "He lagged again.")]
  const at = (ms, late) => ytllVisible(cues, ms, { count: 1, linger: 1.5 }, late).map((c) => c.start)
  assert.deepEqual(at(3100), [3000])
  assert.deepEqual(at(3600), [3000, 3400])
  assert.deepEqual(at(4800), [3400])
  assert.deepEqual(at(7600), [])
  assert.deepEqual(at(12000, true), [3400])
})

test("settings of an older version keep their meaning", () => {
  const { ytllSettings } = require("../extension/shared.js")
  const old = ytllSettings({ show: "source", highlight: true, length: "long" })
  assert.deepEqual([old.source, old.target, old.highlight, old.length], [true, false, "fill", "long"])
  assert.equal(ytllSettings({ highlight: false }).highlight, "none")
  assert.equal("show" in old, false)
  assert.equal(ytllSettings(undefined).length, "sense")
  assert.equal(old.captionWidth, 96)
  assert.equal(ytllSettings({ captionWidth: 72, listWidth: 412 }).captionWidth, 72)
  assert.equal(ytllSettings({ listWidth: 412 }).listWidth, 412)
})

test("pages stay put until the next group, including seeks and a partial last page", () => {
  const { ytllVisible, ytllSettings } = require("../extension/shared.js")
  const cues = Array.from({ length: 8 }, (_, i) => cue(2000 * i, 2000 * i + 1800, String(i)))
  const options = ytllSettings({ count: 3 })
  const at = (ms, start = null, window = cues) =>
    ytllVisible(window, ms, options, false, start).map((c) => c.text).join("")
  assert.equal(at(-1), "")
  for (const ms of [0, 2200, 5999]) assert.equal(at(ms), "012")
  assert.equal(at(6000), "345")
  assert.equal(at(12500), "67")
  assert.equal(at(2500, 12000), "012")
  assert.equal(at(9000, 6000, cues.slice(2)), "345")
  assert.equal(at(18000), "")
  options.count = 2
  assert.equal(at(4000), "23")
  options.advance = "line"
  assert.equal(at(4000), "12")
  options.advance = "page"
  assert.equal(at(100, null, [cues[0], cue(60000, 63000, "later")]), "0")
})

test("every voice can be read on both grounds", () => {
  const { COLORS } = require("../extension/voices.js")
  const { contrast } = require("../extension/caption.js")
  for (const [light, dark] of COLORS) {
    assert.ok(contrast(light, "#ffffff") >= 4.5 && contrast(light, "#fff2f2") >= 4.5, light)
    assert.ok(contrast(dark, "#080808") >= 4.5 && contrast(dark, "#371d23") >= 4.5, dark)
  }
})

test("only the translation is displayed while a better version is on its way", (t) => {
  const { build } = require("../extension/caption.js")
  const original = global.document
  t.after(() => {
    if (original === undefined) delete global.document
    else global.document = original
  })
  global.document = {
    createElement: () => ({ append(...children) { this.children = children } }),
  }
  for (const state of [{ updating: true }, { draft: true }, {}]) {
    const data = { ...cue(0, 1200, "Another round?", "もう一戦？"), ...state }
    const { node } = build(data, { source: true, target: true })
    assert.deepEqual(node.children.map(line => line.textContent), [data.text, data.tr])
  }
})

test("keep provisional text distinct from final translations and out of the saved wording", () => {
  const first = { ...cue(0, 1000, "More", "もう"), updating: true }
  const next = { ...cue(1000, 2000, "shots!", "一杯！"), updating: true }
  const done = cue(2000, 3500, "Yes.", "はい。")
  assert.deepEqual(ytllGroup([first, next, done], "long"), [
    { ...cue(0, 2000, "More shots!", "もう一杯！"), updating: true },
    done,
  ])
})

test("sense keeps full-length replies on their own clock, even without speaker labels", () => {
  const lines = [cue(0, 4000, "We got a puppy, too."), cue(4000, 8000, "You did?")]
  assert.deepEqual(ytllGroup(lines, "sense"), lines)
})
