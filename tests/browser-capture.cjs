"use strict"
// Launch a real extension against the test server. Feed sample blocks directly
// into its recorder without creating a media stream or accessing audio devices.
const assert = require("node:assert/strict")
const path = require("node:path")
const { chromium } = require("playwright")
const [, , port, work] = process.argv
const extension = path.join(work, "extension")
const video = "aa000000000"
const api = "/api/videos/" + video

async function run() {
  const context = await chromium.launchPersistentContext(path.join(work, "profile"), {
    headless: true,
    channel: "chromium",
    ...(process.env.YTLL_CHROME ? { executablePath: process.env.YTLL_CHROME } : {}),
    args: ["--mute-audio", "--disable-extensions-except=" + extension, "--load-extension=" + extension,
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"],
  })
  try {
    const worker = context.serviceWorkers()[0] || await context.waitForEvent("serviceworker")
    const call = async (route, body) => {
      const result = await worker.evaluate(([url, data]) => request(url, data), [route, body])
      assert.equal(result.error, undefined)
      return result.value
    }
    const recorder = await context.newPage()
    await recorder.goto(new URL("/offscreen.html", worker.url()).href)
    const id = await worker.evaluate(() => crypto.randomUUID())
    await recorder.evaluate(({ video, id }) => {
      videoId = video
      session = id
      recording = {} // enable retries without opening a sound device
      const post = window.fetch.bind(window)
      window.attempts = []
      window.fetch = async (url, init) => {
        const response = await post(url, init)
        window.attempts.push([url, response.status])
        // The server accepted the first block but its reply got lost.
        if (window.attempts.length === 1) throw new Error("lost response")
        return response
      }
      let now = 100000
      Date.now = () => now
      window.feed = (start) => {
        player = { playing:true, t:start, wall:now, rate:1 }
        for (let i = 0; i < 80; i++) {
          now += 50
          onBlock(new Float32Array(800).fill(0.125))
        }
      }
    }, {video, id})
    const feed = async (ms, total) => {
      await recorder.evaluate(ms => window.feed(ms), ms)
      await recorder.waitForFunction(n => window.attempts.length >= n, total)
    }
    const page = await context.newPage()
    await page.goto("http://127.0.0.1:" + port + "/#settings/usage")
    const meter = page.locator(".speech-usage")
    await meter.waitFor()
    assert.ok((await call(api + "/speech", {session:id, start:true})).ok)
    await feed(0, 2)
    const attempts = await recorder.evaluate(() => window.attempts)
    assert.equal(attempts[0][1], 200)
    assert.deepEqual(attempts[0], attempts[1])
    assert.equal(new URL(attempts[0][0]).searchParams.get("session"), id)
    assert.ok(new URL(attempts[0][0]).searchParams.get("delivery"))
    // An explicit rejection falls back to local recognition for the entire session.
    await feed(4000, 3)
    await feed(8000, 4)
    const usage = await page.waitForFunction(async () => {
      const r = await fetch("/api/usage/speech", {headers:{"X-YTLL":"1"}})
      const data = await r.json()
      return data.today.local_seconds >= 8 && data.today
    }, null, { timeout:10000, polling:100 })
    assert.deepEqual(await usage.jsonValue(), {
      local_seconds:8, api_seconds:4, calls:1, usd:0.0003, failed:1, unconfirmed:0, pending_seconds:0,
    })
    assert.ok((await call(api + "/speech", {session:id, start:false})).ok)
    await page.getByRole("button", {name:"使用量を更新"}).click()
    await meter.getByText("0.0003米ドル", {exact:true}).first().waitFor()
    assert.equal(await meter.getByText("8秒", {exact:true}).count(), 2)
    assert.equal(await meter.getByText("4秒", {exact:true}).count(), 2)
    await page.reload()
    await meter.getByText("API 失敗", {exact:true}).waitFor()
    console.log("Extension PCM, lost reply, API fallback and usage after reload OK")
  } finally {
    await context.close()
  }
}
run().catch(error => { console.error(error); process.exitCode = 1 })
