const test = require("node:test")
const assert = require("node:assert")
const { ytllGroup, ytllIndexAt, ytllClock } = require("../extension/shared.js")

const cue = (start, end, text, tr = "") => ({ start, end, text, tr })

test("the chosen length decides how much is joined", () => {
  const cues = Array.from({ length: 12 }, (_, i) => cue(i * 2000, i * 2000 + 1900, "eight words are in this line right now", "訳"))
  const count = length => ytllGroup(cues, length).length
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
  assert.deepEqual([0, 1000, 2500, 3000, 9000].map(ms => ytllIndexAt(cues, ms)), [-1, 0, 0, 1, 1])
})

test("clock", () => assert.deepEqual([ytllClock(65000), ytllClock(3665000)], ["1:05", "1:01:05"]))
