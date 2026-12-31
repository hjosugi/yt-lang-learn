const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const vm = require("node:vm")
const source = (name) => fs.readFileSync(require.resolve("../extension/" + name + ".js"), "utf8")
const videoId = "abcd1234567"

test("loading the same video keeps the stream, navigation to another video ends it", async () => {
  const ignore = { addListener: () => {} }
  let updated, capture, stops = 0
  const chrome = {
    runtime: { onMessage: ignore, onStartup: ignore, getContexts: async () => [] },
    tabs: { onUpdated: { addListener: fn => updated = fn }, onRemoved: ignore, sendMessage: async () => {} },
    storage: { session: { get: async () => ({ capture }), remove: async () => { capture = null; stops++ } } },
    sidePanel: { setOptions: async () => {} },
    action: { setBadgeText: async () => {}, setTitle: async () => {} },
    commands: { onCommand: ignore },
  }
  vm.runInNewContext(source("background"), { chrome, URL })
  const url = "https://www.youtube.com/watch?v=" + videoId
  capture = { tabId: 3, videoId }
  for (let i = 0; i < 100; i++) {
    await updated(3, {status: "loading"}, {url})
    await updated(3, {url: url + "&t=" + i}, {url})
    await updated(7, {url: "https://www.youtube.com/"}, {})
  }
  assert.equal(stops, 0)
  await updated(3, {url: "https://www.youtube.com/live/xyz98765432"}, {url})
  assert.equal(stops, 1)
  capture = { tabId: 3, videoId }
  await updated(3, {status: "loading"}, {})
  assert.equal(stops, 2)
})

test("capture resumes after a pause or a stale playhead and retries only the original audio", async () => {
  const sent = []
  let wall = 100000, receive
  const context = vm.createContext({
    chrome: { runtime: { onMessage: { addListener: fn => receive = fn } } },
    Date: { now: () => wall }, AbortSignal,
    setTimeout: fn => fn(),
    fetch: async (url, {body}) => {
      sent.push([url, body])
      if (sent.length === 1) throw new Error("temporary outage")
      return { ok: true, status: 200 }
    },
  })
  vm.runInContext(source("offscreen") + `
    recording = {speaker:{}, context:{}}
    tabId = 3
    videoId = "${videoId}"
    this.block = () => onBlock(new Float32Array(800).fill(0.2))`, context)
  function report(playing, id=videoId) {
    receive({to:"recorder",type:"player",videoId:id, player:{playing,wall,t:wall-50000,rate:1}}, {tab:{id:3}})
  }
  const run = async (n, active=true, id=videoId) => {
    for (let i=0; i<n; i++) {
      if (i%20===0 && active!==null) report(active,id)
      wall += 50
      context.block()
    }
    await new Promise(resolve => setImmediate(resolve))
  }
  await run(80)
  assert.equal(sent.length,2)
  assert.equal(sent[0][0], sent[1][0])
  assert.equal(sent[0][1], sent[1][1])
  await run(200,false)
  assert.equal(sent.length,2)
  await run(80)
  assert.equal(sent.length,3)
  await run(500,null)
  const stale = sent.length
  await run(500,null)
  await run(500,true,"xxx99999999")
  assert.equal(sent.length,stale)
  await run(20*60*6)
  assert.equal(sent.length,stale+90)
})
