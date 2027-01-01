"use strict"
// Run through scripts/check_browser.py. How subtitles look, where the list goes, and the themes.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { chromium } = require("playwright")
const [, , port, work] = process.argv
const origin = "http://127.0.0.1:" + port
const extension = path.join(work, "extension")
const out = process.env.YTLL_SHOTS
const vid = "aa000000000"

async function screen(page, label) {
  if (!out) return
  fs.mkdirSync(out, { recursive: true })
  await page.screenshot({ path: path.join(out, "look-" + label + ".png") })
}

async function checkPlans(web, url, ext) {
  const context = web.context()
  let state = "normal"
  const calls = []
  let delay
  await context.route("**/api/usage", async (route) => {
    if (state === "offline") return route.abort()
    if (route.request().method() === "GET") {
      const installed = state === "empty" ? [] : ["claude", "codex"]
      const ai = state === "soon" ? "local" : state === "full" ? "auto" : ["empty", "off"].includes(state) ? "off" : "codex"
      return route.fulfill({ json: { translation: { ai }, installed } })
    }
    const { provider } = route.request().postDataJSON()
    calls.push(provider)
    if (provider === "claude" && delay) await delay
    if (state === "error" || provider === "codex" && state === "normal")
      return route.fulfill({ json: { error: "使用率を取得できません。ログインを確認してください。" } })
    const checked_at = Math.floor(Date.now() / 1000)
    const windows = provider === "codex"
      ? [{ label: "週間", used: 100, reset: checked_at + 50000 }]
      : [{ label: "5時間", used: 12, reset: checked_at + (state === "soon" ? 2 : 10000) },
         { label: "週間", used: 42.5, reset: checked_at + 86400 }]
    return route.fulfill({ json: { checked_at, windows, plan: provider === "codex" ? "Pro" : "Max" } })
  })
  await web.goto(origin + "/#settings")
  await web.reload()
  const section = web.locator(".usage")
  await section.waitFor()
  const audio = web.locator("#audio-settings")
  await audio.getByRole("heading", {name:"音声認識の使用量"}).waitFor()
  await audio.locator(".speech-usage").getByText("このPC（無料）").waitFor()
  assert.match(await audio.locator("#asr-model-note").innerText(), /SenseVoice/)
  const meter = audio.getByRole("button", {name:"使用量を更新"})
  let finishUsage
  const waiting = new Promise(resolve => finishUsage = resolve)
  const usagePath = "**/api/usage/speech"
  await web.route(usagePath, async route => {
    await waiting
    await route.abort()
  })
  await meter.click()
  await audio.getByText("使用量を確認中…").waitFor()
  assert.ok(await meter.isDisabled())
  finishUsage()
  await audio.getByText(/前回の値を表示/).waitFor()
  assert.ok(await audio.locator(".speech-usage").isVisible())
  await web.unroute(usagePath)
  await meter.click()
  await audio.getByText(/前回の値を表示/).waitFor({state:"detached"})
  assert.deepEqual(calls, [])
  assert.equal(await web.locator("nav.jump").count(), 0)
  await section.getByRole("button", { name: "使用率を確認" }).click()
  await section.getByText("残り57.5%").waitFor()
  assert.deepEqual(calls.sort(), ["claude", "codex"])
  assert.match(await section.innerText(), /12% 使用/)
  assert.match(await section.innerText(), /ログイン/)
  assert.doesNotMatch(await section.innerText(), /トークン/)
  // Switching translation in another tab updates the saved selection without a quota call.
  const other = await context.newPage()
  await other.route("**/api/translation/status", (route) => route.fulfill({ json: { state: { codex: "signed_in" } } }))
  await other.goto(origin + "/#settings/translation")
  const method = other.locator("#set-ai")
  await method.selectOption("codex")
  state = "off"
  await method.selectOption("off")
  await section.getByText(/翻訳はオフ/).waitFor()
  assert.equal(await web.locator("#set-ai").inputValue(), "off")
  assert.equal(calls.length, 2)
  // A different draft in this tab must survive a remote change.
  await web.locator("#set-ai").selectOption("claude")
  state = "normal"
  await section.getByRole("button", { name: "使用率を更新" }).click()
  await section.getByText(/翻訳に設定中/).waitFor()
  assert.equal(await web.locator("#set-ai").inputValue(), "claude")
  await web.getByText(/現在の設定は「Codex」/).waitFor()
  const prior = calls.length
  state = "full"
  await other.goto(url)
  await other.locator(".usage").getByText(/上限に到達/).waitFor()
  await section.getByText(/上限に到達/).waitFor()
  assert.equal(calls.length, prior + 2)
  await other.close()
  await web.goto(url)
  await section.getByText(/上限に到達/).waitFor()
  assert.match(await section.innerText(), /最初に使用/)
  assert.match(await section.innerText(), /自動切り替え先/)
  await screen(web, "plans")
  // A repeat click refreshes this tab, without leaving an old balance next to it.
  const menu = await context.newPage()
  await menu.goto(ext + "/menu.html")
  await Promise.all([web.waitForEvent("load"), menu.getByRole("link", { name: "プランの使用率" }).click()])
  await section.getByText(/上限に到達/).waitFor()
  assert.equal(context.pages().filter((page) => page.url() === url).length, 1)
  await menu.close()
  // Move to translation settings while one CLI is still checking its plan.
  let release
  delay = new Promise((resolve) => release = resolve)
  await section.getByRole("button", { name: "使用率を更新" }).click()
  await section.getByText(/上限に到達/).waitFor()
  assert.equal(await section.getByRole("button", { name: "確認中…" }).count(), 1)
  const beforeSwitch = calls.length
  await section.getByRole("link", { name: "翻訳の設定" }).click()
  await web.locator("#set-ai").waitFor()
  await section.getByText(/上限に到達/).waitFor()
  await web.locator("#set-ai").selectOption("codex")
  await web.getByText(/Codex の週間枠は上限に到達/).waitFor()
  await web.getByRole("button", { name: "ログイン状態を更新" }).waitFor()
  release()
  await section.getByText("残り57.5%").waitFor()
  assert.equal(calls.length, beforeSwitch)
  state = "offline"
  await section.getByRole("button", { name: "使用率を更新" }).click()
  await section.getByText(/サーバーに接続できませんでした/).waitFor()
  assert.equal(await web.getByText(/上限に到達/).count(), 0)
  state = "full"
  await web.goto(url)
  await section.getByText(/上限に到達/).waitFor()
  await web.setViewportSize({ width: 320, height: 820 })
  for (const size of ["100%", "200%"]) {
    await web.evaluate((size) => document.documentElement.style.fontSize = size, size)
    assert.ok(await web.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    assert.ok(await section.getByRole("button", { name: "使用率を更新" }).evaluate((button) =>
      button.clientHeight < 2 * parseFloat(getComputedStyle(button).lineHeight)))
    await screen(web, "plans-320-" + size)
  }
  await web.evaluate(() => document.documentElement.style.fontSize = "")
  await web.setViewportSize({ width: 1180, height: 820 })
  state = "error"
  await section.getByRole("button", { name: "使用率を更新" }).click()
  await section.getByRole("button", { name: "もう一度確認" }).waitFor()
  assert.doesNotMatch(await section.innerText(), /残り|%/)
  state = "soon"
  await section.getByRole("button", { name: "もう一度確認" }).click()
  await section.getByText("残り88%").waitFor()
  assert.match(await section.innerText(), /端末内翻訳/)
  assert.doesNotMatch(await section.innerText(), /切り替え先/)
  await section.getByText(/リセット時刻を過ぎ/).waitFor()
  assert.equal(await section.getByText("残り88%").count(), 0)
  await section.getByText("残り57.5%").waitFor()
  state = "empty"
  const previous = calls.length
  await web.reload()
  await section.getByText(/確認できる翻訳サービスが/).waitFor()
  assert.equal(calls.length, previous)
  await context.unroute("**/api/usage")
}

// The parts of YouTube's page that the extension deals with.
const sample = fs.readFileSync(path.join(work, "sample.webm")).toString("base64")
const html = `<!doctype html><html lang="ja" dark><meta charset="utf-8"><title>見本 - YouTube</title>
<style>body{margin:0;background:#0f0f0f;color:#fff}#masthead-container{position:fixed;top:0;left:0;width:100%;height:56px;background:#222}
#guide{position:fixed;inset:0;z-index:2030;visibility:hidden}
#guide #contentContainer{width:240px;height:100%;background:#222;transform:translateX(-100%)}
#guide[opened] #contentContainer{visibility:visible;transform:none}
#guide a{display:block;margin-top:80px;visibility:visible}
ytd-app{display:block;padding-top:56px}#movie_player{position:relative;width:100%;aspect-ratio:16/9;background:linear-gradient(120deg,#456,#a98)}
.ytp-chrome-bottom{position:absolute;bottom:0;height:48px;width:100%;background:#0008}.ytp-autohide .ytp-chrome-bottom{opacity:0}
.danmaku{position:absolute;z-index:2147483646;bottom:8%;left:0;width:100%;font-size:40px;pointer-events:none}
.ytp-settings-menu{position:absolute;right:12px;bottom:60px;width:200px;height:200px;background:#222;z-index:60}</style>
<ytd-app><div id="masthead-container" class="ytd-app"></div><div id="movie_player" class="html5-video-player ytp-autohide"><video muted style="width:100%" src="data:video/webm;base64,${sample}"></video>
<div class="ytp-chrome-bottom"><button>再生</button>　0:02　／　0:08　　音量　　　全画面</div><div class="danmaku">流れるコメントの見本 wwwwwwwwwwwwwwwwwwwwwwwwww</div>
<div class="ytp-settings-menu" style="display:none"></div></div><div id="title"><h1>話者の見本</h1></div>
<tp-yt-app-drawer id="guide" class="ytd-app"><div id="contentContainer"><a>再生リスト</a></div></tp-yt-app-drawer></ytd-app>
</html>`

async function run() {
  const context = await chromium.launchPersistentContext(path.join(work, "profile"), {
    headless: true,
    channel: "chromium",
    ...(process.env.YTLL_CHROME ? { executablePath: process.env.YTLL_CHROME } : {}),
    args: ["--mute-audio", "--disable-extensions-except=" + extension, "--load-extension=" + extension],
    viewport: { width: 1280, height: 820 },
    locale: "ja-JP",
  })
  context.setDefaultTimeout(8000)
  const errors = []
  context.on("page", (page) => page.on("pageerror", (error) => errors.push(String(error))))
  try {
    const worker = context.serviceWorkers()[0] || (await context.waitForEvent("serviceworker"))
    const ext = worker.url().split("/background.js")[0]
    await context.route("https://www.youtube.com/**", (route) =>
      route.fulfill({ contentType: "text/html", body: html }),
    )
    await context.route("https://i.ytimg.com/**", (route) =>
      route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 320 180"><rect width="320" height="180" fill="#7a8c80"/></svg>',
      }),
    )
    const save = (values) => worker.evaluate((v) => ytllTestSave(v), values)
    await worker.evaluate(() => {
      self.ytllTestSave = async (v) => {
        const { settings } = await chrome.storage.local.get("settings")
        await chrome.storage.local.set({ settings: { ...settings, ...v } })
      }
    })
    const saved = () => worker.evaluate(async () => (await chrome.storage.local.get("settings")).settings)

    // Settings of 0.2.0 keep their meaning.
    await save({ show: "target", highlight: false, size: 100 })
    const tab = context.pages()[0]
    tab.on("pageerror", (error) => errors.push(String(error)))
    await tab.goto("https://www.youtube.com/watch?v=" + vid)
    const at = (ms) => tab.evaluate((s) => void (document.querySelector("video").currentTime = s), ms / 1000)
    const cues = () =>
      tab.locator("#ytll-overlay .cue").evaluateAll((all) =>
        all.map((cue) => [...cue.children].map((n) => [n.className, n.textContent].join(":"))),
      )
    await tab.locator("#ytll-overlay .target").first().waitFor()
    assert.equal(await tab.locator("#ytll-overlay .source").count(), 0)
    await save({ show: undefined, source: true, highlight: "fill", length: "sense" })
    await tab.locator("#ytll-overlay .source").first().waitFor()

    // Three people within three seconds: each has a subtitle and a name, and an answer that is over
    // in half a second stays until it was read.
    await at(2000)
    await tab.locator("#ytll-overlay .cue").nth(1).waitFor()
    assert.deepEqual(await cues(), [
      ["who:話者 1", "source:Wait, did you see that?", "target:待って、今の見た？"],
      ["who:話者 2", "source:No.", "target:いや。"],
    ])
    await at(2700)
    await tab.locator("#ytll-overlay .who", { hasText: "話者 3" }).waitFor()
    assert.deepEqual(await cues(), [
      ["who:話者 2", "source:No.", "target:いや。"],
      ["who:話者 3", "source:Oh, he lagged.", "target:あ、ラグったな。"],
    ])
    await screen(tab, "three-speakers")
    // Halves of a sentence are one subtitle.
    await at(7000)
    await tab.locator("#ytll-overlay .source").filter({ hasText: "know what is behind" }).waitFor()
    assert.equal((await cues()).length, 1)
    await screen(tab, "sentence")

    // Comments drawn by another extension stay below, YouTube's own menu above.
    const layer = () => tab.locator("#ytll-overlay").evaluate((node) => node.style.zIndex)
    assert.equal(await layer(), "2147483647")
    await tab.evaluate(() => (document.querySelector(".ytp-settings-menu").style.display = "block"))
    await tab.waitForFunction(() => document.querySelector("#ytll-overlay").style.zIndex === "40")
    await tab.evaluate(() => (document.querySelector(".ytp-settings-menu").style.display = "none"))

    // The controls of the player never cover the subtitles.
    await save({ bottom: 1 })
    const gap = () =>
      tab.evaluate(() => {
        const box = document.querySelector("#ytll-overlay").shadowRoot.querySelector(".cue").getBoundingClientRect()
        return document.querySelector("#movie_player").getBoundingClientRect().bottom - box.bottom
      })
    await tab.waitForTimeout(300)
    assert.ok((await gap()) < 20)
    await tab.evaluate(() => document.querySelector("#movie_player").classList.remove("ytp-autohide"))
    await tab.waitForTimeout(300)
    assert.ok((await gap()) >= 48)
    await save({ bottom: 9 })

    // Moving with the pointer and the keys, folding and opening again.
    await tab.locator("#ytll-overlay .cue").hover()
    const handle = tab.locator("#ytll-overlay .move")
    const from = await handle.boundingBox()
    await tab.mouse.move(from.x + 10, from.y + 10)
    await tab.mouse.down()
    await tab.mouse.move(from.x - 250, from.y - 200, { steps: 6 })
    await screen(tab, "moving")
    await tab.mouse.up()
    await tab.waitForTimeout(200)
    const moved = await saved()
    assert.ok(moved.x < 40 && moved.bottom > 25, JSON.stringify([moved.x, moved.bottom]))
    await handle.focus()
    await tab.keyboard.press("ArrowUp")
    await tab.waitForTimeout(200)
    assert.equal((await saved()).bottom, moved.bottom + 2)
    await tab.locator("#ytll-overlay .fold").click()
    await tab.locator("#ytll-overlay .unfold").waitFor()
    assert.equal(await tab.locator("#ytll-overlay .cue").count(), 0)
    await tab.evaluate(() => document.querySelector("#movie_player").classList.add("ytp-autohide"))
    const restore = tab.locator("#ytll-overlay .unfold")
    assert.equal(await restore.textContent(), "字幕を開く")
    assert.equal(await restore.evaluate((b) => getComputedStyle(b).opacity), "1")
    await screen(tab, "folded")
    await tab.evaluate(() => document.querySelector("#movie_player").classList.remove("ytp-autohide"))
    await tab.locator("#ytll-overlay .unfold").click()
    await tab.locator("#ytll-overlay .cue").first().waitFor()
    await save({ x: 50, bottom: 9 })

    // A sentence that wraps in both languages still fits between the movie and the controls.
    await save({ placement: "below", fontSize: 29, captionWidth: 50 })
    await tab.locator("video[data-ytll-fit]").waitFor()
    const wrapped = tab.locator("#ytll-overlay .cue", { hasText: "know what is behind" })
    await wrapped.waitFor()
    await tab.waitForFunction(() => {
      const root = document.querySelector("#ytll-overlay").shadowRoot
      const line = root.querySelector(".cue").getBoundingClientRect()
      const strip = root.querySelector(".band").getBoundingClientRect()
      return line.top >= strip.top - 1 && line.bottom <= strip.bottom + 1 && strip.height > 0
    })
    await screen(tab, "below-wrapped")
    const strip = await tab.locator("#ytll-overlay .band").boundingBox()
    await at(500)
    await tab.locator("#ytll-overlay .source", { hasText: "Wait" }).waitFor()
    assert.equal((await tab.locator("#ytll-overlay .band").boundingBox()).height, strip.height)
    await at(7000)
    await wrapped.waitFor()
    await tab.locator("#movie_player").evaluate((node) => node.classList.add("ytp-error"))
    await tab.locator("#ytll-overlay .band").waitFor({ state: "hidden" })
    await tab.locator("#movie_player").evaluate((node) => node.classList.remove("ytp-error"))
    await wrapped.waitFor()
    await save({ placement: "over", fontSize: 0, captionWidth: 96 })

    // The list to the left: the page gives way. Then inside the video, folded, and closed.
    const checkGuide = async (left) => {
      const guide = tab.locator("#guide")
      const drawer = guide.locator("#contentContainer")
      await guide.evaluate((node) => node.setAttribute("opened", ""))
      assert.equal((await drawer.boundingBox()).x, left)
      await guide.evaluate((node) => node.removeAttribute("opened"))
      const closed = await drawer.boundingBox()
      assert.ok(closed.x + closed.width <= left)
    }
    await save({ list: "left" })
    const frame = tab.frameLocator("#ytll-dock iframe")
    await frame.locator("#list li").nth(3).waitFor()
    await tab.waitForTimeout(400)
    // YouTube is dark here while the system is light: the list follows the system.
    const theme = () => frame.locator("html").evaluate((node) => node.dataset.bsTheme)
    assert.equal(await theme(), "light")
    await tab.evaluate(() => document.documentElement.removeAttribute("dark"))
    await frame.locator("html[data-bs-theme=light]").waitFor()
    await screen(tab, "list-left-light")
    await tab.evaluate(() => document.documentElement.setAttribute("dark", ""))
    await tab.emulateMedia({ colorScheme: "dark" })
    await frame.locator("html[data-bs-theme=dark]").waitFor()
    assert.equal(await tab.evaluate(() => document.querySelector("ytd-app").getBoundingClientRect().left), 460)
    const subtitles = await tab.locator("#ytll-overlay .cue").evaluateAll(nodes =>
      nodes.map(node => node.getBoundingClientRect().left))
    assert.ok(subtitles.length && subtitles.every(left => left >= 460), "subtitles clear the left sidebar")
    await checkGuide(460)
    assert.equal(await frame.locator(".voice-name").count(), 5)
    await screen(tab, "list-left")

    // A narrow or short window needs the list below the controls, even after
    // a resize while paused. Its own scrolling must not move the player.
    await save({ placement: "below" })
    await tab.locator("video[data-ytll-fit]").waitFor()
    for (const [width, height] of [[780, 600], [320, 760]]) {
      await tab.setViewportSize({ width, height })
      await tab.waitForFunction(() => document.querySelector("#movie_player").nextElementSibling?.id === "ytll-dock")
      if (width === 320) {
        await tab.locator("#ytll-dock #ytll-overlay.inline").waitFor()
        // Moving the overlay to the dock redraws the caption on the next frame.
        await wrapped.waitFor()
      }
      const movie = await tab.locator("#movie_player").boundingBox()
      const list = await tab.locator("#ytll-dock .dock").boundingBox()
      assert.ok(list.y >= movie.y + movie.height - 1 && list.width <= width)
      const band = await tab.locator("#ytll-overlay .band").boundingBox()
      const controls = await tab.locator(".ytp-chrome-bottom").boundingBox()
      if (width === 320) {
        const line = await wrapped.boundingBox()
        assert.ok(band.y >= controls.y + controls.height && band.y + band.height <= list.y + 1)
        assert.ok(line.y >= band.y - 1 && line.y + line.height <= band.y + band.height + 1)
      } else assert.ok(band.y + band.height <= controls.y)
      assert.equal(await tab.evaluate(() => scrollY), 0)
    }
    await frame.locator("html").evaluate((node) => (node.style.fontSize = "200%"))
    await screen(tab, "narrow-large")
    const currentPosition = await frame.locator("li[aria-current]").evaluate(async (row) => {
      await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      const top = row.getBoundingClientRect().top
      const header = document.querySelector("header").getBoundingClientRect().bottom
      return { top, header, width: document.documentElement.scrollWidth, innerWidth, innerHeight }
    })
    const { top, header, width, innerWidth, innerHeight } = currentPosition
    assert.ok(width <= innerWidth && top >= header - 1 && top <= innerHeight / 2, JSON.stringify(currentPosition))
    await frame.locator("html").evaluate((node) => (node.style.fontSize = ""))
    await tab.setViewportSize({ width: 1280, height: 820 })
    await save({ placement: "over" })
    await tab.waitForFunction(() => document.querySelector("ytd-app").getBoundingClientRect().left === 460)
    await at(2000)
    await frame.locator("li[aria-current] p", { hasText: "No." }).waitFor()
    const bookmark = frame.locator("li[aria-current]").getByRole("button", { name: "フレーズに保存" })
    const buttonWidth = (await bookmark.boundingBox()).width
    await bookmark.click()
    await bookmark.locator(".check").waitFor()
    await frame.getByRole("status").filter({ hasText: "フレーズを保存しました" }).waitFor({ state: "attached" })
    assert.equal((await bookmark.boundingBox()).width, buttonWidth)
    // Point to the previous line, not the currently spoken one.
    await save({ count: 2, advance: "line" })
    await at(2700)
    await tab.locator("#ytll-overlay .cue.past", { hasText: "No." }).hover()
    await tab.locator("#ytll-overlay .cue.pointed", { hasText: "No." }).waitFor()
    await tab.locator("#ytll-overlay .tool.bookmark").click()
    await tab.locator("#ytll-overlay .notice").filter({ hasText: "保存済み" }).waitFor()
    await tab.locator("#ytll-overlay .tool.listen").click()
    await tab.locator("#ytll-overlay .notice").filter({ hasText: "今日の聞き取り" }).waitFor()
    await tab.locator("#ytll-overlay .tool.listen", { hasText: "聞き取り記録済" }).waitFor()
    await tab.setViewportSize({ width: 320, height: 820 })
    await save({ count: 1, advance: "page", bottom: 89, x: 95 })
    await at(2000)
    await tab.locator("#ytll-overlay .cue", { hasText: "No." }).hover()
    await tab.locator("#ytll-overlay .tool.listen", { hasText: "聞き取り記録済" }).click()
    const notice = tab.locator("#ytll-overlay .notice")
    await notice.filter({ hasText: "記録済み" }).waitFor({ state: "attached" })
    const bounds = await notice.boundingBox()
    if (bounds) {
      for (const part of [" .cue", " .tools"]) {
        const other = await tab.locator("#ytll-overlay" + part).first().boundingBox()
        assert.ok(bounds.y + bounds.height <= other.y || other.y + other.height <= bounds.y)
      }
    }
    await tab.locator("#ytll-overlay .tool.bookmark", { hasText: "フレーズ保存済" }).waitFor()
    await screen(tab, "recorded-320")
    await save({ count: 3, advance: "page", x: 50, bottom: 9 })
    for (const [ms, word] of [[500, "Wait"], [2000, "No."], [2700, "lagged"]]) {
      await at(ms)
      const line = tab.locator("#ytll-overlay .cue[aria-current]", { hasText: word })
      await line.waitFor()
      await line.hover()
      const toolbar = await tab.locator("#ytll-overlay .tools").boundingBox()
      const player = await tab.locator("#movie_player").boundingBox()
      assert.ok(toolbar.y >= player.y - 1 && toolbar.y + toolbar.height <= player.y + player.height)
    }
    await screen(tab, "page-320")
    await save({ x: 50, bottom: 9 })
    await tab.setViewportSize({ width: 1280, height: 820 })
    await save({ count: 1, advance: "page" })
    await at(2000)
    await frame.locator("li[aria-current] p", { hasText: "No." }).waitFor()
    await frame.getByRole("button", { name: "話者 2" }).first().click()
    await frame.getByLabel("話者 2 の名前").fill("Bob")
    await frame.getByRole("button", { name: "名前を保存" }).click()
    await frame.getByRole("button", { name: "Bob" }).first().waitFor()
    await tab.locator("#ytll-overlay .who", { hasText: "Bob" }).waitFor()
    await bookmark.locator(".check").waitFor()
    assert.ok(await frame.locator("#query").isHidden())
    await frame.getByRole("button", {name:"検索・表示"}).click()
    await frame.locator("#query").fill("nosuchphrase")
    await frame.locator("#status", { hasText: "該当する字幕はありません" }).waitFor()
    await frame.getByRole("tab", { name: "フレーズ" }).click()
    assert.equal(await frame.locator("#status").textContent(), "")
    await frame.locator("#phrase-list li", { hasText: "No." }).waitFor()
    await screen(tab, "phrases-left")
    await frame.getByRole("tab", { name: "字幕" }).click()
    await frame.locator("#query").press("Escape")
    assert.ok(await frame.locator("#tools").isHidden())
    await frame.locator("li[aria-current] p", { hasText: "No." }).waitFor()
    await tab.locator("#ytll-dock").getByRole("button", { name: "たたむ" }).click()
    await tab.waitForFunction(() => document.querySelector("ytd-app").getBoundingClientRect().left === 44)
    await checkGuide(44)
    const openList = tab.locator("#ytll-dock").getByRole("button", { name: "字幕の一覧を開く" })
    await openList.locator("svg").waitFor()
    assert.equal(await openList.textContent(), "")
    await screen(tab, "list-left-folded")
    await openList.click()
    assert.equal(await frame.locator("#place").count(), 0)
    await save({ list: "inside" })
    await tab.waitForFunction(() => document.querySelector("#movie_player > #ytll-dock"))
    assert.equal(await tab.evaluate(() => document.querySelector("ytd-app").getBoundingClientRect().left), 0)
    await checkGuide(0)
    await frame.locator("#list li").nth(3).waitFor()
    await screen(tab, "list-inside")
    await save({ count: 3, advance: "line" })
    await at(9600)
    await tab.locator("#ytll-overlay .source", { hasText: "Then open" }).waitFor()
    const inside = await tab.locator("#ytll-dock .inside").boundingBox()
    const over = await tab.locator("#ytll-overlay .stack").boundingBox()
    assert.ok(over.x >= inside.x + inside.width || over.y >= inside.y + inside.height)
    await frame.getByRole("button", {name:"検索・表示"}).click()
    await frame.locator("#query").fill("behind that door")
    await frame.locator("#matches").filter({hasText: "/ 1"}).waitFor()
    await frame.locator("#list .voice-name").first().waitFor()
    await frame.locator("#toggle-tools").click()
    assert.equal(await frame.locator("#query").inputValue(), "")
    assert.ok(await frame.locator("#follow").isEnabled())
    assert.ok(await frame.locator("#pager").isHidden())
    await save({ count: 1, advance: "page" })
    for (const width of [899, 768, 320]) {
      await tab.setViewportSize({ width, height: 820 })
      await tab.waitForFunction(() => document.querySelector("#movie_player").nextElementSibling?.id === "ytll-dock")
      assert.equal((await saved()).list, "inside")
    }
    await tab.setViewportSize({ width: 1280, height: 820 })
    await tab.waitForFunction(() => document.querySelector("#movie_player > #ytll-dock"))
    await save({ placement: "below", count: 3 })
    await tab.locator("video[data-ytll-fit]").waitFor()
    const edge = await tab.locator("#ytll-dock .edge").boundingBox()
    assert.ok(edge.y + edge.height <= (await tab.locator("#ytll-overlay .band").boundingBox()).y + 1)
    await save({ placement: "over", count: 1 })
    await tab.locator("video[data-ytll-fit]").waitFor({ state: "detached" })
    const title = tab.locator("#ytll-dock h2")
    const grip = await title.boundingBox()
    await tab.mouse.move(grip.x + 20, grip.y + 8)
    await tab.mouse.down()
    await tab.mouse.move(grip.x + 520, grip.y + 48, { steps: 6 })
    await tab.waitForTimeout(300) // Hold across two playback ticks before releasing.
    assert.ok((await title.boundingBox()).x > grip.x + 400)
    await tab.mouse.up()
    await tab.waitForTimeout(200)
    assert.ok((await saved()).listBox.x > 35)
    await tab.locator("#ytll-dock").getByRole("button", { name: "たたむ" }).click()
    await tab.waitForTimeout(200)
    await screen(tab, "list-inside-folded")
    await tab.locator("#ytll-dock").getByRole("button", { name: "字幕の一覧を開く" }).click()
    await tab.locator("#ytll-dock").getByRole("button", { name: "閉じる" }).click()
    await tab.locator("#ytll-dock").waitFor({ state: "detached" })
    console.log("Speakers, moving, folding and the places of the list OK")

    // The popup changes the video at once.
    await at(7000)
    const line = tab.locator("#ytll-overlay .source").filter({ hasText: "know what is behind" })
    await line.waitFor()
    const lineCount = () => line.evaluate((n) => Math.round(n.offsetHeight / parseFloat(getComputedStyle(n).lineHeight)))
    assert.equal(await lineCount(), 1)
    const popup = await context.newPage()
    await popup.setViewportSize({ width: 1280, height: 900 })
    await tab.bringToFront()
    await popup.goto(ext + "/popup.html")
    const press = (selector) => popup.locator(selector).dispatchEvent("click")
    await popup.waitForFunction(() => !document.querySelector("[name=speakers]").disabled)
    const commands = await worker.evaluate(() => chrome.commands.getAll())
    for (const name of ["save-phrase", "toggle-subtitles"]) {
      const hint = commands.find((cmd) => cmd.name === name).shortcut || "未設定"
      await popup.locator('[data-command="' + name + '"]', { hasText: hint }).waitFor({ state: "attached" })
    }
    const count = await popup.locator("#fonts option").count()
    assert.ok(count > 0, "fonts of this computer")
    assert.equal(await popup.locator("[name=target]").isChecked(), true)
    await press("[name=target]")
    await tab.waitForFunction(() => !document.querySelector("#ytll-overlay").shadowRoot.querySelector(".target"))
    assert.equal(await popup.locator("[name=source]").isDisabled(), true)
    await press("[name=target]")
    await tab.waitForFunction(() => document.querySelector("#ytll-overlay").shadowRoot.querySelector(".target"))
    await press("#tab-look")
    await screen(popup, "popup-look")
    const set = (name, value) =>
      popup.locator(`[name=${name}]`).evaluate((field, v) => {
        field.value = v
        field.dispatchEvent(new Event("input", { bubbles: true }))
      }, value)
    assert.equal(await popup.locator("[name=captionWidth]").inputValue(), "96")
    await set("captionWidth", "50")
    const waitWidth = (value) => tab.waitForFunction((percent) =>
      document.querySelector("#ytll-overlay").shadowRoot.querySelector(".captions")
        .style.getPropertyValue("--caption-width") === percent, value)
    await waitWidth("50%")
    assert.ok((await lineCount()) > 1)
    assert.equal((await saved()).captionWidth, 50)
    assert.equal(await popup.locator("[name=captionWidth-value]").textContent(), "50%")
    await screen(tab, "narrow")
    await set("captionWidth", "100")
    await waitWidth("100%")
    assert.equal(await lineCount(), 1)
    await screen(tab, "wide")
    await set("targetColor", "#222222")
    await popup.locator("#contrast", { hasText: "訳の色が背景に近く" }).waitFor({ state: "attached" })
    await set("boxColor", "#ffffff")
    await set("sourceColor", "#111111")
    await press("[name=highlight][value=underline]")
    await set("font", "mincho")
    await tab.waitForTimeout(300)
    assert.equal(await popup.locator("#contrast").isHidden(), true)
    const look = await tab.locator("#ytll-overlay .source").first().evaluate((node) => {
      const style = getComputedStyle(node)
      return [style.color, getComputedStyle(node.parentNode).backgroundColor, style.fontFamily.includes("Mincho")]
    })
    assert.deepEqual(look, ["rgb(17, 17, 17)", "rgba(255, 255, 255, 0.94)", true])
    await screen(popup, "popup-look-light-box")
    await screen(tab, "light-box")
    await press("#reset-look")
    await waitWidth("96%")
    await press("#tab-learn")
    assert.equal(await popup.locator("[name=keep]").count(), 0)
    assert.equal(await popup.getByRole("link", {name:"いつも使う認識先を選ぶ"}).getAttribute("href"), origin + "/#settings/audio")
    // A missed initial ping must recover even without closing the settings tab.
    await worker.evaluate(() => {
      self.savedFetch = self.fetch
      self.fetch = (url, options) => String(url).endsWith("/api/ping")
        ? Promise.reject(new Error("offline")) : self.savedFetch(url, options)
    })
    try {
      await popup.bringToFront()
      await popup.evaluate(() => window.dispatchEvent(new Event("focus")))
      await popup.locator("#translator-note", {hasText:"再接続"}).waitFor()
      assert.ok(await popup.locator("[name=speakers]").isDisabled())
    } finally {
      await worker.evaluate(() => { self.fetch = self.savedFetch })
    }
    await popup.waitForFunction(() => !document.querySelector("[name=speakers]").disabled)
    assert.doesNotMatch(await popup.locator("#status").innerText(), /接続できません/)
    await tab.bringToFront()
    await screen(popup, "popup-learn")
    await press("[name=theme][value=dark]")
    await popup.waitForFunction(() => document.documentElement.dataset.bsTheme === "dark")
    await screen(popup, "popup-learn-dark")
    await press("#tab-lines")
    await screen(popup, "popup-lines-dark")
    await at(500)
    await press("[name=count][value='3']")
    const activeLine = tab.locator("#ytll-overlay .cue[aria-current] .source")
    const pagePositions = () => tab.locator("#ytll-overlay .cue").evaluateAll((rows) =>
      rows.map((row) => [row.textContent, row.getBoundingClientRect().top, row.getBoundingClientRect().left]))
    await activeLine.filter({ hasText: "Wait" }).waitFor()
    const firstPage = await pagePositions()
    assert.equal(firstPage.length, 3)
    const third = tab.locator("#ytll-overlay .cue").last()
    await third.hover()
    await tab.locator("#ytll-overlay .pointed", { hasText: "lagged" }).waitFor()
    const toolbarSave = await tab.locator("#ytll-overlay .tool.bookmark").boundingBox()
    await tab.mouse.move(toolbarSave.x + toolbarSave.width / 2, toolbarSave.y + toolbarSave.height / 2, { steps: 30 })
    assert.match(await tab.locator("#ytll-overlay .pointed").textContent(), /lagged/)
    await at(2000)
    await activeLine.filter({ hasText: "No." }).waitFor()
    assert.deepEqual(await pagePositions(), firstPage)
    await screen(tab, "page")
    await screen(popup, "popup-pages")
    await at(2700)
    await activeLine.filter({ hasText: "lagged" }).waitFor()
    assert.deepEqual(await pagePositions(), firstPage)
    await at(7000)
    await activeLine.filter({ hasText: "behind" }).waitFor()
    assert.equal((await pagePositions()).length, 2)
    await press("[name=advance][value=line]")
    await activeLine.waitFor({ state: "detached" })
    assert.equal((await pagePositions()).length, 3)
    assert.equal((await saved()).advance, "line")
    await set("listWidth", "510")
    const menu = await context.newPage()
    await menu.setViewportSize({ width: 512, height: 600 })
    await tab.bringToFront()
    await menu.goto(ext + "/menu.html")
    await menu.locator("#locations").waitFor()
    await menu.getByText("サーバー稼働中", {exact: true}).waitFor()
    const planUrl = await menu.getByRole("link", { name: "プランの使用率" }).getAttribute("href")
    assert.equal(planUrl, origin + "/#settings/usage")
    assert.equal(await menu.locator("[data-list=left]").innerText(), "左サイドバー")
    const layout = await worker.evaluate(() => chrome.sidePanel.getLayout?.())
    if (layout?.side === "right") assert.equal(await menu.locator("#open-side").innerText(), "右サイドバー")
    // Verify that the actual extension worker can opt in and stop. No audio is sent.
    const marker = path.join(work, "openai-registered")
    fs.writeFileSync(marker, "")
    try {
      const accepted = await worker.evaluate(async (id) => {
        const session = crypto.randomUUID()
        const toggle = (start) => request(`/api/videos/${id}/speech`, { session, start })
        return [await toggle(true), await toggle(false)]
      }, vid)
      assert.deepEqual(accepted, [{value:{ok:true}}, {value:{ok:true}}])
    } finally {
      fs.unlinkSync(marker)
    }
    // Simulate a slow permission prompt without accessing a microphone or tab audio.
    await menu.evaluate(async () => {
      const send = chrome.tabs.sendMessage.bind(chrome.tabs)
      chrome.tabs.sendMessage = async (id, msg) => {
        const response = await send(id, msg)
        return msg.type === "state" ? {...response, live:true} : response
      }
      chrome.tabCapture.getMediaStreamId = () => new Promise((_, reject) => {
        window.denyCapture = () => reject(new Error("permission denied"))
      })
      await refresh()
    })
    await menu.locator("#api-setup summary").click()
    assert.match(await menu.locator("#api-setup").innerText(), /ytll openai-key/)
    await menu.evaluate(() => { apiAvailable = true; showApiChoice() })
    const choice = menu.locator("#api-choice")
    assert.equal(await choice.inputValue(), "local")
    await choice.selectOption("openai")
    await menu.evaluate(() => say("音声の取り込みを停止しました。"))
    await menu.getByRole("button", {name:"OpenAI に送信して開始"}).click()
    assert.ok(await menu.locator("#result").isHidden())
    assert.ok(await choice.isDisabled())
    await menu.evaluate(() => window.denyCapture())
    await menu.getByText(/音声は送信していません/).waitFor()
    assert.equal(await choice.inputValue(), "local")
    await menu.evaluate(() => { serverReady = false; showApiChoice() })
    assert.ok(await menu.locator("#capture").isDisabled())
    await menu.setViewportSize({ width: 320, height: 600 })
    await menu.evaluate(async () => {
      document.documentElement.style.fontSize = "200%"
      const send = chrome.runtime.sendMessage.bind(chrome.runtime)
      chrome.runtime.sendMessage = async (message) => message.type === "capture-state"
        ? {value:true, useApi:true} : send(message)
      await refresh()
      window.scrollTo(0, 0)
    })
    const stop = menu.getByRole("button", {name:"取り込みを停止"})
    assert.ok(await stop.isEnabled())
    assert.ok(await stop.evaluate(button => button.getBoundingClientRect().bottom <= innerHeight))
    await screen(menu, "recording-320-200")
    await menu.setViewportSize({ width:512, height:600 })
    await menu.reload()
    await menu.locator("#locations").waitFor()
    const change = menu.locator("#recognition summary")
    await change.click()
    const lang = menu.getByRole("combobox", {name: "話している言語"})
    const countField = menu.getByRole("combobox", {name: "話者数"})
    await lang.selectOption("en")
    await countField.selectOption("2")
    await menu.getByRole("button", {name:"この動画に適用"}).click()
    await menu.locator("#recognition:not([open]) #current-recognition", {hasText:"英語に固定・2人"}).waitFor()
    assert.equal(await lang.isVisible(), false)
    // A tab that has not polled since the save must not undo the confirmation.
    await menu.evaluate(async () => {
      const original = chrome.tabs.sendMessage
      try {
        chrome.tabs.sendMessage = async (...args) => {
          const current = await original.apply(chrome.tabs, args)
          return {...current, status:{...current.status, rev:0, fixed_lang:"", speaker_count:0}}
        }
        await refresh()
      } finally { chrome.tabs.sendMessage = original }
    })
    assert.equal(await menu.locator("#current-recognition").innerText(), "英語に固定・2人")
    await change.click()
    await menu.locator("#recognition-edit select").first().waitFor()
    assert.doesNotMatch(await menu.locator("#result").textContent(), /適用しました/)
    assert.equal(await lang.inputValue(),"en")
    assert.equal(await countField.inputValue(),"2")
    await countField.selectOption("0")
    await lang.selectOption("")
    await menu.getByRole("button", {name:"この動画に適用"}).click()
    await menu.locator("#recognition:not([open]) #current-recognition", {hasText:"英語（自動）"}).waitFor()
    assert.equal(await lang.isVisible(), false)
    await menu.locator("#placement").selectOption("below")
    await menu.locator("#font-size").fill("24")
    await menu.locator("#font-size").press("Tab")
    await menu.locator("#count").selectOption("3-page")
    await tab.locator("video[data-ytll-fit]").waitFor()
    await at(500)
    await activeLine.filter({ hasText: "Wait" }).waitFor()
    // The menu has just restored automatic speaker detection. Wait for the
    // video tab's next revision so both measurements use the three voices.
    await tab.locator("#ytll-overlay .who", { hasText: "話者 3" }).waitFor()
    await tab.waitForFunction(() => getComputedStyle(document.querySelector("#ytll-overlay").shadowRoot.querySelector(".source")).fontSize === "24px")
    const fixedPositions = await pagePositions()
    const movie = await tab.locator("video").boundingBox()
    assert.ok(fixedPositions[0][1] >= movie.y + movie.height)
    await tab.evaluate(() => document.querySelector("#movie_player").classList.toggle("ytp-autohide"))
    await at(2000)
    await activeLine.filter({ hasText: "No." }).waitFor()
    assert.deepEqual(await pagePositions(), fixedPositions)
    await tab.evaluate(() => document.querySelector("#movie_player").classList.remove("ytp-autohide"))
    await tab.waitForTimeout(350)
    assert.deepEqual(await pagePositions(), fixedPositions)
    const controls = await tab.locator(".ytp-chrome-bottom").boundingBox()
    const band = await tab.locator("#ytll-overlay .band").boundingBox()
    assert.ok(band.y + band.height <= controls.y)
    await screen(tab, "below")
    await activeLine.first().hover()
    const saveTool = await tab.locator("#ytll-overlay .tool.bookmark").boundingBox()
    assert.ok(saveTool.y + saveTool.height <= band.y + 1)
    await screen(tab, "below-actions")
    await menu.locator("#count").selectOption("3-line")
    await menu.locator("#font-size").fill("40")
    await menu.locator("#font-size").press("Tab")
    await at(9600)
    await tab.locator("#ytll-overlay .cue:not(.past)", {hasText:"Then open"}).waitFor()
    await tab.waitForFunction(() => {
      const root = document.querySelector("#ytll-overlay").shadowRoot
      const band = root.querySelector(".band").getBoundingClientRect()
      return Array.from(root.querySelectorAll(".cue")).every(el => {
        const line = el.getBoundingClientRect()
        return line.top >= band.top - 1 && line.bottom <= band.bottom + 1
      })
    })
    await screen(tab, "below-fit")
    await menu.locator("#font-size").fill("24")
    await menu.locator("#font-size").press("Tab")
    await menu.locator("#count").selectOption("3-page")
    await screen(menu, "quick")
    assert.ok(await menu.evaluate(() => document.documentElement.scrollHeight <= 600))
    await menu.locator("#placement").selectOption("over")
    await tab.locator("video[data-ytll-fit]").waitFor({ state: "detached" })
    await menu.locator("[data-list=left]").click()
    await menu.close()
    await tab.locator("#ytll-dock").waitFor({ state: "attached" })
    await tab.waitForFunction(() => document.querySelector("ytd-app").getBoundingClientRect().left === 510)
    await popup.close()
    const videoTab = await worker.evaluate(async () =>
      (await chrome.tabs.query({ url: "https://www.youtube.com/*" }))[0].id)
    const badge = await worker.evaluate(async (tabId) => {
      await showCapture(tabId, true)
      const badge = [await chrome.action.getBadgeText({tabId}), await chrome.action.getBadgeBackgroundColor({tabId})]
      await showCapture(tabId, false)
      return [...badge, await chrome.action.getBadgeText({tabId})]
    }, videoTab)
    assert.deepEqual(badge, ["REC", [204, 0, 0, 255], ""])
    const panel = () => worker.evaluate((tabId) => chrome.sidePanel.getOptions({ tabId }), videoTab)
    assert.equal((await panel()).enabled, true)
    assert.equal((await panel()).path, "panel.html")
    await tab.evaluate(() => history.pushState({}, "", "/"))
    await tab.locator("#ytll-dock").waitFor({ state: "detached" })
    assert.equal((await panel()).enabled, false)
    await tab.evaluate((id) => history.pushState({}, "", "/watch?v=" + id), vid)
    await tab.locator("#ytll-dock").waitFor({ state: "attached" })
    assert.equal((await panel()).enabled, true)
    await tab.goto("about:blank")
    await tab.waitForTimeout(300)
    assert.equal((await panel()).enabled, false)

    // The pages follow the same theme, before the first paint and without a script of their own.
    const web = await context.newPage()
    await web.setViewportSize({ width: 1180, height: 820 })
    await web.goto(origin + "/#history")
    await web.getByRole("link", {name:"履歴に残す言語を選ぶ"}).click()
    await web.waitForURL("**/#settings/history")
    await web.getByText("サーバー稼働中", {exact:true}).waitFor()
    await web.getByLabel("記録先のフォルダー").waitFor()
    assert.equal(await web.evaluate(() => document.documentElement.dataset.theme), "dark")
    const historyEnglish = web.getByLabel("英語", { exact: true })
    await historyEnglish.uncheck()
    await web.waitForFunction(() => !document.querySelector("#set-history-en").disabled)
    await web.reload()
    await historyEnglish.waitFor()
    assert.equal(await historyEnglish.isChecked(), false)
    assert.ok(await web.locator("#set-asr_model").isVisible())
    assert.ok(await web.locator("#set-asr_ahead_min").isHidden())
    assert.ok(await web.locator('#set-capture_provider option[value=openai]').isDisabled())
    await web.getByRole("button", { name: "すべて解除" }).click()
    await web.waitForFunction(() => !document.querySelector("#set-history-en").disabled)
    await web.getByText(/今後はどの言語の動画も履歴に残しません/).waitFor()
    await web.goto(origin + "/#history")
    await web.getByText("新しい視聴履歴は記録しません。").waitFor()
    await web.getByRole("link", { name: "履歴に残す言語を選ぶ" }).click()
    await web.route("**/api/settings", route => route.fulfill({
      status: 500, json: { error: "試験中の書き込み失敗" },
    }), { times: 1 })
    await web.getByRole("button", { name: "すべて選択" }).click()
    await web.getByText(/試験中の書き込み失敗/).waitFor()
    assert.equal(await web.locator(".languages :checked").count(), 0)
    assert.ok(await web.getByText(/今後はどの言語の動画も履歴に残しません/).isVisible())
    const english = web.getByLabel("英語", { exact: true })
    await english.check()
    await web.waitForFunction(() => !document.querySelector("#set-history-en").disabled)
    const getSettings = () => web.evaluate(async () =>
      (await (await fetch("/api/ping", { headers: { "X-YTLL": "1" } })).json()).settings)
    assert.equal((await getSettings()).history_skip, "*,en")
    assert.equal(await web.getByText(/試験中の書き込み失敗/).count(), 0)
    assert.equal(await web.locator("#set-history-und").count(), 0)
    await web.goto(origin + "/#history")
    await web.getByText("今後は英語の動画だけを記録します。").waitFor()
    await web.getByRole("link", { name: "履歴に残す言語を選ぶ" }).click()
    await english.waitFor()
    await web.reload()
    await english.waitFor()
    assert.equal(await english.isChecked(), true)
    assert.equal(await web.locator(".languages :checked").count(), 1)
    await web.getByRole("button", { name: "すべて選択" }).click()
    await web.waitForFunction(() => !document.querySelector("#set-history-en").disabled)
    assert.equal((await getSettings()).history_skip, "")
    const select = async (name, value) => {
      await web.locator("#set-" + name).selectOption(value)
      await web.waitForFunction(() => !document.querySelector("#set-ai").matches(":disabled"))
    }
    await web.route("**/api/translation/status", (route) => {
      const method = route.request().postDataJSON().ai
      if (method === "hermes") return route.fulfill({ json: {
        state: {hermes: "installed"}, paused: ["hermes"], issues: {hermes: "認証に失敗しました。"},
      }})
      return route.fulfill({ json: {state: {[method]: method === "muse" ? "missing" : "installed"}} })
    })
    await select("ai","muse")
    await web.getByText(/Muse Code　未インストール/).waitFor()
    assert.ok(await web.getByRole("button", {name:"翻訳を試して適用"}).isDisabled())
    await select("ai", "hermes")
    assert.equal(await web.locator("#set-claude_model").count(), 0)
    await select("hermes_model", "deepseek-v4.1-flash")
    await web.getByText(/認証に失敗しました/).waitFor()
    assert.equal(await web.getByText(/この設定での翻訳は未確認/).count(), 0)
    assert.equal((await getSettings()).ai, "off")
    await web.route("**/api/translation/test", (route) => {
      assert.equal(route.request().postDataJSON().hermes_model, "deepseek-v4.1-flash")
      return route.fulfill({ status: 400, json: {error:"接続失敗の見本"} })
    })
    await web.getByRole("button", {name:"翻訳を試して適用"}).click()
    await web.getByText(/翻訳テスト失敗/).waitFor()
    await web.getByRole("button", { name: "インストール状況を更新" }).click()
    await web.getByText(/Hermes Agent　インストール済み/).waitFor()
    await web.getByText(/前回の翻訳テスト失敗.*接続失敗の見本/).waitFor()
    assert.equal((await getSettings()).ai,"off")
    await web.route("**/api/translation/test", (route) => route.fulfill({json: {
      settings: route.request().postDataJSON(),
      last: {provider: "hermes", sample: "Hello", translation: "こんにちは", at: 1700000000},
    }}))
    await web.getByRole("button", {name:"翻訳を試して適用"}).click()
    await web.getByText(/Hermes Agent で翻訳できました/).waitFor()
    assert.equal(await web.getByText(/認証に失敗しました|翻訳を休止中|翻訳テスト失敗/).count(), 0)
    await web.reload()
    await web.locator("#set-ai").waitFor()
    await select("ai", "claude")
    await select("claude_model", "haiku")
    assert.equal(await web.locator("#set-claude_effort").count(), 0)
    await select("claude_model", "opus")
    await select("claude_effort", "high")
    assert.equal((await getSettings()).ai, "off")
    await select("ai", "local")
    await select("learning", "ko")
    assert.equal(await web.locator("#set-ai option[value=local]").count(), 0)
    assert.equal((await getSettings()).ai, "off")
    await select("learning", "en")
    await select("ai", "claude")
    await web.locator("#set-ai").evaluate((box) => box.scrollIntoView({ block: "center" }))
    await web.waitForTimeout(600)
    await screen(web,"translation")
    await web.evaluate(() => document.querySelector("[name=git_dir]").scrollIntoView({ block: "center" }))
    await web.waitForTimeout(700) // the page scrolls smoothly
    await screen(web, "settings-dark")
    await web.locator("#set-subtitle_dir").scrollIntoViewIfNeeded()
    assert.equal(await web.locator(".choose-folder svg").count(), 3)
    const captions = path.join(work, "見本", "字幕")
    const movies = path.join(work, "動画")
    await web.getByLabel("字幕の保存先", { exact: true }).fill(captions)
    await web.getByLabel("動画の保存先", { exact: true }).fill(movies)
    await web.getByLabel("作成した動画をGoogle Driveにも保存する").check()
    await web.getByLabel("PCに動画を残す日数").fill("14")
    await web.getByRole("button", { name: "保存先を適用" }).click()
    await web.getByText("保存先を適用しました。").waitFor()
    const destinations = await getSettings()
    assert.equal(destinations.subtitle_dir, captions)
    assert.equal(destinations.video_dir, movies)
    assert.equal(destinations.video_keep_days, 14)
    assert.equal(destinations.video_drive, "on")
    await web.route("**/api/exports/choose", (route) => route.fulfill({ json: { folder: movies } }))
    await web.getByRole("button", {name:"字幕の保存先を選ぶ"}).click()
    await web.getByText("変更はまだ適用されていません。").waitFor()
    assert.equal((await getSettings()).subtitle_dir, captions)
    await web.goto(origin + "/#history")
    await web.getByRole("heading", {name:"視聴履歴"}).waitFor()
    await web.goto(origin + "/#settings/storage")
    await web.locator("#set-subtitle_dir").waitFor()
    assert.equal(await web.locator("#set-subtitle_dir").inputValue(), movies)
    await web.locator("fieldset").filter({has: web.locator("#set-subtitle_dir")}).getByRole("button", {name:"元に戻す"}).click()
    await web.reload()
    await web.locator("#set-subtitle_dir").waitFor()
    assert.equal(await web.getByLabel("字幕の保存先", {exact:true}).inputValue(), captions)
    const inAnotherTab = (subtitle_dir) => web.evaluate(async (subtitle_dir) => {
      const response = await fetch("/api/settings", {
        method: "POST", headers: { "X-YTLL": "1", "Content-Type": "application/json" },
        body: JSON.stringify({ subtitle_dir }),
      })
      if (!response.ok) throw new Error(await response.text())
    }, subtitle_dir)
    const nextFolder = path.join(captions, "後半")
    await web.getByLabel("PCに動画を残す日数").fill("30")
    await inAnotherTab(nextFolder)
    await web.evaluate(() => window.dispatchEvent(new Event("focus")))
    await web.waitForFunction((path) => document.querySelector("#set-subtitle_dir").value === path, nextFolder)
    assert.equal(await web.getByLabel("PCに動画を残す日数").inputValue(), "30")
    await inAnotherTab(captions)
    await web.getByRole("button", { name: "保存先を適用" }).click()
    await web.getByText("保存先を適用しました。").waitFor()
    assert.equal((await getSettings()).subtitle_dir, captions)
    assert.equal((await getSettings()).video_keep_days, 30)
    const folder = web.getByLabel("記録先のフォルダー")
    const localPath = path.join(work, "学習記録")
    await web.route("**/api/git/choose", (route) => route.fulfill({ json: { folder: localPath } }))
    await web.getByRole("button", { name: "学習記録の保存先を選ぶ" }).click()
    await web.waitForFunction((p) => document.querySelector("#set-git_dir").value === p, localPath)
    assert.equal((await getSettings()).git_dir, "")
    await web.getByRole("button", { name: "このPCに保存" }).click()
    await web.getByText("このPCに保存しました。").waitFor()
    assert.ok(fs.existsSync(path.join(localPath, "phrases.tsv")))
    assert.ok(!fs.existsSync(path.join(localPath, ".git")))
    await web.locator(".storage summary").click()
    await web.locator(".storage").evaluate((e) => e.scrollIntoView({block: "start"}))
    await web.waitForTimeout(700)
    await screen(web, "saved")
    await web.getByLabel("Git 連携", {exact: true}).check()
    await web.getByLabel("リポジトリのURL").fill("git@github.com:example/yt-notes.git")
    await web.waitForTimeout(300)
    await screen(web, "git")
    await web.getByRole("button", {name: "同期先を確認"}).click()
    await web.getByText("https://github.com/example/yt-notes").waitFor()
    await web.waitForTimeout(350)
    await screen(web, "confirm")
    await web.getByRole("button", {name: "やめる"}).click()
    assert.equal((await getSettings()).git_mode, "local")
    assert.ok(!fs.existsSync(path.join(localPath, ".git")))
    await web.getByRole("button",{name: "変更を戻す"}).click()
    // Phrases can be sent by the Hermes of another machine. A name that ssh would read as an option is refused.
    const sender = web.getByLabel("送信に使う PC")
    await sender.fill("-oProxyCommand=x")
    await sender.press("Tab")
    await web.getByText("nixos や user@nixos の形", { exact: false }).waitFor()
    await sender.fill("nixos")
    await sender.press("Tab")
    await web.getByText("送信に使う PCを保存しました。").waitFor()
    await sender.scrollIntoViewIfNeeded()
    await web.waitForTimeout(700)
    await screen(web, "settings-hermes")
    await web.setViewportSize({ width: 320, height: 820 })
    await sender.evaluate((box) => box.scrollIntoView({ block: "center" }))
    await web.waitForTimeout(700)
    assert.ok(await web.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await screen(web, "settings-hermes-320")
    await web.setViewportSize({ width: 1180, height: 820 })
    await checkPlans(web, planUrl, ext)
    await web.goto(origin + "/#read/" + vid)
    await web.locator(".voice-name", { hasText: "Bob" }).first().waitFor()
    await screen(web, "reader-dark")
    assert.deepEqual(errors, [])
    console.log("Popup, looks, themes and settings OK")
  } finally {
    await context.close()
  }
}

run().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
