import { action, api, day, el, link, modal } from "./app.js"

function status(info) {
  const box = el("div.stack.tight", { role: "status" })
  if (info.error) box.append(el("p.failed", {}, info.error))
  if (!info.ready) {
    if (info.folder) box.append(el("p.note", {}, "保存先を確認してください。"))
    return box
  }
  const facts = el("dl.facts")
  const row = (name, value) => facts.append(el("dt", {}, name), el("dd", {}, value))
  if (info.mode === "git") {
    row("リポジトリ", info.url ? link(info.url, info.url) : info.remote ? "連携済み（Web URL 不明）" : "このPCにのみコミット")
    row("ブランチ", info.branch || "未選択")
  }
  const saved = info.snapshot
  row("保存範囲", saved.through ? day(saved.through) + " まで保存済み　" + (saved.history ? "視聴履歴あり" : "視聴履歴なし") : "次の保存後に表示")
  box.append(facts)
  if (info.recent.length) box.append(el("details", {},
    el("summary", {}, "直近の記録", info.commit ? "　" + info.commit : ""),
    saved.synced ? el("p.note", {}, info.remote ? "最終同期　" : "最終保存　", day(saved.synced)) : null,
    el("ol.steps", {}, ...info.recent.map((entry) =>
      el("li", {}, day(entry.at), "　", entry.commit ? el("code", {}, entry.commit, "　") : null, entry.title))),
  ))
  return box
}

// Draft paths must not become active when focus moves to the folder chooser or the URL field.
export function storage(settings, info, flag) {
  let mode = settings.git_dir ? settings.git_mode : "local"
  const section = el("fieldset.storage", {}, el("legend", {}, "学習記録の保存"))
  const options = el("div.bar", { role: "radiogroup", "aria-label": "保存方法" })
  const folder = el("input.form-control", {
    id: "set-git_dir", name: "git_dir", value: settings.git_dir, placeholder: "例　~/yt-notes", maxLength: 400,
  })
  const choose = action("フォルダーを選ぶ", async () => {
    const selected = await api("/api/git/choose", { git_dir: folder.value })
    if (selected.folder) {
      folder.value = selected.folder
      refresh()
    }
  })
  const address = el("input.form-control", {
    id: "git-url", placeholder: "https://github.com/…/yt-notes.git", maxLength: 500, autocomplete: "off",
  })
  const remote = el("div.field", {},
    el("label", { htmlFor: address.id }, "リポジトリのURL"),
    el("div.stack.tight", {}, address,
      el("p.note", {}, "作成済みのリポジトリの HTTPS または SSH の URL を貼り付けます。"),
      link("https://github.com/new", "GitHub でリポジトリを作成 ↗")),
  )
  const auto = flag("git_auto", "10分ごとに自動保存", null, Boolean(settings.git_dir) && settings.git_auto === "on")
  const history = flag("git_history", "視聴履歴も書き出す")
  auto.addEventListener("change", async () => {
    const box = auto.querySelector("input")
    if (box.checked || !settings.git_dir || settings.git_auto !== "on") return
    section.disabled = true
    try {
      await api("/api/settings", { git_auto: "off" })
      settings.git_auto = "off"
      refresh()
      if (cancel.hidden) result.textContent = "自動保存を停止しました。"
    } catch (error) {
      box.checked = true
      result.textContent = error.message
    } finally {
      section.disabled = false
    }
  })
  const previous = el("div")
  const result = el("div", { role: "status" })
  const values = () => ({
    git_mode: mode,
    git_dir: folder.value.trim(),
    git_auto: auto.querySelector("input").checked ? "on" : "off",
    git_history: history.querySelector("input").checked ? "on" : "off",
    url: remote.hidden ? "" : address.value.trim(),
  })
  async function save(draft) {
    section.disabled = true
    result.textContent = draft.git_mode === "git" ? "同期中…" : "保存中…"
    try {
      const done = await api("/api/git/sync", draft)
      info = done
      const { url, target, ...chosen } = draft
      Object.assign(settings, chosen)
      folder.value = settings.git_dir
      address.value = ""
      refresh()
      result.textContent = done.remote ? "Git に同期しました。" : done.mode === "local" ? "このPCに保存しました。" : "このPCの Git に記録しました。"
    } catch (error) {
      result.textContent = ""
      throw error
    } finally {
      section.disabled = false
    }
  }
  const submit = action("学習記録をこのPCに保存", async () => {
    const draft = values()
    const plan = await api("/api/git/inspect", draft)
    draft.target = plan.target
    if (mode === "local") return save(draft)
    if (!plan.linked && !draft.url) {
      remote.hidden = false
      address.focus()
      throw new Error("送信先のリポジトリの URL を入力してください。")
    }
    const close = modal("Git の同期先を確認", [
      plan.repo ? null : el("p", {}, "このフォルダーに Git リポジトリを作成します。"),
      el("dl.facts", {},
        el("dt", {}, "フォルダー"), el("dd", {}, plan.folder),
        el("dt", {}, "送信先"), el("dd", {}, plan.url || "設定済みのリモート"),
        el("dt", {}, "ブランチ"), el("dd", {}, plan.branch),
        el("dt", {}, "送信内容"), el("dd", {}, "フレーズ、復習結果、修正した訳", draft.git_history === "on" ? "、視聴履歴" : ""),
        el("dt", {}, "自動同期"), el("dd", {}, draft.git_auto === "on" ? "10分ごと" : "オフ")),
      el("p", {}, "ほかのPCでのフレーズの変更や削除も取り込みます。非公開のリポジトリをおすすめします。"),
    ], action(plan.linked ? "同期する" : "連携して同期する", async () => {
      close()
      try {
        await save(draft)
      } catch (error) {
        result.textContent = error.message
      }
    }, true))
  }, true)
  const cancel = action("変更を戻す", () => {
    mode = settings.git_dir ? settings.git_mode : "local"
    for (const option of options.querySelectorAll("input")) option.checked = option.value === mode
    folder.value = settings.git_dir
    address.value = ""
    auto.querySelector("input").checked = Boolean(settings.git_dir) && settings.git_auto === "on"
    history.querySelector("input").checked = settings.git_history === "on"
    refresh()
  })
  let timer
  function refresh() {
    clearTimeout(timer)
    const draft = values()
    const same = draft.git_dir === settings.git_dir && draft.git_mode === settings.git_mode
    const dirty = !same || draft.git_history !== settings.git_history || draft.git_auto !== settings.git_auto
    previous.replaceChildren(same ? status(info) : "")
    cancel.hidden = !settings.git_dir || !dirty
    const active = settings.git_mode === "git" ? "Git 連携" : "このPCのみ"
    const automatic = settings.git_auto === "on" ? "自動保存オン" : "自動保存オフ"
    result.textContent = cancel.hidden ? "" : "未適用　現在は「" + active + "・" + automatic + "」　" + settings.git_dir
    remote.hidden = mode !== "git" || Boolean(same && info.remote)
    auto.querySelector("label").textContent = mode === "git" ? "10分ごとに自動同期" : "10分ごとに自動保存"
    submit.textContent = mode === "local" ? "学習記録をこのPCに保存" : "同期先を確認"
    if (mode !== "git" || !draft.git_dir || same) return
    // An existing clone already has a destination. Do not ask the user to re-enter it.
    timer = setTimeout(async () => {
      try {
        const plan = await api("/api/git/inspect", { ...draft, url: "" })
        if (mode !== "git" || values().git_dir !== draft.git_dir || address.value || section.disabled) return
        if (plan.linked) {
          remote.hidden = true
          previous.replaceChildren(el("p", {}, "連携済み　", plan.url || "設定済みのリモート", "　", plan.branch))
        }
      } catch { /* Validate incomplete paths when the user presses the button. */ }
    }, 250)
  }
  for (const [value, label] of [["local", "このPCのみ"], ["git", "Git 連携"]]) {
    const radio = el("input.form-check-input", { type: "radio", name: "git_mode", value, checked: mode === value })
    radio.onchange = () => {
      mode = value
      if (mode === "git" && settings.git_mode !== mode) auto.querySelector("input").checked = false
      refresh()
    }
    options.append(el("label.form-check", {}, radio, label))
  }
  for (const item of [folder, auto, history]) item.addEventListener("input", refresh)
  section.append(options,
    el("div.field", {}, el("label", { htmlFor: folder.id }, "記録先のフォルダー"), el("div.bar", {}, folder, choose)),
    remote, previous, el("div.bar", {}, auto, history), el("div.bar", {}, submit, cancel), result,
  )
  refresh()
  return section
}
