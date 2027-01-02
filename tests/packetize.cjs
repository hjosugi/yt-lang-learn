"use strict"
// Feed the extension's recorder 50 ms mono blocks on a virtual clock, with no playback or HTTP.
const fs = require("node:fs")
const path = require("node:path")
const vm = require("node:vm")
const assert = require("node:assert/strict")
const context = vm.createContext({
  chrome: { runtime: { onMessage: { addListener() {} } } },
  crypto: require("node:crypto"),
  Date: { now: () => wall },
  write(query, pcm) {
    const header = Buffer.alloc(8)
    header.writeUInt32LE(Number(new URLSearchParams(query).get("start")))
    header.writeUInt32LE(pcm.byteLength, 4)
    process.stdout.write(header)
    process.stdout.write(Buffer.from(pcm.buffer))
  },
})
let wall = 0
vm.runInContext(fs.readFileSync(path.join(__dirname, "../extension/offscreen.js"), "utf8"), context)
const capture = vm.runInContext(`(block, now) => {
  videoId = "sample"
  deliver = (id, query, pcm) => write(query, pcm)
  player = {playing: true, wall: now, t: now, rate: 1}
  if (block) onBlock(block)
  else send()
}`, context)
const input = fs.readFileSync(0)
assert.equal(input.length % (800 * 4), 0)
const samples = new Float32Array(input.buffer, input.byteOffset, input.length / 4)
for (let start = 0; start < samples.length; start += 800) {
  wall += 50
  capture(samples.subarray(start, start + 800), wall)
}
capture(null, wall)
