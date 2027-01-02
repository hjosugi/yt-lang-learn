const test = require("node:test")
const assert = require("node:assert/strict")
const fs = require("node:fs")
const path = require("node:path")
const { ytllErrorText } = require("../extension/errors.js")

const warn = console.warn
test.before(() => (console.warn = () => {}))
test.after(() => (console.warn = warn))

const japanese = /[\u3040-\u30ff\u4e00-\u9fff]/

test("the browser's English becomes what to do", () => {
  const cases = [
    ["Extension context invalidated.", "再読み込み"],
    ["Could not establish connection. Receiving end does not exist.", "接続が切れました"],
    ["A listener indicated an asynchronous response, but the message channel closed", "接続が切れました"],
    ["Extension has not been invoked for the current page (see activeTab permission).", "アイコンを押し直して"],
    ["Cannot capture a tab with an active stream.", "別の取り込み"],
    ["Chrome pages cannot be captured.", "動画のタブ"],
    ["Only a single offscreen document may be created.", "少し待って"],
    [new DOMException("play() failed because the user didn't interact", "NotAllowedError"), "許可しません"],
    [new DOMException("The element has no supported sources.", "NotSupportedError"), "再生できません"],
    ["QUOTA_BYTES quota exceeded", "保存容量"],
    [new TypeError("Failed to fetch"), "接続できません"],
    [new DOMException("signal timed out", "TimeoutError"), "応答がありません"],
    [new TypeError("Cannot read properties of undefined (reading 'cues')"), "問題が起きました"],
    [new Error(""), "問題が起きました"],
    [undefined, "問題が起きました"],
    [{ code: 42 }, "問題が起きました"],
  ]
  for (const [error, expected] of cases) {
    const text = ytllErrorText(error)
    assert.ok(japanese.test(text) && text.includes(expected), `${error} -> ${text}`)
    assert.ok(!/[A-Za-z]{4,} [a-z]{3,} [a-z]{3,}/.test(text), text)
  }
})

test("our own sentences pass unchanged", () => {
  assert.equal(ytllErrorText(new Error("保存する文がありません")), "保存する文がありません")
})

test("no screen shows a caught error without the mapping", () => {
  const folders = ["../extension", "../ytll/web"].map((folder) => path.join(__dirname, folder))
  for (const folder of folders) {
    for (const name of fs.readdirSync(folder).filter((n) => n.endsWith(".js") && !n.endsWith(".min.js"))) {
      if (name === "errors.js" || name === "background.js") continue // background only relays
      for (const line of fs.readFileSync(path.join(folder, name), "utf8").split("\n")) {
        const shown = /\bsay\([^)]*\b(?:e|error)\.message|\+\s*(?:e|error)\.message|textContent = (?:e|error)\.message|String\(error\)/
        assert.ok(!shown.test(line), `${name}: ${line.trim()}`)
      }
    }
  }
})
