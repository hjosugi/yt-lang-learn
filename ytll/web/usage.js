import { action, api, day, el, onPage } from "./app.js"

const title = "翻訳プランの使用率"
const maxAge = 5 * 60 * 1000
// Pass a just-checked snapshot to the translation form in the same tab only.
let handoff
const percent = (n) => n > 0 && n < 0.1 ? "0.1%未満"
  : n > 99.9 && n < 100 ? "99.9%超" : Number(n.toFixed(1)) + "%"

function period({ label, used, reset }) {
  if (reset && reset * 1000 <= Date.now()) {
    return el("li.bar", {}, label, el("span.note", {}, "リセット時刻を過ぎました。使用率を更新してください。"))
  }
  const balance = used >= 100 ? "残り0%（上限に到達）" : "残り" + percent(100 - used)
  return el("li.quota-row", {},
    el("span", {}, label),
    el("div.quota-meter", {},
      el("div.bar.apart", {},
        el("span", {}, percent(used) + " 使用"),
        el(used >= 100 ? "strong.failed" : "strong", {}, balance)),
      el("div.track-usage", { "aria-hidden": "true" }, el("div", { style: "width:" + used + "%" }))),
    el("span.note", {}, reset ? day(reset) + " にリセット" : "リセット時刻は未提供"))
}

function chosen(ai) {
  return ai === "auto" ? ["claude", "codex"] : ["off", "local"].includes(ai) ? [] : [ai]
}

function role(ai, provider) {
  if (ai === "auto") return { claude: "自動切り替えで最初に使用", codex: "自動切り替え先" }[provider]
  return ai === provider ? "翻訳に設定中" : ""
}

export function speechUsage(signal, direct = false) {
  const area = el("section.stack.tight.speech-section")
  const duration = (seconds) => {
    if (!seconds) return "0秒"
    if (seconds < 1) return "1秒未満"
    const h = Math.floor(seconds / 3600), m = Math.floor(seconds / 60) % 60
    return (h ? h + "時間" : "") + (m ? m + "分" : "") + Math.floor(seconds % 60) + "秒"
  }
  const cost = (usd) => usd > 0 && usd < 0.0001 ? "0.0001米ドル未満" : Number(usd.toFixed(4)) + "米ドル"
  const body = el("div.stack.tight")
  const status = el("span.note", {role: "status"})
  const refresh = action("使用量を更新", load, false, true)
  area.append(el("div.bar.apart", {}, el(direct ? "h1" : "h2", {}, "音声認識の使用量"), el("div.bar", {}, status, refresh)), body)
  if (direct) area.append(el("a", { href: "#settings/audio" }, "いつも使う認識先を変更"))
  const setup = el("summary", {}, "音声認識用の API キーを登録するには")
  area.append(el("details", {}, setup,
    el("p", {}, "このPCの端末で ", el("code", {}, "ytll openai-key"),
      " を実行するとキーを登録・変更できます。登録記録と使用量の確認には ", el("code", {}, "ytll openai-key --status"),
      " を使います。拡張メニューで「OpenAI に送信して開始」を押したときだけ、タブの音声を送ります。")))
  let loading = false
  async function load() {
    if (loading || signal.aborted) return
    loading = refresh.disabled = true
    status.textContent = "使用量を確認中…"
    try {
      const {today, month, date, model, usd_per_minute, registered} = await api("/api/usage/speech")
      if (signal.aborted) return
      setup.textContent = registered ? "API キーの登録記録あり　確認・変更するには" : "音声認識用の API キーを登録するには"
      const cell = (label, value) => el("td", {}, el("span.note", {}, label), el("span", {}, value))
      const row = (name, show) => el("tr", {}, el("th", {scope:"row"}, name),
        cell("今日", show(today)), cell("今月", show(month)))
      const table = el("table.speech-usage", {"aria-label":"音声認識の使用量"},
        el("thead", {}, el("tr", {}, ...["項目", "今日", "今月（今日を含む）"].map(label => el("th", {scope:"col"}, label)))),
        el("tbody", {},
          row("このPC（無料）", data => duration(data.local_seconds)),
          row("OpenAI API（成功分）", data => duration(data.api_seconds)),
          row("API 推定料金", data => cost(data.usd)),
          row("API 成功", data => data.calls.toLocaleString("ja-JP") + "回"),
          month.failed ? row("API 失敗", data => data.failed.toLocaleString("ja-JP") + "回") : null,
          month.unconfirmed ? row("API 応答待ち・未確認", data => data.unconfirmed.toLocaleString("ja-JP") + "回（" + duration(data.pending_seconds) + "）") : null))
      const stamp = new Date().toLocaleTimeString("ja-JP", {hour:"2-digit",minute:"2-digit",second:"2-digit"})
      body.replaceChildren(table,
        el("p.note", {}, date + " " + stamp + " 時点。認識した音声の長さには再処理とテストを含みます。このPCの欄は SenseVoice と Whisper の合計です。"),
        el("p.note", {}, "OpenAI の料金は " + model + " の成功分を音声1時間あたり " +
          Number((usd_per_minute * 60).toFixed(4)) + "米ドルで概算しています（特典適用前）。",
          month.unconfirmed ? "応答未確認分は課金が不明のため含みません。" : "", " ",
          el("a", {href:"https://platform.openai.com/usage", target:"_blank", rel:"noreferrer"}, "OpenAI の使用量を開く")))
      status.textContent = ""
    } catch {
      if (!signal.aborted) status.textContent = "使用量を取得できません。" + (body.childElementCount ? "前回の値を表示しています。" : "")
    } finally {
      loading = refresh.disabled = false
    }
  }
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load() }, {signal})
  load()
  return area
}

export function planUsage(providers, ai, syncTranslator) {
  const { signal } = onPage()
  const planOnly = location.hash === "#settings/plan"
  const direct = planOnly || location.hash === "#settings/usage"
  const results = el("div.quota-results.stack", { hidden: true })
  const checked = el("span.note", { role: "status" })
  const refresh = action("使用率を確認", () => {
    if (!direct && section.getBoundingClientRect().top > innerHeight / 3)
      section.scrollIntoView({ block: "start" })
    return load()
  })
  const note = el("p.note")
  const controls = el("div.bar.apart", {}, note, el("div.bar", {}, checked, refresh))
  function remember() {
    if (entries.length) handoff = { entries, pending, lastCheck: pending ? Date.now() : lastCheck }
  }
  const section = direct
    ? el("section.usage.stack", {}, el("div.bar.apart", {},
        el(planOnly ? "h1" : "h2", {}, title), el("a", { href: "#settings/translation", onclick: remember }, "翻訳の設定")), controls, results)
    : el("fieldset.usage", {}, el("legend", {}, title), controls, results)
  if (direct && !planOnly) section.prepend(speechUsage(signal, true))
  let entries = []
  let expiry, lastCheck, draft, pending
  const warning = el("p.failed", { role: "status", hidden: true })

  function limitsFor(method) {
    draft = method
    const full = entries.filter(({name}) => chosen(method).includes(name)).flatMap(({ name, data }) =>
      (data?.windows || []).filter((w) => w.used >= 100 && (!w.reset || w.reset * 1000 > Date.now()))
        .map((w) => providers[name] + " の" + w.label + "枠は上限に到達。" +
          (w.reset ? day(w.reset) + " にリセット。" : "")))
    warning.hidden = !full.length
    warning.textContent = full.join("　")
    return warning
  }

  function render() {
    if (draft) limitsFor(draft)
    const mode = { local: "端末内翻訳は利用枠を使いません。", off: "翻訳はオフです。" }[ai] || ""
    note.textContent = mode + "アカウント全体の使用率（他のアプリを含む）"
    if (!entries.length) return
    const first = chosen(ai)
    const rank = ({ name }) => first.includes(name) ? first.indexOf(name) : first.length
    const sorted = [...entries].sort((a, b) => rank(a) - rank(b))
    const failure = sorted[0].data?.error
    if (failure && sorted.every(({ data }) => data?.error === failure)) {
      const names = sorted.map(({ name }) => {
        const selected = role(ai, name)
        return selected ? providers[name] + "（" + selected + "）" : providers[name]
      })
      results.replaceChildren(el("p", {}, names.join("、")), el("p.note", {}, failure))
      return
    }
    results.replaceChildren(...sorted.map(({ name, data }) => {
      const usage = role(ai, name)
      const heading = el("div.bar", {},
        el("h2", {}, providers[name], data?.plan ? " · " + data.plan : ""),
        usage ? el("span.note", {}, usage) : null)
      return el("section.stack.tight", {}, heading, data?.windows
        ? el("ul.stack.tight", {}, ...data.windows.map(period))
        : el("p.note", {}, data?.error || "確認中…"))
    }))
  }

  // A reset invalidates only its own window. Never infer a new balance.
  function expire() {
    clearTimeout(expiry)
    render()
    const now = Date.now()
    const resets = entries.flatMap(({ data }) => (data?.windows || []).map((w) => w.reset * 1000))
    const next = Math.min(...resets.filter((reset) => reset > now))
    if (isFinite(next)) expiry = setTimeout(expire, Math.min(86400000, next - now))
  }

  // A settings change only needs local metadata, not another round of CLI requests.
  const changes = new BroadcastChannel("ytll-translation")
  function apply(translation) {
    ai = translation.ai
    syncTranslator?.(translation)
    render()
  }
  function restore(snapshot) {
    entries = snapshot.entries
    lastCheck = snapshot.lastCheck
    results.hidden = false
    finish()
    expire()
  }
  changes.onmessage = async ({ data }) => {
    if (data.type === "checked") {
      if (!results.hidden && !refresh.disabled && data.lastCheck >= lastCheck) restore(data)
      return
    }
    try {
      const { translation } = await api("/api/usage")
      if (!signal.aborted) apply(translation)
    } catch {
      if (!signal.aborted) checked.textContent = "翻訳の設定を確認できません。"
    }
  }

  function checking() {
    results.hidden = false
    results.setAttribute("aria-busy", "true")
    checked.textContent = ""
    refresh.disabled = true
    refresh.textContent = "確認中…"
  }

  function finish() {
    results.setAttribute("aria-busy", "false")
    const times = entries.map((entry) => entry.data?.checked_at).filter(Boolean)
    checked.textContent = times.length ? day(Math.max(...times)) + " 時点" : ""
    refresh.disabled = false
    refresh.textContent = times.length ? "使用率を更新" : entries.length ? "プランをもう一度確認" : "使用率を確認"
  }

  async function load() {
    if (results.getAttribute("aria-busy") === "true") return
    clearTimeout(expiry)
    checking()
    entries = []
    render()
    results.replaceChildren()
    try {
      const state = await api("/api/usage")
      if (signal.aborted) return
      apply(state.translation)
      entries = state.installed.map((name) => ({ name }))
      for (const name of chosen(ai)) {
        if (!state.installed.includes(name)) entries.push({ name, data: { error: "このPCにインストールされていません。" } })
      }
      render()
      if (!entries.length) {
        results.append(el("p", {}, "使用率を確認できる翻訳サービスがこのPCにありません。"))
        return
      }
      pending = Promise.all(entries.map(async (entry) => {
        if (entry.data) return
        try {
          entry.data = await api("/api/usage", { provider: entry.name })
        } catch (error) {
          entry.data = { error: ytllErrorText(error) }
        }
        if (!signal.aborted) render()
      }))
      await pending
      if (signal.aborted) return
      expire()
    } catch (error) {
      results.replaceChildren(el("p.failed", {}, ytllErrorText(error)))
    } finally {
      pending = null
      lastCheck = Date.now()
      finish()
      if (!signal.aborted && entries.length) changes.postMessage({ type: "checked", entries, lastCheck })
    }
  }

  signal.addEventListener("abort", () => {
    changes.close()
    clearTimeout(expiry)
  }, { once: true })
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || !lastCheck) return
    const rect = section.getBoundingClientRect()
    if (rect.bottom > 0 && rect.top < innerHeight && Date.now() - lastCheck >= maxAge) load()
    else expire()
  }, { signal })
  if (!direct && handoff?.entries.length && Date.now() - handoff.lastCheck < maxAge) {
    const snapshot = handoff
    restore(snapshot)
    // Navigating here does not cancel the individual CLI checks. Keep the
    // known windows visible and finish the rest without repeating them.
    if (snapshot.pending) {
      checking()
      snapshot.pending.then(() => {
        if (signal.aborted) return
        restore(snapshot)
        changes.postMessage({ type: "checked", entries, lastCheck })
      })
    }
  } else render()
  handoff = null

  function select(name) {
    if (signal.aborted) return
    ai = name
    render()
    changes.postMessage({ type: "applied" })
  }
  return { section, load, select, limitsFor }
}

export const providers = { claude: "Claude Code", codex: "Codex", hermes: "Hermes Agent", muse: "Muse Code" }

export function usageNote() {
  return el("p.note", {},
    "翻訳の前後で、アカウント全体の使用率を比較しています。ほかのアプリの利用も含みます。",
    "たとえば10%から14%なら＋4ポイントです。少量の利用では数値が変わらないことがあります。")
}

function increase(points) {
  return points < 0.1 ? "0.1ポイント未満の増加" : "＋" + Number(points.toFixed(1)) + "ポイント"
}

export function usageLines(groups) {
  return el("ul.translation-usage", {}, ...groups.map(({ provider, batches, windows }) => {
    const entries = Object.entries(windows)
    const measured = new Set(entries.map(([, item]) => item.measured))
    const common = measured.size === 1 ? entries[0][1].measured : null
    const head = el("div.bar", {}, el("strong", {}, providers[provider] || provider),
      "翻訳依頼 " + batches + "回",
      common !== null && common < batches ? el("span.note", {}, "うち" + common + "回分を計測") : null)
    if (!entries.length) return el("li", {}, head, el("p.note", {}, "使用率を取得できませんでした"))
    const same = []
    const changed = []
    for (const [label, { points, measured }] of entries) {
      const period = ({ "5時間": "5時間枠", "週間": "週間枠" })[label] || label
      const count = common === null && measured < batches ? "（" + measured + "回分を計測）" : ""
      if (points === 0 && !count) same.push(period)
      else changed.push(el("span", {}, period + " " + (points ? increase(points) : "前後で同じ値") + count))
    }
    if (same.length) changed.push(el("span.note", {}, same.join("・") + "の使用率は翻訳前後で同じ値でした"))
    return el("li", {}, head, el("div.bar", {}, ...changed))
  }))
}

export function videoUsage({ total, latest, started }) {
  return el("section.stack.tight", {},
    el("div.bar.apart", {}, el("h2", {}, "この動画の翻訳依頼とプラン使用率"),
      el("a", { href: "#settings/plan" }, "プラン全体の使用率")),
    usageNote(),
    usageLines(total),
    latest.length ? el("div", {},
      el("strong", {}, "うち直近の全編翻訳"), "　" + day(started) + " 開始", usageLines(latest)) : null)
}

export function recentUsage(rows) {
  return el("section.stack.tight", {},
    el("div.bar.apart", {}, el("h2", { id: "recent-translations", tabIndex: -1 },
      "動画ごとの翻訳依頼と使用率（直近" + rows.length + "本）"),
      el("div.bar", {}, el("a", { href: "#settings/plan" }, "プラン全体の使用率"),
        el("a", { href: "#history" }, "視聴履歴から探す"))),
    usageNote(),
    el("ul.usage-history", {}, ...rows.map((row) =>
      el("li", {},
        el("div", {}, el("a", { href: "#visits/" + row.id }, row.title || row.id),
          el("p.note", {}, day(row.updated) + " 更新")),
        usageLines(row.total)))))
}
