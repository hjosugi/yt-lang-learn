import { storage, saveLocations, driveProgress } from "./storage.js"
import { planUsage, speechUsage, providers, recentUsage, usageLines, usageNote } from "./usage.js"
import { practice, showReview, stopSound } from "./listen.js"
import { showHistory } from "./videos.js"
import { showPhrases } from "./phrases.js"
import { clearClips } from "./player.js"
export { action, api, choice, clock, day, el, link, main, modal, say, switcher, watch }
let page = new AbortController()
export const onPage = () => ({ signal: page.signal })

const main = document.getElementById("main")
const message = document.getElementById("message")

let pendingList, listRequest = 0
const disconnected = "サーバーに接続できませんでした。自動で再確認します。"
const checkServer = ytllWatchServer(async () => {
  const response = await fetch("/api/health", {
    headers: { "X-YTLL": "1" }, cache: "no-store", signal: AbortSignal.timeout(3000),
  })
  return response.ok ? response.json() : null
}, (result) => {
  if (result && pendingList) {
    const { retry, signal } = pendingList
    pendingList = null
    if (!signal.aborted) retry().catch((error) => {
      if (!signal.aborted) say(ytllErrorText(error), true)
    })
  }
  const failure = main.querySelector("[data-connection-failure]")
  if (result && failure) failure.textContent = "サーバーに接続できています。もう一度読み込んでください。"
  if (result && !message.hidden && message.hasAttribute("data-connection-failure"))
    say("サーバーに再接続しました。もう一度操作してください。", false, true)
})

/** el("p.note", {title: "…"}, "text", child) — text is always text, never HTML. */
function el(tag, props = {}, ...children) {
  const [name, ...classes] = tag.split(".")
  const node = document.createElement(name)
  if (classes.length) node.className = classes.join(" ")
  for (const [key, value] of Object.entries(props)) {
    if (key.startsWith("on")) node.addEventListener(key.slice(2), value)
    else if (key in node) node[key] = value
    else node.setAttribute(key, value)
  }
  node.append(...children.filter((child) => child !== null && child !== undefined && child !== ""))
  return node
}

// Re-run only the latest interrupted list query on this page. Writes need a deliberate retry.
export async function readList(path, retry) {
  const request = ++listRequest
  const { signal } = onPage()
  pendingList = null
  try {
    return await api(path)
  } catch (error) {
    if (signal.aborted || request !== listRequest) return null
    if (error.message !== disconnected) throw error
    pendingList = { retry, signal }
    return null
  }
}

async function api(path, body) {
  let response
  const signal = page.signal
  try {
    response = await fetch(path, {
      method: body === undefined ? "GET" : "POST",
      signal: body === undefined ? signal : undefined,
      headers: { "X-YTLL": "1", ...(body === undefined ? {} : { "Content-Type": "application/json" }) },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
  } catch (error) {
    if (signal.aborted) throw error
    checkServer()
    throw new Error(disconnected)
  }
  const value = await response.json()
  if (!response.ok) throw new Error(value.error)
  return value
}

/** Stays in view wherever the page is scrolled to, and goes inside a dialog so as not to cover its
    buttons. Errors and work in progress wait to be closed. */
let fading
function say(text, failed = false, stay = failed) {
  clearTimeout(fading)
  message.toggleAttribute("data-connection-failure", text === disconnected)
  message.querySelector("p").textContent = failed && text !== disconnected ? `できませんでした。${text}` : text
  message.hidden = !text
  message.classList.toggle("failed", failed)
  const place = document.querySelector(".modal.show .modal-body") ?? document.body
  if (message.parentNode !== place) place.append(message)
  if (text && place !== document.body) message.scrollIntoView({ block: "nearest" })
  if (text && !stay)
    fading = setTimeout(() => {
      message.hidden = true
    }, 8000)
}
message.querySelector("button").addEventListener("click", () => say(""))

/** Runs a button's work, blocks a second press meanwhile, and shows what went wrong. */
function action(label, work, primary = false, small = false) {
  return el(
    `button.btn.${primary ? "btn-primary" : "btn-outline-secondary"}${small ? ".btn-sm" : ""}`,
    {
      type: "button",
      onclick: async (event) => {
        const button = event.currentTarget
        button.disabled = true
        say("")
        try {
          await work(button)
        } catch (error) {
          if (error.name !== "AbortError") say(ytllErrorText(error), true)
        } finally {
          button.disabled = button.getAttribute("aria-disabled") === "true"
        }
      },
    },
    label,
  )
}

/** Shows one part at a time: filters and the parts of a page. */
function switcher(label, options, current, pick) {
  const box = el("div.switch", { role: "group", "aria-label": label })
  for (const [key, text] of options) {
    box.append(
      el(
        "button",
        {
          type: "button",
          "aria-pressed": String(key === current),
          onclick: async (event) => {
            for (const button of box.children)
              button.setAttribute("aria-pressed", String(button === event.currentTarget))
            try {
              await pick(key)
            } catch (error) {
              say(ytllErrorText(error), true)
            }
          },
        },
        text,
      ),
    )
  }
  return box
}

let choices = 0
/** Radio buttons with a line that says what each one means. `.value()` is the one chosen. */
function choice(title, name, options, current, changed) {
  const box = el("fieldset.choice", {}, el("legend", {}, title))
  for (const [value, label, note] of options) {
    const id = `choice-${++choices}`
    box.append(
      el(
        "div.form-check",
        {},
        el("input.form-check-input", {
          type: "radio",
          name,
          id,
          value,
          checked: value === current,
          onchange: () => changed?.(value),
        }),
        el("label.form-check-label", { htmlFor: id }, label, note ? el("span.note", {}, note) : null),
      ),
    )
  }
  box.value = () => box.querySelector("input[type=radio]:checked").value
  return box
}

/** Opens a dialog and returns the function that closes it. */
function modal(title, body, button) {
  stopSound()
  say("")
  const box = el(
    "div.modal",
    { tabIndex: -1, "aria-labelledby": "modal-title" },
    el(
      "div.modal-dialog.modal-dialog-scrollable",
      {},
      el(
        "div.modal-content",
        {},
        el(
          "div.modal-header",
          {},
          el("h2.modal-title", { id: "modal-title" }, title),
          el("button.btn-close", { type: "button", "aria-label": "閉じる", "data-bs-dismiss": "modal" }),
        ),
        el("div.modal-body", {}, ...body),
        button
          ? el(
              "div.modal-footer",
              {},
              el(
                "button.btn.btn-outline-secondary",
                { type: "button", "data-bs-dismiss": "modal" },
                "やめる",
              ),
              button,
            )
          : null,
      ),
    ),
  )
  document.body.append(box)
  box.addEventListener("hidden.bs.modal", () => {
    if (box.contains(message)) {
      message.hidden = true
      document.body.append(message)
    }
    window.bootstrap.Modal.getInstance(box)?.dispose()
    box.remove()
  })
  const shown = new window.bootstrap.Modal(box)
  shown.show()
  return () => shown.hide()
}

const clock = (ms) => {
  const s = Math.floor(ms / 1000)
  const pad = (n) => String(n).padStart(2, "0")
  return s >= 3600
    ? `${Math.floor(s / 3600)}:${pad(Math.floor(s / 60) % 60)}:${pad(s % 60)}`
    : `${Math.floor(s / 60)}:${pad(s % 60)}`
}
const day = (seconds) =>
  new Date(seconds * 1000).toLocaleString("ja-JP", { dateStyle: "medium", timeStyle: "short" })
const watch = (id, ms = 0) =>
  `https://www.youtube.com/watch?v=${id}` + (ms >= 1000 ? `&t=${Math.floor(ms / 1000)}s` : "")
const link = (href, text) => el("a", { href, target: "_blank", rel: "noreferrer" }, text)

// ---- exports ------------------------------------------------------------------------------------

const STATES = { cancelled: "キャンセル済み", cancelling: "停止中", saving: "保存中", paused: "一時停止中", waiting: "待機中", running: "作成中", done: "完了", failed: "失敗" }

async function showExports() {
  const { jobs, recent, pending } = await api("/api/exports?view=usage")
  const files = await api("/api/exports/drive")
  const takeout = jobs.find((job) => job.mode === "takeout")
  const paused = takeout?.state === "paused"
  const actions = (job) => {
    if (job.mode === "takeout" || ["saving", "cancelling"].includes(job.state)) return null
    const path = ["captions", "full"].includes(job.mode) ? `/api/videos/${job.video_id}` : `/api/exports/${job.id}`
    const button = (label, operation, body = {}) => action(label, async () => {
      await api(path + operation, body)
      if (location.hash === "#exports") await open()
    }, false, true)
    if (["running", "waiting"].includes(job.state)) return button("キャンセル", "/cancel", { mode: job.mode })
    return el("div.bar", {},
      job.tab_only ? link(watch(job.video_id, job.last_caption),
        job.last_caption ? "YouTube で " + clock(job.last_caption) + " から開く ↗" : "YouTube で開く ↗")
        : job.mode === "captions" && !job.final
          ? button(job.state === "failed" ? "もう一度試す" : "再開", "/retry") : null,
      button("一覧から外す", "/cancel", { dismiss: true }),
    )
  }
  const finished = (job) => ["done", "cancelled"].includes(job.state)
  const jobList = (jobs) =>
    jobs.length
      ? el(
          "ul.jobs",
          {},
          ...jobs.map((job) =>
            el(
              "li",
              {},
              el(job.state === "failed" && !job.tab_only ? "span.failed" : "span", {},
                job.tab_only ? "再生が必要" : job.final ? "作れません"
                  : job.path && job.state === "done" ? "PCへの保存完了" : STATES[job.state]),
              el(
                "div",
                {},
                el("h2", {}, job.mode === "full"
                  ? el("a", { href: "#visits/" + job.video_id }, job.title || job.video_id)
                  : job.title || job.video_id),
                job.mode === "takeout" ? null : el("p.note", {}, job.mode === "full" ? "全編の字幕と翻訳" : job.mode ? "字幕の作成" : "動画の書き出し"),
                el("p.note", {}, job.path || job.message),
                job.last_caption ? el("p.note", {}, "最後に保存した字幕の位置　" + clock(job.last_caption)) : null,
                job.usage?.length ? el("div.stack.tight", {},
                  el("strong", {}, "今回の全編翻訳中の使用率の変化"), usageLines(job.usage), usageNote()) : null,
              ),
              actions(job),
            ),
          ),
        )
      : ""
  main.replaceChildren(
    el(
      "div.bar.apart",
      {},
      el("h1", {}, "作成状況"),
      recent.length && jobs.length + files.length > 5 ? action("翻訳依頼と使用率を見る", () => {
        const heading = document.getElementById("recent-translations")
        heading.focus({ preventScroll: true })
        heading.scrollIntoView({ block: "start" })
      }, false, true) : null,
      takeout
        ? action(paused ? "履歴の字幕取得を再開" : "履歴の字幕取得を一時停止", async () => {
            await api("/api/settings", { takeout: paused ? "on" : "off" })
            await open()
          })
        : null,
    ),
    jobList(jobs.filter((job) => !finished(job))),
    driveProgress(files),
    jobList(jobs.filter(finished)),
    jobs.length || files.length ? "" : el("p", {},
      "動いている作業はありません。「視聴履歴」で「保存・管理」から「字幕付きの動画を作る」を選ぶと、進み具合がここに出ます。"),
    recent.length ? recentUsage(recent) : "",
  )
  if (pending || files.some((f) => f.enabled && !f.uploaded && !f.error) || jobs.some((job) => ["waiting", "running", "cancelling", "saving"].includes(job.state))) {
    const timer = setInterval(() => {
      if (location.hash === "#exports" && !document.querySelector(".modal, .jobs :focus, .jobs button:hover, .drive :focus, .drive a:hover")) open()
    }, 1500)
    page.signal.addEventListener("abort", () => clearInterval(timer), { once: true })
  }
}

// ---- settings -----------------------------------------------------------------------------------

const LANGUAGES = {
  ja: "日本語",
  en: "英語",
  ko: "韓国語",
  "zh-Hans": "中国語 (簡体)",
  "zh-Hant": "中国語 (繁体)",
  es: "スペイン語",
  fr: "フランス語",
  de: "ドイツ語",
  it: "イタリア語",
  pt: "ポルトガル語",
  ru: "ロシア語",
  id: "インドネシア語",
  th: "タイ語",
  vi: "ベトナム語",
  ar: "アラビア語",
  hi: "ヒンディー語",
}

export function languageName(code) {
  if (code === "zh") return "中国語"
  if (code === "und") return "言語不明"
  return LANGUAGES[code] ?? new Intl.DisplayNames("ja", { type: "language" }).of(code)
}

async function showSettings() {
  if (["#settings/plan", "#settings/usage"].includes(location.hash)) {
    const usage = planUsage(providers)
    main.replaceChildren(usage.section)
    window.scrollTo(0, 0)
    return usage.load()
  }
  const [{ settings, default_folder: fallback, drive_folder: remote, speech_api, speech_hour_usd }, { git, hermes, models, local_installed: installed }] = await Promise.all([
    api("/api/ping"), api("/api/connections"),
  ])
  const field = (name, label, control, note) => {
    control.id = `set-${name}`
    control.name = name
    return el(
      "div.field",
      {},
      el("label", { htmlFor: control.id }, label),
      el("div", {}, control, note ? el("p.note", {}, note) : null),
    )
  }
  const pick = (name, label, options, note, selected = settings[name]) =>
    field(
      name,
      label,
      el(
        "select.form-select",
        {},
        ...Object.entries(options).map(([value, text]) =>
          el("option", { value, selected: value === String(selected) }, text),
        ),
      ),
      note,
    )
  const number = (name, label, max, note) =>
    field(name, label, el("input.form-control", { type: "number", min: 1, max, value: settings[name] }), note)
  const group = (title, ...fields) => el("fieldset", {}, el("legend", {}, title), ...fields)
  const text = (name, label, placeholder, note) =>
    field(name, label, el("input.form-control", { value: settings[name], maxLength: 400, placeholder }), note)
  const flag = (name, label, note, on = settings[name] === "on") => {
    const id = `set-${name}`
    return el(
      "div.form-check",
      {},
      el("input.form-check-input", { type: "checkbox", id, name, checked: on }),
      el("label.form-check-label", { htmlFor: id }, label, note ? el("span.note", {}, note) : null),
    )
  }
  const usage = planUsage(providers, settings.ai, syncTranslator)
  const supportsLocal = ({ native, learning }) => [native, learning].sort().join(",") === "en,ja"
  const draft = { ...settings }
  const local = el("div.bar", {})
  const downloaded = () => local.replaceChildren(el("span.note", {}, "英日モデルをダウンロード済み"))
  if (installed) downloaded()
  else local.append(action("英日モデルをダウンロード（約125 MB）", async (button) => {
    const label = button.textContent
    button.textContent = "ダウンロード中…"
    try {
      await api("/api/models/local", {})
      downloaded()
      describeTranslator()
    } finally {
      button.textContent = label
    }
  }))
  const translation = group("翻訳")
  const methods = { off: "訳さない", local: "端末内翻訳", ...providers, auto: "自動切り替え" }
  const testResult = (last) => el("div.stack.tight", {},
    el("strong", {}, methods[last.provider], " で翻訳できました　", day(last.at)),
    el("p", {}, last.sample, el("br"), last.translation),
    el("p.note", {}, "この設定を適用済みです。"))
  // A second settings tab may have applied a different translator. Keep this
  // tab's untested choices, but compare them with the newly saved settings.
  function syncTranslator(current) {
    if (translation.disabled) return
    const changed = Object.keys(current).filter((key) => settings[key] !== current[key])
    if (!changed.length) return
    for (const key of changed) {
      if (draft[key] === settings[key]) draft[key] = current[key]
      settings[key] = current[key]
      if (key === "native" || key === "learning") form.elements.namedItem(key).value = current[key]
    }
    if (draft.ai === "local" && !supportsLocal(settings)) draft.ai = "off"
    describeTranslator()
  }

  let request = 0
  function describeTranslator() {
    const version = ++request
    const { ai } = draft
    const available = supportsLocal(settings)
    const options = { ...methods }
    if (!available) delete options.local
    const note = {
      off: available
        ? "英語から日本語なら「端末内翻訳」を選ぶと、このPCだけで試せます。保存済みの訳は残ります。"
        : "端末内翻訳は英語から日本語のみです。他の翻訳方法を選ぶと試訳できます。保存済みの訳は残ります。",
      local: "英語の音声・字幕を日本語に訳します。字幕を外部に送りません。",
      auto: "まず Claude Code に送ります。使えない場合や回答を読み取れない場合は Codex に送ります。",
      hermes: "Hermes の接続先によっては従量料金がかかります。",
      codex: "このPCの Codex CLI のログインを使います。アプリへの API キー登録は不要です。",
    }[ai] ?? `このPCの ${providers[ai]} を使います。`
    const method = pick("ai", "翻訳方法", options, note, ai)
    translation.replaceChildren(el("legend", {}, "翻訳"), method)
    if (ai === "off") {
      if (settings.ai === "local" && !available) translation.append(el("p.note", {}, "この言語の組み合わせでは端末内翻訳は使えません。"))
      return
    }
    if (ai === "local") translation.append(local)
    const choices = { ai }
    for (const name of ai === "auto" ? ["claude", "codex"] : ai in models ? [ai] : []) {
      const prefix = ai === "auto" ? providers[name] + " の" : ""
      const model = name + "_model"
      const effort = name + "_effort"
      const keys = Object.keys(models[name])
      const labels = (items) => Object.fromEntries(items.map((id) => [id, id || "既定の設定"]))
      if (keys.length > 1 || keys[0]) translation.append(pick(model, prefix + "モデル", labels(keys), "", draft[model]))
      const efforts = models[name][draft[model]]
      if (!efforts.includes(draft[effort])) draft[effort] = efforts[0]
      if (efforts.length > 1) translation.append(pick(effort, prefix + "推論の強さ", labels(efforts), "", draft[effort]))
      choices[model] = draft[model]
      choices[effort] = draft[effort]
    }
    let changed = Object.keys(choices).some((name) => choices[name] !== settings[name])
    const subject = ["claude", "codex", "auto"].includes(ai) ? "ログイン状態" : "インストール状況"
    const state = el("div.stack.tight", { role: "status" }, subject + "を確認中…")
    method.after(state, usage.limitsFor(ai))
    const result = el("div", { role: "status" })
    const dirty = el("p", { hidden: !changed }, "未適用　現在の設定は「" + methods[settings.ai] + "」です。")
    const reset = action("元に戻す", () => {
      Object.assign(draft, settings)
      describeTranslator()
    })
    reset.hidden = !changed
    const test = action(changed ? "翻訳を試して適用" : "翻訳を試す", async () => {
      translation.disabled = true
      retry.disabled = true
      result.replaceChildren("見本の字幕を翻訳しています…")
      try {
        const done = await api("/api/translation/test", choices)
        for (const key of Object.keys(choices)) settings[key] = done.settings[key]
        usage.select(settings.ai)
        Object.assign(draft, settings)
        state.querySelector(`[data-paused="${done.last.provider}"]`)?.remove()
        result.replaceChildren(testResult(done.last))
        changed = false
        dirty.hidden = reset.hidden = true
        test.textContent = "もう一度試す"
        test.className = "btn btn-outline-secondary"
      } catch (error) {
        result.replaceChildren(el("p.failed", {}, "前回の翻訳テスト失敗　", ytllErrorText(error), " 設定は変更していません。"))
      } finally {
        retry.disabled = false
        translation.disabled = false
      }
    }, true)
    test.disabled = true
    const inspect = async () => {
      test.disabled = true
      const failed = result.querySelector(".failed")
      if (!failed) result.replaceChildren()
      state.textContent = subject + "を確認中…"
      const { state: checks, last, paused = [], issues = {} } = await api("/api/translation/status", choices)
      if (version !== request || translation.disabled) return
      const labels = { signed_in: "このPCでログイン済み", missing: "未インストール", login: "ログインが必要", installed: "インストール済み", unknown: "ログイン状態を確認できません" }
      state.replaceChildren(...Object.entries(checks).map(([name, check]) => {
        if (name === "local") {
          if (check === "installed") downloaded()
          return document.createTextNode(check === "installed" ? "" : "モデルが必要です。")
        }
        for (const control of translation.querySelectorAll("[name^='" + name + "_']")) {
          control.closest(".field").hidden = ["missing", "login"].includes(check)
        }
        const item = el("p", {}, methods[name] + "　" + labels[check])
        if (paused.includes(name)) item.append(el("span.failed", { "data-paused": name },
          changed ? "　この接続先で前回の翻訳に失敗しました。" : "　翻訳を休止中です。",
          issues[name], changed ? "" : "試訳が成功すると再開します。"))
        if (check === "login") item.append("　端末で ", el("code", {}, name === "codex" ? "codex login" : "claude auth login"), " を実行してください。")
        if (check === "missing" && name === "muse") item.append("　端末で muse を使えるようにしてください。")
        if (check === "missing" && name !== "muse") item.append("　", link({
          codex: "https://developers.openai.com/codex/cli/",
          claude: "https://code.claude.com/docs/ja/quickstart",
          hermes: "https://hermes-agent.nousresearch.com/docs/getting-started/installation/",
        }[name], "導入方法"))
        return item
      }))
      test.disabled = Object.values(checks).every((check) => ["missing", "login"].includes(check))
      test.className = "btn " + (last && !changed ? "btn-outline-secondary" : "btn-primary")
      if (failed) return // A login check cannot clear a failed translation test.
      if (last && !changed) result.append(testResult(last))
      else if (!test.disabled && !paused.length) result.append(el("p.note", {}, "この設定での翻訳は未確認です。"))
    }
    const checkStatus = () => inspect().catch(() => {
      if (version === request) state.textContent = subject + "を確認できません。もう一度お試しください。"
    })
    const retry = action(subject + "を更新", checkStatus, false, true)
    translation.append(dirty, result)
    if (ai !== "local") translation.append(
      el("p.note", {}, "テストでは見本の1文を送信し、サービスの利用枠を使います。適用後は再生中の字幕を送信します。"))
    translation.append(el("div.bar", {}, test, retry, reset))
    if (ai !== "local") translation.append(
      number("ai_ahead_min", "何分先まで訳すか", 60, "再生が進むと訳す範囲も先に進みます。変更はすぐに保存します。"))
    checkStatus()
  }
  if (draft.ai === "local" && !supportsLocal(settings)) {
    draft.ai = "off"
  }
  describeTranslator()
  const skipped = settings.history_skip.split(",").filter((code) => code !== "*")
  const keeps = (code) => {
    const rules = settings.history_skip.split(",")
    return rules.includes("*") === rules.includes(code)
  }
  const languages = [
    ...new Set([...Object.keys(LANGUAGES).map((code) => code.split("-")[0]), ...skipped]),
  ].filter((code) => code && code !== "und")
  const history = el(
    "div.languages",
    {},
    ...languages.map((code) => {
      const box = flag(`history-${code}`, languageName(code), "", keeps(code))
      box.firstChild.dataset.language = code
      return box
    }),
  )
  const boxes = [...history.querySelectorAll("input")]
  const historyNote = el("p.note")
  const count = el("span.note", { role: "status" })
  const historyControls = el("div.bar", {},
    ...[true, false].map((checked) => el("button.btn.btn-sm.btn-outline-secondary", {
      type: "button", onclick: () => {
        for (const box of boxes) box.checked = checked
        saveHistory(true)
      },
    }, checked ? "すべて選択" : "すべて解除")),
    count,
  )
  function countSelected() {
    const selected = boxes.filter((box) => box.checked).length
    count.classList.remove("failed")
    count.textContent = `${selected} / ${boxes.length} 選択中`
    historyNote.textContent = (selected ? "選んだ言語の動画を今後の視聴履歴に残します。" : "今後はどの言語の動画も履歴に残しません。")
      + "字幕は引き続き表示され、過去の履歴は残ります。"
  }
  countSelected()
  async function saveHistory(bulk = false) {
    const off = boxes.filter((box) => !box.checked).map((box) => box.dataset.language)
    const only = off.length === boxes.length || (!bulk && settings.history_skip.startsWith("*"))
    const codes = only ? ["*", ...boxes.filter((box) => box.checked).map((box) => box.dataset.language)] : off
    if (!only && !bulk && settings.history_skip.split(",").includes("und")) codes.push("und")
    const controls = [...historyControls.querySelectorAll("button"), ...boxes]
    for (const control of controls) control.disabled = true
    countSelected()
    try {
      settings.history_skip = (await api("/api/settings", { history_skip: codes.join(",") })).history_skip
      count.textContent += "　保存済み"
    } catch (error) {
      for (const box of boxes) box.checked = keeps(box.dataset.language)
      countSelected()
      count.classList.add("failed")
      count.textContent += "　保存できませんでした。" + ytllErrorText(error)
    } finally {
      for (const control of controls) control.disabled = false
    }
  }
  const provider = pick("capture_provider", "タブ音声の認識先",
    { local: "このPC（無料）", openai: "OpenAI API" },
    speech_api
      ? `次回の取り込みからの初期値です。開始前に変更できます。OpenAI は従量課金で音声1時間あたり約${speech_hour_usd}米ドルです。「OpenAI に送信して開始」を押したときだけ音声を送ります。`
      : "このPCで認識します。OpenAI API は従量課金です。キー登録後も「OpenAI に送信して開始」を押したときだけ音声を送ります。")
  provider.querySelector('[value="openai"]').disabled = !speech_api
  if (!settings.capture_provider) {
    provider.querySelector("select").disabled = true
    provider.querySelector(".note").textContent = "認識先を保存するにはサーバーを更新してください。"
  }
  const audio = group("音声認識", provider,
    pick("asr_model", "このPCでの精度と速さ", {
      auto: "自動",
      small: "Whisper small（精度優先）",
      base: "Whisper base（速さ優先）",
      tiny: "Whisper tiny（最軽量）",
    }, el("span", {id: "asr-model-note"})),
    pick(
      "asr",
      "字幕のない録画の自動認識",
      { ahead: "オン", off: "オフ" },
      "オンにすると Whisper で全編の字幕を作り、処理後に音声を削除します。",
    ),
    number("asr_ahead_min", "優先して認識する範囲（分）", 60, "1〜60分。再生位置と一緒に範囲も先へ進みます。その後、残りを処理します。"),
    speechUsage(onPage().signal))
  audio.id = "audio-settings"
  const saving = storage(settings, git, flag)
  const destinations = saveLocations(settings, fallback, remote)
  const form = el(
    "form.settings",
    {},
    group(
      "学習",
      pick("native", "自分の言語", LANGUAGES, "翻訳を使うとき、外国語の字幕をこの言語に訳します。"),
      pick("learning", "学ぶ言語", LANGUAGES, "自分の言語の字幕を訳すときの訳先です。"),
      field(
        "level",
        "学ぶ言語のレベル",
        el("input.form-control", { value: settings.level, maxLength: 40 }),
        "フレーズを選ぶ目安です。例: 中級、TOEIC 700、B1",
      ),
      number("daily", "1日の聞き取り問題数", 10, "1〜10問。"),
    ),
    translation,
    usage.section,
    audio,
    group(
      "話者",
      flag(
        "speakers",
        "声で話者を聞き分ける",
        "字幕に話者の名前と色を付けます。音声を一時的に取得し、このPCで判定します。初回に約32 MBのモデルを取得します。",
      ),
    ),
    group(
      "表示",
      pick("theme", "テーマ", { auto: "システム設定", light: "ライト", dark: "ダーク" }),
    ),
    group(
      "視聴履歴に残す動画の言語",
      historyNote,
      historyControls,
      history,
    ),
    destinations,
    saving,
    group(
      "Hermes でフレーズを送る",
      hermes ? null : el("p.note", {}, "このPCに Hermes Agent が見つかりません。"),
      el("p", {}, "保存したフレーズと訳、メモ、動画リンクを Telegram などに送れます。送信に AI は使いません。"),
      text("hermes_to", "フレーズの送り先", "telegram", "例　telegram、discord:チャンネルID"),
      text("hermes_host", "送信に使う PC", "このPC", "このPCなら空欄。別のPCならパスワードなしで接続できる SSH の接続先を入力します。"),
      !hermes ? null : el("p", {}, el("a", { href: "#phrases" }, "フレーズを開く"), " → 「チャットに送る」で件数と宛先を確認します。"),
      el("details", {}, el("summary", {}, "初めてチャットに接続する"),
        el("ol.steps", {},
          el("li", {}, "送信に使う PC の端末で ", el("code", {}, "hermes gateway setup"), " を実行し、チャットを接続します。"),
          el("li", {}, el("code", {}, "hermes send --list"), " で送り先を確認し、上の欄に入力します。"))),
      el("details", {}, el("summary", {}, "Hermes との会話で復習するには"),
        el("p", {}, "このPCの端末で一度 ", el("code", {}, "ytll hermes"), " を実行します。Hermes に「保存したフレーズから聞き取り問題を出して」と頼めます。")),
      el("p.note", {}, "字幕を翻訳する場合は「翻訳方法」で Hermes Agent を選びます。チャットへの接続は不要です。"),
    ),
  )
  let lastAudioField
  const ahead = form.elements.namedItem("asr_ahead_min")
  ahead.addEventListener("input", () => audio.querySelector(".saved-field")?.remove())
  ahead.addEventListener("blur", () => {
    if (!ahead.value) ahead.value = settings.asr_ahead_min
  })
  form.addEventListener("change", async (event) => {
    const field = event.target
    if (field.name === "asr_ahead_min" && !field.value) {
      field.value = settings.asr_ahead_min
      return
    }
    if (saving.contains(field) || destinations.contains(field) || !field.reportValidity()) return
    if (field.dataset.language) return saveHistory()
    const { name } = field
    const value = field.type === "checkbox" ? (field.checked ? "on" : "off") : field.value
    const values = { [name]: value }
    const language = name === "native" || name === "learning"
    if (translation.contains(field) && name !== "ai_ahead_min" && value !== "off") {
      draft[name] = value
      describeTranslator()
      form.elements.namedItem(name)?.focus({ preventScroll: true })
      return
    }
    const translator = language || name === "ai"
    if (language && settings.ai === "local" && !supportsLocal({ ...settings, ...values })) values.ai = "off"
    if (translator) translation.disabled = true
    const audioField = audio.contains(field)
    const hadFocus = document.activeElement === field
    const feedback = audioField && el("p.note", { role: "status" }, "保存中…")
    if (audioField) {
      lastAudioField = field
      field.disabled = true
      if (name === "asr_model") adjustAsr()
      audio.querySelector(".saved-field")?.remove()
      field.parentElement.querySelector(".failed")?.remove()
      field.parentElement.append(feedback)
    }
    try {
      const saved = await api("/api/settings", values)
      if (name === "capture_provider" && saved[name] !== value) throw new Error("認識先を保存できませんでした。サーバーの版を確認してください。")
      // Other fields can finish saving in the opposite order. Their snapshots may be stale.
      for (const key of Object.keys(values)) settings[key] = saved[key]
      if (field.type !== "checkbox") field.value = saved[name]
      if (name === "theme") YtllTheme.set(saved.theme)
      if (name === "asr" || name === "asr_model") adjustAsr()
      if (translator) {
        if (language) Object.assign(draft, { native: saved.native, learning: saved.learning })
        else Object.assign(draft, saved)
        usage.select(settings.ai)
        if (draft.ai === "local" && !supportsLocal(settings)) draft.ai = "off"
        const focused = field === document.activeElement
        describeTranslator()
        translation.disabled = false
        if (focused) form.elements.namedItem(name)?.focus()
      }
      const label = form.querySelector('label[for="' + field.id + '"]')?.firstChild?.textContent
      const container = field.closest("fieldset")
      if (audioField) feedback.remove()
      if (container && (!audioField || field === lastAudioField)) {
        const saved = container.querySelector(".saved-field") || el("p.note.saved-field", { role: "status" })
        const target = audioField ? field.parentElement : container
        target.append(saved)
        saved.textContent = language && values.ai === "off"
          ? "この言語では端末内翻訳が使えないため、翻訳をオフにしました。"
          : name === "asr" ? (settings.asr === "off" ? "録画の字幕作成をオフにしました。" : "録画の字幕作成をオンにしました。")
          : (label || "変更した項目") + "を保存しました。"
      }
    } catch (error) {
      if (field.type === "checkbox") field.checked = settings[name] === "on"
      else field.value = settings[name]
      if (audioField) {
        feedback.classList.add("failed")
        feedback.textContent = "保存を確認できませんでした。" +
          (error.message === disconnected ? "接続が戻ったらもう一度設定してください。" : ytllErrorText(error))
        if (name === "asr_model") adjustAsr()
      } else say(ytllErrorText(error), true)
    } finally {
      if (translator) translation.disabled = false
      if (audioField) {
        field.disabled = false
        if (hadFocus && lastAudioField === field && document.activeElement === document.body) {
          field.focus({ preventScroll: true })
        }
      }
    }
  })
  form.addEventListener("submit", (event) => event.preventDefault())
  const adjustAsr = () => {
    form.querySelector("#asr-model-note").textContent = "「このPC」で次に認識する音声から適用します。" + {
      auto: "英語・日本語のタブ音声は SenseVoice を使います。言語判定中や初回のダウンロード中（約240 MB）、その他の言語は Whisper base を使います。" +
        (settings.asr === "off" ? "" : "録画は先読みに余裕があれば Whisper small に切り替えます。"),
      small: "Whisper small を使います。処理に時間がかかることがあります。",
      base: "Whisper base を使います。small よりも速く字幕を作ります。",
      tiny: "Whisper tiny でPCの負荷を抑えます。聞き間違いが増えることがあります。",
    }[form.elements.namedItem("asr_model").value]
    ahead.closest(".field").hidden = settings.asr === "off"
  }
  adjustAsr()
  main.replaceChildren(el("h1", {}, "設定"), form)
  const target = {
    "#settings/translation": translation,
    "#settings/storage": destinations,
    "#settings/history": historyControls.closest("fieldset"),
    "#settings/audio": audio,
  }[location.hash]
  if (target) {
    target.tabIndex = -1
    target.focus({ preventScroll: true })
    target.scrollIntoView({ block: "start", behavior: "instant" })
  }
}

// ---- pages --------------------------------------------------------------------------------------

const PAGES = {
  history: showHistory,
  review: showReview,
  phrases: showPhrases,
  exports: showExports,
  settings: showSettings,
}

export async function open() {
  clearClips()
  page.abort()
  page = new AbortController()
  const active = page
  stopSound()
  const route = location.hash.split("?")[0].match(/^#(practice|read|visits)\/([\w-]{11})(?:\/(\d{1,12}))?$/)
  const video = route?.[2]
  main.querySelectorAll(".transport").forEach((node) => node.controller.dispose())
  const name = ["#settings/translation", "#settings/plan", "#settings/usage", "#settings/storage", "#settings/history", "#settings/audio"].includes(location.hash) ? "settings" : video
    ? "history"
    : Object.hasOwn(PAGES, location.hash.slice(1))
      ? location.hash.slice(1)
      : "review"
  for (const a of document.querySelectorAll(".top nav a")) {
    if (a.hash === `#${name}`) a.setAttribute("aria-current", "page")
    else a.removeAttribute("aria-current")
  }
  main.setAttribute("aria-busy", "true")
  try {
    if (video) await practice(video, route[1], route[3] == null ? null : Number(route[3]))
    else await PAGES[name]()
  } catch (error) {
    if (active.signal.aborted) return
    main.replaceChildren(el("div.stack", {},
      name === "exports" ? el("h1", {}, "作成状況を読み込めませんでした") : null,
      error.message === disconnected
        ? el("p", { role: "alert", "data-connection-failure": "" }, error.message)
        : el("p.failed", {role:"alert"}, ytllErrorText(error)),
      el("div.bar", {}, action("もう一度読み込む", open))))
  } finally {
    if (!active.signal.aborted) main.removeAttribute("aria-busy")
  }
}

const serverHelp = document.querySelector("#server-help details")
serverHelp.addEventListener("toggle", () => {
  const header = serverHelp.closest("header")
  if (serverHelp.open && header.scrollHeight > header.clientHeight)
    header.scrollTop = serverHelp.offsetTop
})
const menu = document.querySelector(".menu-toggle")
const nav = document.getElementById("site-links")
function toggleMenu(open) {
  menu.setAttribute("aria-expanded", String(open))
  nav.classList.toggle("shown", open)
}
menu.onclick = () => toggleMenu(menu.getAttribute("aria-expanded") !== "true")
nav.addEventListener("click", () => toggleMenu(false))

const help = document.querySelector(".key-help")
help.onclick = () => {
  const keys = [
    ["Space / K", "再生・一時停止"],
    ["R", "区間の最初から再生"],
    ["L", "リピートの切り替え（端末の音声）"],
    ["S", "0.8× と 1× を切り替え（端末の音声）"],
    ["←  →", "前後の区間を再生"],
    ["↑  ↓", "前後の単語から再生"],
    ["/", "動画・字幕を検索"],
    ["?", "キーボード操作"],
  ]
  modal("キーボード操作", [
    el("dl.shortcut-list", {}, ...keys.flatMap(([key, value]) => [el("dt", {}, key), el("dd", {}, value)])),
    el("p.note", {}, "単語をクリックすると、その少し手前から再生します。"),
  ])
}

window.addEventListener("keydown", (event) => {
  if (
    event.defaultPrevented ||
    event.isComposing ||
    event.metaKey ||
    event.altKey ||
    event.ctrlKey ||
    document.querySelector(".dropdown-menu.show") ||
    event.target.isContentEditable ||
    event.target.closest("input,textarea,select,iframe,[role=textbox]")
  )
    return
  const dialog = document.querySelector(".modal.show")
  const comparison = (dialog ?? main).querySelector(".comparison:not([hidden])")
  // Disabling a navigation button can briefly move focus to the body.
  // Bootstrap only hears Escape if the event bubbles through the dialog.
  if (dialog && event.key === "Escape" && !dialog.contains(event.target))
    window.bootstrap.Modal.getInstance(dialog)?.hide()
  if (dialog && (!comparison || event.key === "Escape" || event.key === "?")) return
  if (event.key === "Escape") return toggleMenu(false)
  if (event.key === "?" && !event.repeat) {
    event.preventDefault()
    help.click()
    return
  }
  if (event.shiftKey) return
  const region = comparison ?? main
  const player =
    comparison?.querySelector(".transport") ??
    (!dialog && main.querySelector(".lesson .transport,.reader-player .transport,.phrase-preview .transport"))
  const key = event.key.toLowerCase()
  let target
  if (key === "/") {
    target = (dialog ?? main).querySelector("input[type=search]")
    if (target) {
      event.preventDefault()
      target.focus()
    }
    return
  }
  if (!player) return
  if (key === " " && event.target.closest("button,a,summary")) return
  if (key === " " || key === "k") target = player.querySelector(".play")
  if (key === "r") target = player.querySelector(".tool")
  if (key === "l") target = player.querySelector(".loop")
  if (key === "s") {
    const speed = player.querySelector(".speed")
    if (!speed || event.repeat) return
    event.preventDefault()
    speed.value = speed.value === "0.8" ? "1" : "0.8"
    speed.dispatchEvent(new Event("change"))
    return
  }
  if (key === "arrowleft" || key === "arrowright") {
    const back = key === "arrowleft"
    target =
      region.querySelector(back ? ".prev-line" : ".next-line") ??
      region.querySelector(back ? ".scene-nav button:first-child" : ".scene-nav button:last-child")
  }
  if (key === "arrowup" || key === "arrowdown") {
    if (player.controller.word(key === "arrowup" ? -1 : 1)) event.preventDefault()
    return
  }
  if (target) {
    event.preventDefault()
    if (!event.repeat && !target.disabled) target.click()
  }
})

window.addEventListener("hashchange", () => {
  say("")
  for (const box of document.querySelectorAll(".modal")) window.bootstrap.Modal.getInstance(box)?.hide()
  scrollTo(0, 0)
  open()
})
open()
