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

// The parts of YouTube's page that the extension deals with.
const sample = fs.readFileSync(path.join(work, "sample.webm")).toString("base64")
const html = `<!doctype html><html lang="ja" dark><meta charset="utf-8"><title>見本 - YouTube</title>
<style>body{margin:0;background:#0f0f0f;color:#fff}#masthead-container{position:fixed;top:0;left:0;width:100%;height:56px;background:#222}
ytd-app{display:block;padding-top:56px}#movie_player{position:relative;width:100%;aspect-ratio:16/9;background:linear-gradient(120deg,#456,#a98)}
.ytp-chrome-bottom{position:absolute;bottom:0;height:48px;width:100%;background:#0008}.ytp-autohide .ytp-chrome-bottom{opacity:0}
.danmaku{position:absolute;z-index:2147483646;bottom:8%;left:0;width:100%;font-size:40px;pointer-events:none}
.ytp-settings-menu{position:absolute;right:12px;bottom:60px;width:200px;height:200px;background:#222;z-index:60}</style>
<ytd-app><div id="masthead-container" class="ytd-app"></div><div id="movie_player" class="html5-video-player ytp-autohide"><video muted style="width:100%" src="data:video/webm;base64,${sample}"></video>
<div class="ytp-chrome-bottom"></div><div class="danmaku">流れるコメントの見本 wwwwwwwwwwwwwwwwwwwwwwwwww</div>
<div class="ytp-settings-menu" style="display:none"></div></div><div id="title"><h1>話者の見本</h1></div></ytd-app>
</html>`

async function run() {
  const context = await chromium.launchPersistentContext(path.join(work, "profile"), {
    headless: true,
    channel: "chromium",
    ...(process.env.YTLL_CHROME ? { executablePath: process.env.YTLL_CHROME } : {}),
    args: ["--disable-extensions-except=" + extension, "--load-extension=" + extension],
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
    await screen(tab, "folded")
    await tab.locator("#ytll-overlay .unfold").click()
    await tab.locator("#ytll-overlay .cue").first().waitFor()
    await save({ x: 50, bottom: 9 })

    // The list to the left: the page gives way. Then inside the video, folded, and closed.
    await save({ list: "left" })
    const frame = tab.frameLocator("#ytll-dock iframe")
    await frame.locator("#list li").nth(3).waitFor()
    await tab.waitForTimeout(400)
    // YouTube is dark here while the system is light: the list follows YouTube.
    const theme = () => frame.locator("html").evaluate((node) => node.dataset.bsTheme)
    assert.equal(await theme(), "dark")
    await tab.evaluate(() => document.documentElement.removeAttribute("dark"))
    await frame.locator("html[data-bs-theme=light]").waitFor()
    await screen(tab, "list-left-light")
    await tab.evaluate(() => document.documentElement.setAttribute("dark", ""))
    await frame.locator("html[data-bs-theme=dark]").waitFor()
    assert.equal(await tab.evaluate(() => document.querySelector("ytd-app").getBoundingClientRect().left), 460)
    assert.equal(await frame.locator(".voice-name").count(), 5)
    await screen(tab, "list-left")
    await at(2000)
    await frame.locator("li[aria-current] p", { hasText: "No." }).waitFor()
    const bookmark = frame.locator("li[aria-current]").getByRole("button", { name: "フレーズに保存" })
    const buttonWidth = (await bookmark.boundingBox()).width
    await bookmark.click()
    await bookmark.locator(".check").waitFor()
    await frame.getByRole("status").filter({ hasText: "フレーズを保存しました" }).waitFor({ state: "attached" })
    assert.equal((await bookmark.boundingBox()).width, buttonWidth)
    await frame.getByRole("button", { name: "話者 2" }).first().click()
    await frame.getByLabel("話者 2 の名前").fill("Bob")
    await frame.getByRole("button", { name: "名前を保存" }).click()
    await frame.getByRole("button", { name: "Bob" }).first().waitFor()
    await tab.locator("#ytll-overlay .who", { hasText: "Bob" }).waitFor()
    await frame.getByRole("tab", { name: "フレーズ" }).click()
    await frame.locator("#phrase-list li", { hasText: "No." }).waitFor()
    await screen(tab, "phrases-left")
    await frame.getByRole("tab", { name: "字幕" }).click()
    await tab.locator("#ytll-dock").getByRole("button", { name: "たたむ" }).click()
    await tab.waitForFunction(() => document.querySelector("ytd-app").getBoundingClientRect().left === 44)
    const openList = tab.locator("#ytll-dock").getByRole("button", { name: "字幕の一覧を開く" })
    await openList.locator("svg").waitFor()
    assert.equal(await openList.textContent(), "")
    await screen(tab, "list-left-folded")
    await openList.click()
    assert.equal(await frame.locator("#place").count(), 0)
    await save({ list: "inside" })
    await tab.waitForFunction(() => document.querySelector("#movie_player > #ytll-dock"))
    assert.equal(await tab.evaluate(() => document.querySelector("ytd-app").getBoundingClientRect().left), 0)
    await frame.locator("#list li").nth(3).waitFor()
    await screen(tab, "list-inside")
    const title = tab.locator("#ytll-dock h2")
    const grip = await title.boundingBox()
    await tab.mouse.move(grip.x + 20, grip.y + 8)
    await tab.mouse.down()
    await tab.mouse.move(grip.x + 520, grip.y + 48, { steps: 6 })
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
    await popup.setViewportSize({ width: 560, height: 600 })
    await tab.bringToFront()
    await popup.goto(ext + "/popup.html")
    const press = (selector) => popup.locator(selector).dispatchEvent("click")
    await popup.waitForFunction(() => !document.querySelector("[name=speakers]").disabled)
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
    await press("[name=keep]")
    await press("[name=translator][value=best]")
    await popup.waitForFunction(() => server.ai === "auto" && server.history_skip === "en")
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
      rows.map((row) => [row.textContent, row.offsetTop, row.offsetLeft]))
    await activeLine.filter({ hasText: "Wait" }).waitFor()
    const firstPage = await pagePositions()
    assert.equal(firstPage.length, 3)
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
    await press("[data-list=left]")
    await tab.locator("#ytll-dock").waitFor({ state: "attached" })
    await tab.waitForFunction(() => document.querySelector("ytd-app").getBoundingClientRect().left === 510)
    await popup.close()
    const videoTab = await worker.evaluate(async () =>
      (await chrome.tabs.query({ url: "https://www.youtube.com/*" }))[0].id)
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
    await web.goto(origin + "/#settings")
    await web.getByLabel("記録先のフォルダー").waitFor()
    assert.equal(await web.evaluate(() => document.documentElement.dataset.theme), "dark")
    assert.equal(await web.getByLabel("英語", { exact: true }).isChecked(), false)
    await web.evaluate(() => document.querySelector("[name=git_dir]").scrollIntoView({ block: "center" }))
    await web.waitForTimeout(700) // the page scrolls smoothly
    await screen(web, "settings-dark")
    // Phrases can be sent by the Hermes of another machine. A name that ssh would read as an option is refused.
    const sender = web.getByLabel("送信に使う PC")
    await sender.fill("-oProxyCommand=x")
    await sender.press("Tab")
    await web.getByText("nixos や user@nixos の形", { exact: false }).waitFor()
    await sender.fill("nixos")
    await sender.press("Tab")
    await web.getByText("設定を保存しました。").waitFor()
    await sender.scrollIntoViewIfNeeded()
    await web.waitForTimeout(700)
    await screen(web, "settings-hermes")
    await web.setViewportSize({ width: 320, height: 820 })
    await sender.evaluate((box) => box.scrollIntoView({ block: "center" }))
    await web.waitForTimeout(700)
    assert.ok(await web.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    await screen(web, "settings-hermes-320")
    await web.setViewportSize({ width: 1180, height: 820 })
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
