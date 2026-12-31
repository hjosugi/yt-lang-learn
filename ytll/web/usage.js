import { action, api, day, el, onPage } from "./app.js"

const title = "プランの使用率"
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

export function planUsage(providers, ai, syncTranslator) {
  const { signal } = onPage()
  const direct = location.hash === "#settings/usage"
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
        el("h1", {}, title), el("a", { href: "#settings/translation", onclick: remember }, "翻訳の設定")), controls, results)
    : el("fieldset.usage", {}, el("legend", {}, title), controls, results)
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
    refresh.textContent = times.length ? "使用率を更新" : "もう一度確認"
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
          entry.data = { error: error.message }
        }
        if (!signal.aborted) render()
      }))
      await pending
      if (signal.aborted) return
      expire()
    } catch (error) {
      results.replaceChildren(el("p.failed", {}, error.message))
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
  return el("p.note", {}, "翻訳の前後で比べたアカウント全体の使用率です。同じ時間に他のアプリで使った分も含みます。")
}

function increase(points) {
  if (points === 0) return "表示上の変化なし"
  return (points < 0.1 ? "0.1ポイント未満" : "+" + Number(points.toFixed(1)) + "ポイント")
}

export function usageLines(groups) {
  return el("ul", {}, ...groups.map(({ provider, batches, windows }) => {
    const changes = Object.entries(windows).map(([label, { points, measured }]) =>
      label + " " + increase(points) + (measured < batches ? "（計測できた分のみ）" : ""))
    return el("li", {}, providers[provider] + "　", changes.join("　") || "使用率を比較できませんでした")
  }))
}

export function videoUsage({ total, latest, started }) {
  return el("section.stack.tight", {},
    el("div.bar.apart", {}, el("h2", {}, "この動画の字幕翻訳中の使用率の変化"),
      el("a", { href: "#settings/usage" }, "プランの残りを確認")),
    usageNote(),
    el("strong", {}, "動画の合計"), usageLines(total),
    latest.length ? el("div", {},
      el("strong", {}, "うち直近の全編翻訳"), "　" + day(started) + " 開始", usageLines(latest)) : null)
}

export function recentUsage(rows) {
  return el("section.stack.tight", {},
    el("div.bar.apart", {}, el("h2", {}, "最近の字幕翻訳中の使用率の変化"),
      el("a", { href: "#history" }, "視聴履歴から探す")),
    usageNote(),
    el("ul.usage-history", {}, ...rows.map((row) =>
      el("li", {},
        el("div", {}, el("a", { href: "#visits/" + row.id }, row.title || row.id),
          el("p.note", {}, day(row.updated) + " 更新")),
        el("div", {}, el("strong", {}, "動画の合計"), usageLines(row.total))))))
}
