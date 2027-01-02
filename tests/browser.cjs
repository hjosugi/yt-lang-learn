"use strict"
// Run through scripts/check_browser.py. All media, history, grades and the browser profile are temporary.
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { chromium } = require("playwright")
const [, , port, work] = process.argv
const origin = "http://127.0.0.1:" + port
const extension = path.join(work, "extension")
const out = process.env.YTLL_SHOTS
const vid = "aa000000000",
  other = "bb000000000"
const timeout = (ms) => new Promise((resolve) => setTimeout(resolve, ms))

async function api(route, body) {
  const response = await fetch(origin + "/api/" + route, {
    method: body === undefined ? "GET" : "POST",
    headers: { "X-YTLL": "1", "Content-Type": "application/json" },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  assert.equal(response.status, 200, route)
  return response.json()
}

async function until(fn, explanation, seconds = 12) {
  const end = Date.now() + seconds * 1000
  do {
    if (await fn()) return
    await timeout(150)
  } while (Date.now() < end)
  throw new Error("Timed out: " + explanation)
}

async function screen(page, label) {
  if (!out) return
  fs.mkdirSync(out, { recursive: true })
  await page.screenshot({ path: path.join(out, label + ".png") })
}

async function layout(page, name, small = false) {
  for (const [w, zoom] of [
    [small ? 360 : 1180, 100],
    [320, 100],
    [small ? 360 : 1180, 200],
    [320, 200],
  ]) {
    await page.setViewportSize({ width: w, height: 880 })
    await page.evaluate((z) => {
      document.documentElement.style.fontSize = z + "%"
    }, zoom)
    await page.evaluate(() => document.fonts.ready)
    const bad = await page.evaluate(() => {
      const width = document.documentElement.clientWidth
      const overflow = [
        ...document.querySelectorAll(
          "button, select, input, a, details, h1, h2, h3, textarea, summary, p, label, progress, audio",
        ),
      ]
        .filter((element) => {
          const b = element.getBoundingClientRect()
          return (
            b.width > 0 &&
            (b.right > width + 1 ||
              b.left < -1 ||
              (element.matches("button, p, details, summary, h2, h3, label") &&
                element.clientWidth &&
                element.scrollWidth > element.clientWidth + 2))
          )
        })
        .map((el) => [el.localName, el.id, el.textContent.slice(0, 25), el.clientWidth, el.scrollWidth])
      return [document.documentElement.scrollWidth - width, overflow.slice(0, 8)]
    })
    await screen(page, name + "-" + w + "-" + zoom)
    assert.deepEqual(bad, [0, []], name + " width=" + w + " zoom=" + zoom + " " + JSON.stringify(bad))
  }
  await page.evaluate(() => (document.documentElement.style.fontSize = ""))
  await page.setViewportSize({ width: 1180, height: 820 })
}

async function run() {
  const context = await chromium.launchPersistentContext(path.join(work, "profile"), {
    headless: true,
    channel: "chromium",
    ...(process.env.YTLL_CHROME ? { executablePath: process.env.YTLL_CHROME } : {}),
    args: [
      "--mute-audio",
      "--disable-extensions-except=" + extension,
      "--load-extension=" + extension,
      "--autoplay-policy=no-user-gesture-required",
    ],
    viewport: { width: 1180, height: 820 },
    locale: "ja-JP",
  })
  context.setDefaultTimeout(8000)
  const errors = []
  const track = (page) => page.on("pageerror", (error) => errors.push(String(error)))
  context.on("page", track)
  try {
    const worker = context.serviceWorkers()[0] || (await context.waitForEvent("serviceworker"))
    const ext =
      new URL(worker.url()).origin === "null"
        ? worker.url().split("/background.js")[0]
        : new URL(worker.url()).origin
    assert.equal(ext, "chrome-extension://elkcooikkihlebjenpklclfkbahikdkh")
    const sample = fs.readFileSync(path.join(work, "sample.webm")).toString("base64")
    const html =
      '<!doctype html><html lang="ja"><meta charset="utf-8"><title>見本 - YouTube</title><body style="margin:0"><div id="movie_player" class="html5-video-player" style="position:relative;width:100%;aspect-ratio:16/9"><video style="width:100%" muted src="data:video/webm;base64,' +
      sample +
      '"></video><div class="ytp-caption-window-container">元の字幕</div></div><div id="title"><h1>テスト用の動画</h1></div><input placeholder="input"></body></html>'
    await context.route("https://www.youtube.com/**", (route) =>
      route.fulfill({ contentType: "text/html", body: html }),
    )
    await context.route("https://i.ytimg.com/**", (route) =>
      route.fulfill({
        contentType: "image/svg+xml",
        body: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90"><rect width="160" height="90" fill="#116460"/><text x="50" y="50" fill="white">見本</text></svg>',
      }),
    )
    const tab = context.pages()[0]
    track(tab)
    await worker.evaluate(() => {
      self.reads = { clips: [], panel: 0, reports: 0 }
      self.beforeTracking = self.fetch
      self.fetch = (url, options) => {
        if (url.endsWith("/clip")) self.reads.clips.push(JSON.parse(options.body))
        if (url.includes("/watch?near=")) self.reads.reports++
        if (/\/api\/videos\/[\w-]{11}\?/.test(url)) self.reads.panel++
        return self.beforeTracking(url, options)
      }
    })
    await tab.goto("https://www.youtube.com/watch?v=" + vid)
    await tab.locator("#ytll-overlay .target").waitFor()
    assert.equal(await tab.locator("#ytll-overlay .target").innerText(), "字幕の見本 0")
    assert.equal(await tab.locator(".ytp-caption-window-container").isVisible(), false)
    assert.equal(await tab.locator("#ytll-overlay .speaking").innerText(), "You")
    assert.equal((await api("history"))[0].times, 0)
    await tab.locator("input").focus()
    await tab.keyboard.press("Alt+m")
    await tab.locator("input").blur()
    await tab.locator("video").evaluate((video) => video.play())
    await tab.waitForFunction(() => document.querySelector("video").currentTime > 1.2)
    await tab.keyboard.press("Alt+m")
    await until(async () => (await api("lesson", {})).cards[0]?.reason === "聞き逃し", "miss")
    await screen(tab, "overlay")
    await tab.keyboard.press("Alt+r")
    await tab.waitForFunction(() => document.querySelector("video").playbackRate === 0.8)
    assert.equal(await tab.locator("#ytll-overlay .source").isVisible(), false)
    await tab.waitForFunction(
      () => document.querySelector("video").paused && document.querySelector("video").playbackRate === 1,
    )
    await tab.locator("#ytll-overlay .source").waitFor()
    // Replay locally when paused, keeping the position for continuing.
    await tab.locator("video").evaluate((video) => {
      video.currentTime = 2.3
    })
    await tab.waitForFunction(() => !document.querySelector("video").seeking)
    await tab.keyboard.press("Alt+r")
    await tab
      .locator("#ytll-overlay .notice")
      .filter({ hasText: /保存した音声\s*0\.8×/ })
      .waitFor()
    assert.equal(await tab.locator("#ytll-overlay .source").isVisible(), false)
    await tab.locator("#ytll-overlay .source").waitFor()
    assert.deepEqual(await tab.locator("video").evaluate((v) => [v.paused, v.playbackRate, v.currentTime]), [
      true,
      1,
      2.3,
    ])
    await tab.keyboard.press("Alt+r")
    await tab
      .locator("#ytll-overlay .notice")
      .filter({ hasText: /保存した音声\s*0\.8×/ })
      .waitFor()
    assert.deepEqual(await worker.evaluate(() => self.reads.clips), [{ start: 0, end: 2900 }])
    // Changing scene while the replay is running must not reuse the old word.
    await tab.locator("video").evaluate((video) => {
      video.currentTime = 10.6
    })
    await tab.locator("#ytll-overlay .source").filter({ hasText: /guess/ }).waitFor()
    await tab.keyboard.press("Alt+r")
    await until(async () => (await worker.evaluate(() => self.reads.clips.length)) === 2, "new clip")
    assert.deepEqual(await worker.evaluate(() => self.reads.clips[1]), { start: 8750, end: 12000 })
    await tab.locator("video").evaluate((video) => {
      video.currentTime = 14
    })
    await tab.locator(".ytp-caption-window-container").waitFor()
    const panel = await context.newPage()
    await panel.goto(ext + "/panel.html")
    await tab.bringToFront()
    await panel.locator("#list li").first().waitFor({ state: "attached" })
    assert.equal(await worker.evaluate(() => self.reads.panel), 0)
    // Only the panel can opt into a window, and the same window is sent once.
    const shared = await panel.evaluate(async () => {
      const [tab] = await chrome.tabs.query({ active: true, currentWindow: true })
      const state = (params) => chrome.tabs.sendMessage(tab.id, { to: "content", type: "state", ...params })
      const first = await state({ panel: true })
      const second = await state({ panel: true, known: first.captionKey })
      return [first.cues.length, Boolean(first.captionKey), "cues" in second, "cues" in (await state({}))]
    })
    assert.deepEqual(shared, [6, true, false, false])
    // Saved captions remain readable during a pause in live speech.
    const waiting = await panel.evaluate(async () => {
      const send = chrome.tabs.sendMessage
      chrome.tabs.sendMessage = async (id, request) => {
        const state = await send(id, request)
        if (request.type === "state") {
          state.live = state.recording = true
          state.status.messages = { capture: "音声は届いています。聞き取れる話し声を待っています。" }
        }
        return state
      }
      try {
        await refresh()
        return [$("tools").hidden, $("status").textContent, $("list").childElementCount > 0]
      } finally {
        chrome.tabs.sendMessage = send
      }
    })
    assert.deepEqual(waiting, [true, "", true])
    // An edit changes rev without moving the playhead or changing video.
    await api("videos/" + vid + "/translation", {
      target: "ja",
      changes: [{ start: 21000, end: 23200, text: "Thanks.", tr: "字幕の見本 4", value: "ありがとう。" }],
    })
    await panel.locator("#list .tr").filter({ hasText: "ありがとう。" }).waitFor({ state: "attached" })
    await layout(panel, "panel", true)
    // A stationary pointer must keep its target while playback moves on.
    const held = await panel.evaluate(() => {
      const save = rows[1].querySelector(".save")
      save.dispatchEvent(new PointerEvent("pointermove", { bubbles: true, pointerType: "mouse" }))
      const before = tracking()
      follow(21500)
      const during = tracking()
      document.documentElement.dispatchEvent(new PointerEvent("pointerleave"))
      return [before, during, tracking()]
    })
    assert.deepEqual(held, [false, false, true])
    await panel.setViewportSize({ width: 320, height: 880 })
    await panel.evaluate(() => (document.documentElement.style.fontSize = "200%"))
    await panel.locator("#toggle-tools").click()
    await panel.locator("#query").press("Escape")
    assert.equal(await panel.locator("#follow").isChecked(), true)
    await panel.evaluate(() => (document.documentElement.style.fontSize = ""))
    await panel.setViewportSize({ width: 360, height: 350 })
    await panel.locator("#toggle-tools").press("Tab")
    assert.ok(await panel.evaluate(() => document.activeElement === playheadRow().querySelector(".when")))
    await panel.evaluate(() => {
      centerCurrent()
      pauseTracking()
    })
    assert.equal(await panel.locator("#follow").isChecked(), false)
    await panel.locator("#toggle-tools").click()
    await panel.locator("#query").press("Escape")
    assert.ok(await panel.locator("#resume").isVisible())
    const readingPosition = await panel.evaluate(() => {
      scrollTo({ top: 120, behavior: "instant" })
      return scrollY
    })
    assert.ok(readingPosition > 0)
    await panel.locator("#tab-phrases").click()
    await panel.locator("#tab-lines").click()
    assert.equal(await panel.evaluate(() => scrollY), readingPosition)
    await panel.locator("#resume").click()
    await panel.setViewportSize({ width: 1180, height: 820 })
    await panel.evaluate(() => document.querySelector("#tab-phrases").click())
    await panel.locator("#phrase-note").filter({ hasText: "まだありません" }).waitFor({ state: "attached" })
    await layout(panel, "panel-phrases", true)
    await panel.evaluate(() => document.querySelector("#tab-lines").click())
    await panel.evaluate(() => document.querySelector("#toggle-tools").click())
    await layout(panel, "panel-search", true)
    await panel.locator("#query").fill("guess")
    await panel.locator("#list mark").filter({ hasText: "guess" }).waitFor({ state: "attached" })
    // Search disables automatic scrolling, not the current word. A match
    // must not be marked current outside its original time interval.
    const highlighting = await panel.evaluate(() => {
      const row = document.querySelector("#list li")
      const at = (ms) => {
        follow(ms)
        return [row.hasAttribute("aria-current"), row.querySelector(".speaking")?.textContent ?? ""]
      }
      const times = [at(9200), at(9800), at(12000)]
      settings.highlight = "none"
      render()
      const hidden = document.querySelectorAll("#list .timed-word").length
      settings.highlight = "fill"
      render()
      return { times, hidden }
    })
    assert.deepEqual(highlighting.times, [
      [false, ""],
      [true, "guess"],
      [false, ""],
    ])
    assert.equal(highlighting.hidden, 0)
    const pendingSearch = await panel.evaluate(async () => {
      const send = chrome.runtime.sendMessage
      chrome.runtime.sendMessage = (message) => message.path?.includes("/reader?")
        ? Promise.resolve({error: "サーバーに接続できません"}) : send(message)
      try {
        $("query").value = "almost"
        $("query").dispatchEvent(new Event("input"))
        const hidden = $("list").hidden
        clearTimeout(debounce)
        await search()
        return [hidden, $("list").hidden, $("status").textContent]
      } finally {
        chrome.runtime.sendMessage = send
      }
    })
    assert.deepEqual(pendingSearch.slice(0, 2), [true, true])
    assert.match(pendingSearch[2], /検索できません.*再試行/)
    await panel.locator("#query").press("Enter")
    await panel.locator("#list mark").filter({ hasText: "almost" }).waitFor({ state: "attached" })
    assert.equal(await panel.locator("#list li").count(), 1)
    assert.match(await panel.locator("#list").textContent(), /almost/)
    await panel
      .locator("#list mark")
      .first()
      .evaluate((mark) => {
        const selection = getSelection()
        selection.selectAllChildren(mark)
        mark.closest("li").querySelector("button:last-child").click()
      })
    await until(async () => (await api("phrases")).some((p) => p.text === "almost"), "selection saved")
    const selected = (await api("phrases")).find((p) => p.text === "almost")
    assert.equal(selected.context, "We're almost there.")
    assert.equal(selected.tr, "")
    await panel.locator("#list .save.saved").first().waitFor({state: "attached"})
    await panel.waitForFunction(() => getSelection().isCollapsed)
    await panel.evaluate(() => {
      document.querySelector("#list .save.saved").click()
    })
    await panel.locator("#list .save-note").waitFor({ state: "attached" })
    assert.equal((await api("phrases")).some((p) => p.text === selected.context), false)
    const retry = await panel.evaluate(async () => {
      const send = chrome.runtime.sendMessage
      const offsets = []
      chrome.runtime.sendMessage = (message) => {
        if (!message.path?.includes("/reader?")) return send(message)
        offsets.push(new URLSearchParams(message.path.split("?")[1]).get("offset"))
        return Promise.resolve({ error: "接続失敗" })
      }
      try {
        await search(14)
        const focused = document.activeElement === $("query")
        $("query").dispatchEvent(new KeyboardEvent("keydown", {key: "Enter"}))
        return [focused, offsets]
      } finally {
        chrome.runtime.sendMessage = send
      }
    })
    assert.deepEqual(retry, [true, ["14", "14"]])
    await panel.evaluate(() => $("tab-phrases").click())
    await panel.locator("#phrase-list li").filter({ hasText: "almost" }).waitFor({state: "attached"})
    await api("phrases/" + selected.id, { delete: true })
    await panel.evaluate(() => window.dispatchEvent(new Event("focus")))
    await panel.locator("#phrase-note").filter({ hasText: "まだありません" }).waitFor({state: "attached"})
    assert.equal(await panel.locator("#phrase-list li").count(), 0)
    const popup = await context.newPage()
    await tab.bringToFront()
    await popup.goto(ext + "/popup.html")
    await popup.locator("#controls").waitFor({ state: "attached" })
    for (const part of ["lines", "look", "learn", "video"]) {
      await popup.evaluate((id) => document.querySelector("#tab-" + id).click(), part)
      await layout(popup, "popup-" + part, true)
    }
    await popup.goto(ext + "/menu.html")
    await popup.locator("#method").waitFor()
    await layout(popup, "menu", true)
    await popup.close()
    await panel.close()
    assert.equal(await worker.evaluate(() => self.reads.panel), 0)
    // Before metadata arrives, currentTime may describe a pending seek while
    // /watch still uses the last valid position. Don't fetch at every tick.
    const reports = await worker.evaluate(() => self.reads.reports)
    await tab.locator("video").evaluate((v) => {
      v.removeAttribute("src")
      v.load()
      v.currentTime = 300
    })
    await tab.waitForTimeout(900)
    assert.ok((await worker.evaluate(() => self.reads.reports)) - reports <= 1)
    await tab.locator("video").evaluate((v, src) => {
      v.src = "data:video/webm;base64," + src
    }, sample)
    await tab.waitForFunction(() => document.querySelector("video").readyState >= 3)
    await worker.evaluate(() => {
      self.fetch = self.beforeTracking
    })
    console.log("Real extension, CC fallback, focus, blind replay, side panel and popup OK")

    const ytPage = (p) => p.evaluate(() => document.querySelector("video").play())
    await worker.evaluate(() => {
      self.realFetch = self.fetch
      self.fetch = async () => {
        throw new Error("offline fixture")
      }
    })
    await tab.evaluate((id) => {
      history.pushState({}, "", "/shorts/" + id)
      document.querySelector("video").currentTime = 0
    }, other)
    await ytPage(tab)
    const pending = () =>
      worker.evaluate(async () =>
        Object.keys(await chrome.storage.local.get(null)).filter((key) => key.startsWith("ytll-pending-")),
      )
    await until(async () => (await pending()).length >= 1, "queued history")
    await tab.keyboard.press("Alt+m")
    await until(async () => (await pending()).length >= 2, "queued miss")
    await tab.waitForTimeout(900)
    await tab.evaluate(() => {
      document.querySelector("video").pause()
      history.pushState({}, "", "/")
    })
    await tab.locator("#ytll-overlay").waitFor({ state: "detached" })
    await worker.evaluate(async () => {
      self.fetch = self.realFetch
      retryAfter = 0
      await flushLibrary()
    })
    await until(async () => (await pending()).length === 0, "offline queue drain")
    const history = await api("history")
    assert.equal(history.length, 2)
    assert.equal(history[0].times, 1)
    assert.ok(history[0].watched_ms > 0)
    console.log("SPA navigation, Shorts and offline queue OK")
    const web = await context.newPage()
    const clips = []
    web.on("request", (r) => {
      if (r.url().endsWith("/clip")) clips.push(r.postDataJSON())
    })
    await web.goto(origin + "/#review")
    const button = (label) => web.getByRole("button", { name: label, exact: true }).first()
    await button("原文を見る").waitFor()
    assert.equal(await web.locator("a.brand, .brand a, .brand[tabindex]").count(), 0)
    await web.locator(".lesson-video img").waitFor()
    await web.locator(".lesson-video h2").waitFor()
    await web.locator(".scene-pick img").first().waitFor()
    await web.setViewportSize({ width: 320, height: 440 })
    await web.locator(".scene-pick").last().click()
    await web.waitForFunction(() => {
      const top = Math.max(0, document.querySelector(".top").getBoundingClientRect().bottom)
      const player = document.querySelector(".transport").getBoundingClientRect()
      return player.top >= top && player.top < innerHeight
    })
    await web.locator(".scene-pick").first().click()
    await layout(web, "review")
    await web.getByText("サーバー稼働中", { exact: true }).waitFor()
    await web.route("**/api/health", (route) => route.abort())
    await web.evaluate(() => document.dispatchEvent(new Event("visibilitychange")))
    await web.getByText("サーバー未接続", { exact: true }).waitFor()
    assert.ok(await web.locator("#server-help").isVisible())
    await web.unroute("**/api/health")
    await button("接続を再確認").click()
    await web.getByText("サーバー稼働中", { exact: true }).waitFor()
    assert.ok(await web.locator("#server-help").isHidden())
    const lesson = await api("lesson", {})
    const date = web.getByLabel("聞き取りの日付")
    assert.equal(lesson.previous.length, 2)
    await web.getByText("毎朝4時に更新").waitFor()
    assert.match(await date.locator("option").first().innerText(), /[0-9]/)
    assert.match(await date.locator("option").nth(1).innerText(), /[0-9]/)
    await date.selectOption(lesson.yesterday)
    await web.getByText("当時の評価", { exact: false }).waitFor()
    await button("原文を見る").click()
    await button("意味を見る").click()
    assert.equal(await button("まだ難しい").count(), 0)
    assert.equal(await button("Muse で復習").count(), 0)
    await date.selectOption(lesson.previous[1])
    await web.waitForURL("**/#review/" + lesson.previous[1])
    await web.getByRole("link", { name: "今日に戻る" }).click()
    await web.getByRole("heading", { name: "今日の聞き取り" }).waitFor()
    assert.equal((await api("lesson", {})).done, lesson.done)
    const memo = web.getByLabel("聞こえた言葉のメモ")
    await memo.fill("聞き直したい")
    await web.locator(".scene-pick").nth(1).click()
    assert.equal(await memo.inputValue(), "")
    await web.locator(".scene-pick").first().click()
    assert.equal(await memo.inputValue(), "聞き直したい")
    const mark = lesson.cards.find((c) => c.video_id === other)
    assert.equal(mark.reason, "聞き逃し")
    await button("Muse で復習").click()
    await button("利用枠を確認").click()
    await web.locator(".modal").getByText("見本　再開予定", { exact: false }).waitFor()
    await layout(web, "muse")
    const download = web.waitForEvent("download")
    await button("ファイルに保存").click()
    const data = fs.readFileSync(await (await download).path(), "utf8")
    assert.ok(data.includes(mark.key) && !data.includes("テスト用"))
    await web.locator("#muse-result").fill(JSON.stringify([{ key: mark.key, grade: 1 }]))
    await button("取り込む").click()
    await web.getByText("1件の結果を記録しました。").waitFor()
    await web.getByLabel("再生速度").first().selectOption("0.8")
    await button("再生").click()
    await web.waitForFunction(() => document.querySelector("audio")?.currentTime > 0)
    const lessonAudio = web.locator("article.lesson audio").first()
    assert.equal(await lessonAudio.evaluate((node) => node.playbackRate), 0.8)
    assert.equal(await web.locator(".sentence").isVisible(), false)
    await web.getByLabel("聞こえた言葉のメモ").fill("Y'know")
    await button("原文を見る").click()
    await web.getByText("同じ表現の別の形です。", { exact: false }).waitFor()
    assert.equal(await web.locator(".reveal bdi:visible").textContent(), "Y'know")
    const lessonRequests = clips.length
    await web
      .locator(".sentence .timed-word")
      .nth(1)
      .evaluate((word) => {
        getSelection().selectAllChildren(word)
        word.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
      })
    await button("選んだ部分を再生").click()
    await web.waitForFunction(() => document.querySelector("article.lesson audio")?.currentTime > 0)
    assert.ok(await lessonAudio.evaluate((a) => a.duration < 1 && a.playbackRate === 0.8))
    assert.equal(clips.length, lessonRequests)
    await web.evaluate(() => getSelection().removeAllRanges())
    await button("意味と自己評価へ").click()
    await layout(web, "revealed")
    await button("字幕を隠して等速で再生").click()
    assert.equal(await web.locator(".sentence").isVisible(), false)
    await web.waitForFunction(() => document.querySelector("article.lesson audio")?.currentTime > 0)
    assert.ok(await lessonAudio.evaluate((a) => a.duration > 2))
    assert.equal(await lessonAudio.evaluate((node) => node.playbackRate), 1)
    await button("原文を見る").click()
    await button("意味と自己評価へ").click()
    await web.getByText("対象の表現", { exact: false }).waitFor()
    assert.equal(await web.locator(".reveal strong + bdi").last().textContent(), "You know")
    await button("聞き直して分かった").click()
    await web.getByText("2 / 3 問終了").waitFor()
    await web.getByText("を評価しました。次回の復習は", { exact: false }).waitFor()
    await web.goto(origin + "/#history")
    await web.locator(".videos > li").first().waitFor()
    const storage = web.getByRole("combobox", {name: "動画・音声の保存"})
    await storage.selectOption("pc")
    await until(async () => (await web.locator(".videos > li").count()) === 1, "saved here")
    await button("未視聴").click()
    await web.getByText("当てはまる動画はありません。").waitFor()
    assert.equal(await storage.inputValue(), "pc")
    await button("すべて").click()
    await storage.selectOption("all")
    await button("動画を追加").click()
    await button("過去の再生履歴から").click()
    await web.locator("#takeout").setInputFiles({
      name: "history.json",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify([{ titleUrl: "https://example.org/", time: "2026-03-20T12:34:00Z" }]),
      ),
    })
    await button("取り込む").click()
    await web.getByText(/取り込みました.*1件は対象外/).waitFor()
    await web.locator("#takeout").setInputFiles({
      name: "history.json",
      mimeType: "application/json",
      buffer: Buffer.from(
        JSON.stringify([{ titleUrl: "https://youtu.be/abcde123456", time: "2022-03-20T12:34:00Z" }]),
      ),
    })
    await button("取り込む").click()
    await web.getByText(/取り込みました.*1本の字幕を予約/).waitFor()
    await button("閉じる").click()
    await web.goto(origin + "/#exports")
    await button("履歴の字幕取得を一時停止").click()
    await button("履歴の字幕取得を再開").waitFor()
    const usagePath = "**/api/exports?view=usage"
    await web.route(usagePath, route => route.abort(), { times: 1 })
    await web.reload()
    await web.getByRole("heading", {name: "作成状況を読み込めませんでした"}).waitFor()
    await web.route(usagePath, route => route.fulfill({ json: {
      pending: false,
      jobs: [{ video_id: vid, mode: "captions", title: "限定動画", tab_only: true, state: "failed",
        message: "再生中の部分の字幕を作れます。" }],
      recent: [{ id: vid, title: "見本", updated: 1, total: [
        { provider: "claude", batches: 328, windows: { "5時間": { points: 4, measured: 327 } } },
        { provider: "codex", batches: 2, windows: { "週間": { points: 0, measured: 2 } } },
        { provider: "hermes", batches: 1, windows: {} },
      ] }],
    } }))
    await button("もう一度読み込む").click()
    await web.getByText("再生が必要", { exact: true }).waitFor()
    assert.match(await web.locator(".jobs a").getAttribute("href"), /youtube\.com\/watch/)
    assert.equal(await button("もう一度試す").count(), 0)
    const report = await web.locator(".translation-usage").innerText()
    assert.match(report, /翻訳依頼 328回/)
    assert.match(report, /うち327回分を計測/)
    assert.match(report, /5時間枠 ＋4ポイント/)
    assert.match(report, /翻訳前後で同じ値/)
    assert.match(report, /使用率を取得できません/)
    await layout(web, "translation-usage")
    await web.unroute(usagePath)
    await web.goto(origin + "/#history")
    await web.locator(".videos > li").first().waitFor()
    await layout(web, "history")
    await button("保存・管理").click()
    await button("字幕をファイルに保存…").click()
    await layout(web, "save")
    const subtitles = path.join(work, "学習メモ", "字幕")
    assert.equal(await web.locator(".modal .choose-folder svg").count(), 1)
    await web.getByLabel("字幕の保存先", { exact: true }).fill(subtitles)
    await layout(web, "save-folder")
    await button("保存する").click()
    await web.getByText(/字幕を保存しました。/).waitFor()
    const files = fs.readdirSync(subtitles)
    assert.equal(files.length, 1)
    assert.ok(files[0].endsWith(".srt") && fs.readFileSync(path.join(subtitles, files[0]), "utf8").includes("-->"))
    await button("保存・管理").click()
    await button("字幕をファイルに保存…").click()
    await web.locator(".modal textarea").waitFor()
    assert.equal(await web.locator(".modal textarea").inputValue(), subtitles)
    assert.equal(await web.locator("#message").isVisible(), false)
    await button("やめる").click()
    assert.equal((await api("ping")).settings.subtitle_dir, subtitles)
    await web.getByLabel("動画・音声の保存").selectOption("pc")
    await until(async () => (await web.locator(".videos li:visible").count()) === 1, "saved media")
    await web.getByLabel("動画・音声の保存").selectOption("all")
    await web.getByLabel("動画を探す").fill("guess")
    await web.locator('a.name[href="#read/' + vid + '?q=guess"]').click()
    await web.waitForURL("**/#read/" + vid + "/9300")
    assert.equal(await web.getByLabel("字幕を絞り込む").inputValue(), "guess")
    assert.equal(await web.locator(".transcript li").count(), 1)
    await web.goBack()
    await web.getByLabel("動画を探す").fill("you know")
    await button("全履歴から場面を聞き比べる").click()
    await web.getByText("が字幕・訳にある場面", { exact: false }).waitFor()
    await web.locator(".scene .play:not(.online)").first().click()
    await web.waitForFunction(() => [...document.querySelectorAll("audio")].some((a) => a.currentTime > 0))
    await web.locator(".scene summary").first().click()
    await layout(web, "examples")
    assert.equal(await web.locator(".comparison .transport").count(), 1)
    const originalScene = await web.locator(".comparison .scene > a").getAttribute("href")
    const otherScene = (await button("次の場面").isEnabled()) ? "次の場面" : "前の場面"
    await button(otherScene).click()
    await until(
      async () => (await web.locator(".comparison .scene > a").getAttribute("href")) !== originalScene,
      "different occurrence",
    )
    assert.equal(await web.locator(".comparison .transport").count(), 1)
    await button("聞き比べを閉じる").click()
    assert.equal(await web.locator(".comparison").isVisible(), false)
    await web.goto(origin + "/#practice/" + vid)
    await web.locator(".lesson").waitFor()
    await layout(web, "practice")
    await web.evaluate(() => {
      const create = URL.createObjectURL
      window.readerWaves = []
      URL.createObjectURL = (blob) => {
        if (blob.type === "audio/wav") window.readerWaves.push(blob)
        return create(blob)
      }
    })
    await web.getByRole("link", { name: "字幕を読む" }).first().click()
    await web.locator(".transcript li").first().waitFor()
    const divider = web.getByRole("separator", { name: "字幕と動画の幅" })
    const leftWidth = () => web.locator(".reader-body").evaluate((b) => b.offsetWidth)
    const initial = await leftWidth()
    const handle = await divider.boundingBox()
    await web.mouse.move(handle.x + handle.width / 2, handle.y + 25)
    await web.mouse.down()
    await web.mouse.move(handle.x - 125, handle.y + 25, { steps: 8 })
    await web.mouse.up()
    assert.ok(await leftWidth() < initial - 80)
    await divider.press("ArrowRight")
    await divider.press("Enter")
    assert.equal(await leftWidth(), initial)
    assert.equal(await web.locator(".reader-controls button").count(), 3)
    await web.getByLabel("字幕を絞り込む").fill("I guess")
    await until(async () => (await web.locator(".transcript li").count()) === 1, "query in transcript")
    await web.locator(".transcript li button").click()
    await web.locator(".transcript li.reading .speaking").first().waitFor()
    const audio = web.locator(".reader-player audio")
    await audio.evaluate((a) => {
      a.pause()
      a.currentTime = 0.65
    })
    await web.getByLabel("再生位置").evaluate((r) => {
      r.value = 660
      r.dispatchEvent(new Event("input"))
    })
    assert.equal(await web.locator(".transcript .speaking").textContent(), "guess")
    await layout(web, "reader")
    await web.locator("body").evaluate((b) => b.focus())
    await web.keyboard.press("s")
    assert.equal(await audio.evaluate((a) => a.playbackRate), 0.8)
    await web.keyboard.press("l")
    assert.equal(await audio.evaluate((a) => a.loop), true)
    await web.keyboard.press("l")
    await web.keyboard.press("r")
    await web.waitForFunction(() => document.querySelector(".reader-player audio").currentTime > 0)
    await web.keyboard.press("k")
    await web.waitForFunction(() => document.querySelector(".reader-player audio").paused)
    const fullRequests = clips.length
    await web
      .locator(".transcript .original .timed-word")
      .nth(1)
      .evaluate((word) => {
        getSelection().selectAllChildren(word)
        word.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
      })
    // Changing preferences between selection and playback must also affect
    // a locally prepared excerpt. Selecting text never requests another WAV.
    await web.getByLabel("再生速度").selectOption("0.75")
    await web.locator(".reader-player .loop").click()
    assert.equal(clips.length, fullRequests)
    await button("選んだ部分を再生").click()
    await web.waitForFunction(() => document.querySelector(".reader-player audio")?.currentTime > 0)
    assert.ok(await audio.evaluate((a) => a.duration > 0.9 && a.duration < 1.01 && a.playbackRate === 0.75))
    assert.equal(await web.getByLabel("再生速度").inputValue(), "0.75")
    assert.equal(clips.length, fullRequests)
    // "guess" spans 9700–10500 ms. Include the normal 80/100 ms margins
    // and compare every sample to the sentence that starts at 9300 ms.
    const identical = await web.evaluate(async () => {
      const [sentence, word] = await Promise.all(
        window.readerWaves.slice(-2).map(async (b) => new Uint8Array(await b.arrayBuffer())),
      )
      const header = word.byteLength - 980 * 48
      if (header < 44 || new DataView(word.buffer).getUint32(header - 4, true) !== 980 * 48) return false
      return word.subarray(header).every((value, i) => value === sentence[header + 320 * 48 + i])
    })
    assert.ok(identical, "the chosen word contains exactly the original PCM samples")
    assert.equal(await audio.evaluate((a) => a.loop), true)
    await layout(web, "word-excerpt")
    await web.locator(".reader-player .loop").click()
    await button("文全体を再生").click()
    await web.waitForFunction(() => document.querySelector(".reader-player audio")?.currentTime > 0)
    assert.ok(await audio.evaluate((a) => a.duration > 2 && !a.loop))
    await button("選んだ部分を再生").click()
    await web.waitForFunction(() => document.querySelector(".reader-player audio")?.currentTime > 0)
    assert.ok(await audio.evaluate((a) => a.duration < 1 && !a.loop && a.playbackRate === 0.75))
    assert.equal(clips.length, fullRequests)
    await button("文全体を再生").click()
    await web.waitForFunction(() => document.querySelector(".reader-player audio")?.duration > 2)
    await button("場面を聞き比べる").click()
    await web.locator(".modal .comparison .scene a").first().waitFor()
    assert.equal(await web.getByLabel("聞き比べる表現").inputValue(), "guess")
    await web.getByLabel("聞き比べる表現").fill("does-not-appear")
    await web.getByLabel("聞き比べる表現").press("Enter")
    await web.locator(".modal").getByText("履歴の字幕に見つかりませんでした。").waitFor()
    await web.getByLabel("聞き比べる表現").fill("you know")
    await web.getByLabel("聞き比べる表現").press("Enter")
    await web.locator(".modal .comparison .transport").waitFor()
    await layout(web, "compare-dialog")
    await web.keyboard.press("Escape")
    await web.locator(".modal").waitFor({ state: "detached" })
    assert.equal(await web.locator(".comparison .transport").count(), 0)
    await web.evaluate(() => getSelection().removeAllRanges())
    await web.locator(".transcript li button").click()
    await button("フレーズに保存").click()
    await button("フレーズに保存済み").waitFor()
    assert.ok(await button("フレーズに保存済み").isDisabled())
    await until(
      async () => (await api("phrases")).some((p) => p.text === "I guess that works."),
      "saved from reader",
    )
    await button("Muse で解説").click()
    await button("送信して解説を作る").click()
    await web.getByText("見本の解説").waitFor()
    await layout(web, "explanation")
    await button("訳を編集").click()
    await web.locator("#translation-0").fill("それでよさそう。")
    await layout(web, "translation-edit")
    await button("変更を保存").click()
    await web.locator(".transcript").getByText("それでよさそう。").waitFor()
    await button("訳を編集").click()
    await web.getByLabel("元の訳に戻す").check()
    await button("変更を保存").click()
    await web.locator(".transcript").getByText("字幕の見本 2").waitFor()
    await web.getByLabel("移動する時刻").fill("0:00")
    await button("移動").click()
    await until(async () => (await web.locator(".transcript li").count()) === 6, "time jump")
    await layout(web, "transcript")
    const follow = web.getByLabel("次の区間も続けて再生")
    const repeat = web.locator(".reader-player .loop")
    await follow.check()
    await repeat.click()
    assert.equal(await follow.isChecked(), false)
    await follow.check()
    assert.equal(await repeat.getAttribute("aria-pressed"), "false")
    await follow.uncheck()
    assert.equal(await web.locator(".prev-line").isDisabled(), true)
    await web.locator(".next-line").click()
    await web.waitForURL("**/#read/" + vid + "/4500")
    await web.locator(".prev-line").click()
    await web.waitForURL("**/#read/" + vid + "/0")
    await web.getByLabel("移動する時刻").fill("0:09")
    await button("移動").click()
    await web.waitForURL("**/#read/" + vid + "/9300")
    await web.getByLabel("移動する時刻").fill("0:24")
    await button("移動").click()
    await web.waitForURL("**/#read/" + vid + "/24000")
    assert.equal(await web.locator(".next-line").isDisabled(), true)
    await web.locator(".mode-nav").getByRole("link", {name:"聞き取り"}).click()
    await web.locator(".scene-pick[aria-current] time").filter({ hasText: "0:24" }).waitFor()
    await checkClipFallback(context)
    await web.goto(origin + "/#phrases")
    await web.locator(".phrases>li").first().waitFor()
    const added = await api("phrases", {video_id: vid, start: 22000, end: 22800, text: "Saved in another tab"})
    await web.evaluate(() => document.dispatchEvent(new Event("visibilitychange")))
    await web.locator(".phrases>li").filter({ hasText: "Saved in another tab" }).waitFor()
    await api("phrases/" + added.id, {delete: true})
    await web.route("**/api/phrases?*", (route) => route.abort())
    await web.route("**/api/health", (route) => route.abort())
    await web.getByLabel("フレーズを探す").fill("guess that works.")
    await web.getByText("再接続するとフレーズを表示します。").waitFor()
    await web.getByText("サーバー未接続").waitFor()
    await web.unroute("**/api/phrases?*")
    await web.unroute("**/api/health")
    await button("接続を再確認").click()
    await until(async () => (await web.locator(".phrases>li").count()) === 1, "saved phrase")
    await web.getByLabel("I guess that works. を再生").click()
    await web.waitForFunction(() => document.querySelector(".phrase-preview audio")?.currentTime > 0)
    const inline = web.locator(".phrases .phrase-play").first()
    await web.locator(".phrase-preview .loop").click()
    await inline.click()
    await web.waitForFunction(() => document.querySelector(".phrase-preview audio")?.paused)
    await inline.click()
    await web.waitForFunction(() => !document.querySelector(".phrase-preview audio")?.paused)
    await layout(web, "phrases")
    await button("プレーヤーを閉じる").click()
    assert.equal(await web.locator(".phrase-preview").count(), 0)
    await button("場面を聞き比べる").click()
    await web.locator(".modal .comparison .transport").waitFor()
    assert.equal(await web.getByLabel("聞き比べる表現").inputValue(), "I guess that works.")
    await web.keyboard.press("Escape")
    await web.locator(".modal").waitFor({ state: "detached" })
    await button("訳・メモ").click()
    await web.locator("#phrase-memo").fill("雑談の表現")
    await web.route("**/api/phrases/*", (route) => route.abort())
    await web.route("**/api/health", (route) => route.abort())
    await button("変更を保存").click()
    await web.locator(".modal").getByText(/サーバーに接続できませんでした/).waitFor()
    await web.getByText("サーバー未接続").waitFor()
    await web.unroute("**/api/phrases/*")
    await web.unroute("**/api/health")
    await web.evaluate(() => document.dispatchEvent(new Event("visibilitychange")))
    await web.locator(".modal").getByText(/サーバーに再接続しました/).waitFor()
    assert.equal(await web.locator("#phrase-memo").inputValue(), "雑談の表現")
    await layout(web, "phrase-edit")
    await button("変更を保存").click()
    await web.locator(".phrases").getByText("雑談の表現").waitFor()
    await web.getByLabel("フレーズを探す").fill("雑談の表現")
    await web.getByLabel("フレーズを探す").press("Enter")
    await web.locator(".phrases").getByText("雑談の表現").waitFor()
    await button("候補に戻す").click()
    await web.getByText("候補に戻しました。").waitFor()
    await button("候補 1").click()
    await button("学習に追加").click()
    await web.getByText("学習中に追加しました。").waitFor()
    await button("学習中 1").click()
    await button("削除").click()
    await button("やめる").click()
    await button("検索を解除してすべて表示").click()
    assert.equal(await web.getByLabel("フレーズを探す").inputValue(), "")
    await web.getByLabel("フレーズを探す").fill("雑談の表現")
    await web.getByLabel("フレーズを探す").press("Enter")
    await until(async () => (await web.locator(".phrases>li").count()) === 1, "edited phrase")
    await web.locator(".phrases a").first().click()
    await web.getByText("見本の解説").waitFor()
    await button("フレーズに保存済み").waitFor()
    await web.goto(origin + "/#settings")
    await web.locator("[name=daily]").waitFor()
    await layout(web, "settings")
    await web.getByText("保存済みの訳は残ります。", { exact: false }).waitFor()
    await web.locator("[name=ai]").selectOption("local")
    await web.getByText("英語の音声・字幕を日本語に訳します。", { exact: false }).waitFor()
    await web.locator("[name=learning]").selectOption("es")
    await web.locator("[name=ai] option[value=local]").waitFor({state:"detached"})
    await web.locator("[name=ai]").selectOption("off")
    await web.getByText("保存済みの訳は残ります。", { exact: false }).waitFor()
    await api("videos/abcde123456/miss", { pos: 12700 })
    await web.goto(origin + "/#review")
    await web.getByRole("heading", { name: "字幕待ちの聞き逃し" }).waitFor()
    assert.ok((await web.locator('a[href="#practice/abcde123456/12700"]').first().innerText()).startsWith("0:12"))
    assert.equal(await web.locator(".scene-pick").count(), (await api("lesson", {})).cards.length)
    await layout(web, "caption-pending")
    assert.deepEqual(errors, [])
    console.log("Desktop, 320 CSS px, 200% type, original audio, search, Muse handoff, grading OK")
  } finally {
    await context.close()
  }
}

// A future server might send audio with a different sample rate. Play it
// normally, but ask that server to cut the word instead of guessing offsets.
async function checkClipFallback(context) {
  const page = await context.newPage()
  const requests = []
  await page.route("**/clip", async (route) => {
    requests.push(route.request().postDataJSON())
    if (requests.length !== 1) return route.continue()
    const response = await route.fetch()
    const wav = await response.body()
    const fmt = wav.indexOf("fmt ") + 8
    wav.writeUInt32LE(12000, fmt + 4)
    wav.writeUInt32LE(24000, fmt + 8)
    await route.fulfill({ response, body: wav })
  })
  await page.goto(origin + "/#read/" + vid + "/9300")
  await page.locator(".reader-player .scrub:enabled").waitFor()
  await page
    .locator(".transcript li[aria-current] .timed-word")
    .nth(1)
    .evaluate((word) => {
      getSelection().selectAllChildren(word)
      word.dispatchEvent(new MouseEvent("mouseup", { bubbles: true }))
    })
  const play = page.getByRole("button", { name: "選んだ部分を再生" })
  await play.waitFor()
  assert.deepEqual(requests, [{ start: 9300, end: 12000 }])
  await play.click()
  await page.waitForFunction(() => document.querySelector(".reader-player audio")?.currentTime > 0)
  assert.deepEqual(requests[1], { start: 9620, end: 10600 })
  assert.equal(requests.length, 2)
  // An error page or an empty error object should leave an actionable message,
  // and the failed request must not be retained on the next attempt.
  for (const body of ["<html></html>", "{}"]) {
    await page.route("**/clip", (route) => route.fulfill({ status: 503, body }), { times: 1 })
    await page.goto(origin + "/#settings")
    await page.locator("select[name=ai]").waitFor()
    await page.goto(origin + "/#read/" + vid + "/9300")
    await page
      .locator("#message.failed")
      .filter({ hasText: /音声を読み込めませんでした/ })
      .waitFor()
    await page.locator("#message button").click()
  }
  await page.getByRole("button", { name: "再生", exact: true }).first().click()
  await page.waitForFunction(() => document.querySelector(".reader-player audio")?.currentTime > 0)
  await page.close()
}

run().catch((error) => {
  console.error(error)
  process.exitCode = 1
})
