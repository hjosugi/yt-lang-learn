import { action, api, day, el, link, modal, onPage, say } from "./app.js"
import { icon } from "./player.js"

export function folderButton(label, choose) {
  const button = action(icon("folder"), choose)
  button.title = label
  button.setAttribute("aria-label", label)
  button.classList.add("choose-folder")
  return button
}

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
  row("前回の書き出し", saved.through ? day(saved.through) + " まで保存済み　" + (saved.history ? "視聴履歴あり" : "視聴履歴なし") : "次の保存後に表示")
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
  section.append(el("p.note", {}, "普段の学習記録はこのPCに自動で残ります。ここではフレーズ、復習結果、手直しした訳を別のフォルダーに書き出せます。"))
  const options = el("div.bar", { role: "radiogroup", "aria-label": "保存方法" })
  const folder = el("textarea.form-control", { rows: 1, spellcheck: false,
    id: "set-git_dir", name: "git_dir", value: settings.git_dir, placeholder: "例　~/yt-notes", maxLength: 400,
  })
  const choose = folderButton("学習記録の保存先を選ぶ", async () => {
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
  const history = flag("git_history", "視聴履歴も書き出す", "オフにしても、以前書き出した履歴は残ります。")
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
      result.textContent = ytllErrorText(error)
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
        result.textContent = ytllErrorText(error)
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
    el("div.field", {}, el("label", { htmlFor: folder.id }, "記録先のフォルダー"), el("div.export-folder", {}, folder, choose)),
    remote, previous, el("div.bar", {}, auto, history), el("div.bar", {}, submit, cancel), result,
  )
  refresh()
  return section
}

// Export paths are independent of the directory used for Git and study notes.
function folderInput(key, label, value, fallback) {
  const field = el("textarea.form-control", { rows: 1,
    id: "set-" + key, value, placeholder: fallback, maxLength: 4096, autocomplete: "off",
    spellcheck: false, "aria-label": label,
  })
  const choose = folderButton(label + "を選ぶ", async () => {
    const { folder } = await api("/api/exports/choose", { [key]: field.value.trim() || fallback })
    if (folder) {
      field.value = folder
      field.dispatchEvent(new Event("input", { bubbles: true }))
    }
  })
  const row = el("div.export-folder", {}, field, choose)
  return { field, row }
}

function driveNote(days) {
  return days
    ? "アップロード確認から" + days + "日後にPCの動画を削除します。Driveの動画とPCの字幕ファイルは残ります。"
    : "アップロード後もPCの動画を残します。"
}

// Keep uncommitted destinations across in-app navigation in this tab only.
let pendingLocations = {}
export function saveLocations(settings, fallback, remote) {
  const section = el("fieldset", {}, el("legend", {}, "字幕と動画の保存先"))
  const subtitles = folderInput("subtitle_dir", "字幕の保存先", settings.subtitle_dir, fallback)
  const videos = folderInput("video_dir", "動画の保存先", settings.video_dir, fallback)
  const drive = el("input.form-check-input", { type: "checkbox", checked: settings.video_drive === "on" })
  const days = el("input.form-control", {
    id: "set-video_keep_days", type: "number", min: 0, max: 3650, required: true, value: settings.video_keep_days,
  })
  const remoteNote = el("p.note", {}, remote + "　このPCの rclone を使います。転送結果は「作成状況」で確認できます。")
  const note = el("p.note")
  const retention = el("div.field", {}, el("label", { htmlFor: days.id }, "PCに動画を残す日数"),
    el("div.stack.tight", {}, el("div.bar", {}, days, "日（0で自動削除なし）"), note))
  const refresh = () => {
    remoteNote.hidden = retention.hidden = days.disabled = !drive.checked
    note.textContent = days.validity.valid ? driveNote(days.valueAsNumber) +
      (days.valueAsNumber ? " すでにDriveに保存した動画にも適用します。期限を過ぎた動画は次の確認時にPCから削除します。" : "") : ""
  }
  drive.onchange = days.oninput = refresh
  refresh()
  const result = el("p", { role: "status" })
  // Another tab can change a folder via the export dialog while these settings are open.
  let baseline = { ...settings }
  let version = 0
  function changes() {
    const values = {
      subtitle_dir: subtitles.field.value.trim(), video_dir: videos.field.value.trim(),
      video_drive: drive.checked ? "on" : "off",
    }
    if (drive.checked) values.video_keep_days = days.valueAsNumber
    return Object.fromEntries(Object.entries(values).filter(([key, value]) => value !== baseline[key]))
  }
  function load(saved, draft = {}) {
    baseline = { ...saved }
    if (!("subtitle_dir" in draft)) subtitles.field.value = saved.subtitle_dir
    if (!("video_dir" in draft)) videos.field.value = saved.video_dir
    if (!("video_drive" in draft)) drive.checked = saved.video_drive === "on"
    if (!("video_keep_days" in draft)) days.value = saved.video_keep_days
    refresh()
  }
  const markDraft = () => {
    pendingLocations = changes()
    reset.hidden = !Object.keys(pendingLocations).length
    result.textContent = reset.hidden ? "" : "変更はまだ適用されていません。"
  }
  window.addEventListener("focus", async () => {
    if (section.disabled) return
    const request = ++version
    try {
      const { settings: saved } = await api("/api/ping")
      if (request !== version || !section.isConnected) return
      load(saved, changes())
      markDraft()
    } catch (error) {
      if (section.isConnected) say(ytllErrorText(error), true)
    }
  }, onPage())
  const reset = action("元に戻す", () => {
    load(baseline)
    markDraft()
  })
  const apply = action("保存先を適用", async () => {
    if (drive.checked && !days.reportValidity()) return
    ++version
    section.disabled = true
    try {
      const saved = await api("/api/settings", changes())
      Object.assign(settings, saved)
      load(saved)
      markDraft()
      result.textContent = "保存先を適用しました。"
    } finally {
      section.disabled = false
    }
  }, true)
  if (Object.keys(pendingLocations).length) {
    load({ ...settings, ...pendingLocations })
    baseline = { ...settings }
  }
  markDraft()
  section.oninput = markDraft
  const location = (item, label) => el("div.field", {}, el("label", { htmlFor: item.field.id }, label), item.row)
  section.append(
    location(subtitles, "字幕の保存先"), location(videos, "動画の保存先"),
    el("p.note", {}, "空欄の保存先は " + fallback + " です。すでに保存したファイルは移動しません。"),
    el("label.form-check", {}, drive, "作成した動画をGoogle Driveにも保存する"),
    remoteNote,
    retention, el("div.bar", {}, apply, reset, result),
  )
  return section
}

// Let a viewer change one destination without losing the current video or export options.
export async function destination(kind) {
  const { settings, default_folder: fallback, drive_folder: remote } = await api("/api/ping")
  const movie = kind === "video"
  const key = kind + "_dir"
  const { field, row } = folderInput(key, movie ? "動画の保存先" : "字幕の保存先", settings[key], fallback)
  const node = el("div.stack.tight", {},
    el("label", { htmlFor: field.id }, "PCの保存先"), row,
    el("p.note", {}, "変更した保存先は次回も使います。"))
  if (movie) {
    const summary = el("span")
    const describe = () => {
      summary.textContent = settings.video_drive === "on"
        ? "Google Drive にも保存　" + remote + "　" + driveNote(settings.video_keep_days)
        : "Google Drive への保存はオフです。"
    }
    describe()
    const change = link("#settings/storage", "保存先の設定を別タブで開く ↗")
    const refresh = async () => {
      try {
        const { settings: saved } = await api("/api/ping")
        if (!node.isConnected) return
        if (saved[key] !== settings[key]) {
          field.value = saved[key]
        }
        Object.assign(settings, saved)
        describe()
      } catch (error) {
        if (node.isConnected) say(ytllErrorText(error), true)
      }
    }
    change.onclick = () => {
      window.addEventListener("focus", refresh)
      node.closest(".modal").addEventListener("hidden.bs.modal", () => window.removeEventListener("focus", refresh), { once: true })
    }
    node.append(el("p.note", {}, summary, "　", change))
  }
  return {
    node,
    get drive() { return settings.video_drive },
    get days() { return settings.video_keep_days },
    async apply() {
      const value = field.value.trim()
      if (value === settings[key]) return value || fallback
      const saved = await api("/api/settings", { [key]: value })
      return saved[key] || fallback
    },
  }
}

function driveState(file) {
  if (file.removed) return "Driveに保存済み　PCから削除済み"
  if (!file.enabled) return file.uploaded ? "Driveに保存済み　自動削除を停止中" : "Drive未保存　PCに保持・転送を停止中"
  if (file.error) return file.error + "　PCの動画は削除せず、15分後に再試行します。"
  if (!file.uploaded) return "アップロード待ち・転送中　確認が済むまでPCに残します。"
  return file.expires ? "Driveに保存済み　PCからの削除予定　" + day(file.expires) : "DriveとPCに保存済み"
}

export function driveProgress(files) {
  if (!files.length) return ""
  const display = (file) => {
    const name = (file.uploaded ? file.remote : file.path).split("/").pop()
    return el("li", {}, file.drive_id
      ? link("https://drive.google.com/open?id=" + encodeURIComponent(file.drive_id), name) : name,
      el("p.note", {}, driveState(file)))
  }
  const saved = files.filter((file) => file.uploaded && !file.error)
  const pending = files.filter((file) => !file.uploaded || file.error)
  const shown = [...pending, ...saved.slice(0, 3)]
  const expanded = Boolean(document.querySelector(".drive details[open]"))
  return el("section.stack.drive", {}, el("div.bar", {}, el("h2", {}, "Google Drive の動画"),
    el("a", { href: "#settings/storage" }, "保存先と日数を変更")),
    el("ul.stack", {}, ...shown.map(display)),
    saved.length > 3 ? el("details", { open: expanded },
      el("summary", {}, "ほかの保存済み動画 " + (saved.length - 3) + "本"),
      el("ul.stack", {}, ...saved.slice(3).map(display))) : null)
}
