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
    // Set a persistent preference through the web page. No recording is in progress.
    const settings = await context.newPage()
    await settings.goto("http://127.0.0.1:" + port + "/#settings/audio")
    const preference = settings.locator("#set-capture_provider")
    await preference.waitFor()
    assert.equal(await preference.inputValue(), "local")
    // Hold two completed writes until the third reply has updated the form.
    const held = []
    await settings.route("**/api/settings", async route => {
      const response = await route.fetch()
      if ("asr" in route.request().postDataJSON()) return route.fulfill({response})
      held.push(() => route.fulfill({response}))
    })
    const model = settings.locator("#set-asr_model")
    const recorded = settings.locator("#set-asr")
    const ahead = settings.locator("#set-asr_ahead_min")
    await preference.selectOption("openai")
    await model.selectOption("tiny")
    for (let i = 0; i < 100 && held.length < 2; i++) await settings.waitForTimeout(25)
    assert.equal(held.length, 2)
    await recorded.selectOption("ahead")
    await ahead.waitFor()
    for (const release of held.reverse()) await release()
    await settings.waitForFunction(() =>
      !document.querySelector("#set-asr_model").disabled && !document.querySelector("#set-capture_provider").disabled)
    assert.ok(await ahead.isVisible())
    assert.equal(await settings.locator("#audio-settings .saved-field").innerText(), "録画の字幕作成をオンにしました。")
    assert.match(await settings.locator("#asr-model-note").innerText(), /tiny/)
    await settings.unroute("**/api/settings")
    await ahead.fill("17")
    await ahead.press("Tab")
    await settings.locator("#audio-settings .saved-field").filter({hasText: "範囲"}).waitFor()
    await ahead.fill("")
    await ahead.press("Tab")
    assert.equal(await ahead.inputValue(), "17")
    assert.equal(await settings.locator("#audio-settings .saved-field").count(), 0)
    await recorded.selectOption("off")
    await settings.getByText("録画の字幕作成をオフにしました。").waitFor()
    assert.ok(await ahead.isHidden())
    await settings.reload()
    await preference.waitFor()
    assert.equal(await preference.inputValue(), "openai")
    await settings.route("**/api/settings", route => route.fulfill({
      status: 500, json: {error: "試験中の書き込み失敗"},
    }), {times: 1})
    await preference.selectOption("local")
    await settings.locator("#audio-settings .failed").waitFor()
    assert.equal(await preference.inputValue(), "openai")
    assert.equal(await settings.locator("#audio-settings .saved-field").count(), 0)
    const menu = await context.newPage()
    const openMenu = async () => {
      await menu.goto(new URL("/menu.html", worker.url()).href)
      await menu.locator('#server-state[data-state="up"]').waitFor()
      await menu.evaluate(async videoId => {
        window.currentVideo = videoId
        chrome.tabs.sendMessage = async () => ({
          videoId:window.currentVideo, hasVideo:true, status:{messages:{}}, live:true,
        })
        await refresh()
      }, video)
    }
    await openMenu()
    const choice = menu.getByRole("combobox", {name:"今回の認識先"})
    assert.equal(await choice.inputValue(), "openai")
    await menu.getByRole("button", {name:"OpenAI に送信して開始"}).waitFor()
    await choice.selectOption("local")
    await menu.evaluate(async () => { await refresh(); await checkConnection() })
    assert.equal(await choice.inputValue(), "local")
    assert.equal(await menu.locator("#api-live").isHidden(), true)
    await menu.evaluate(async () => { window.currentVideo = "bb000000000"; await refresh() })
    assert.equal(await choice.inputValue(), "openai")
    await menu.evaluate(async () => { apiAvailable = false; showApiChoice() })
    assert.ok(await choice.isHidden())
    assert.equal(await menu.locator("#capture").innerText(), "このPCで開始")
    await menu.close()
    assert.equal((await call("/api/usage/speech")).today.calls, 0)
    await settings.close()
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
