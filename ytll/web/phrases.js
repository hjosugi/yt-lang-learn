import { action, api, readList, clock, day, el, main, modal, onPage, say, switcher } from "./app.js"
import { compareScenes } from "./scenes.js"
import { icon, transport } from "./player.js"

let lastScope = ""
let lastQuery = ""

export async function showPhrases() {
  const { signal } = onPage()
  const search = el("input.form-control", {
    type: "search",
    value: lastQuery,
    maxLength: 160,
    placeholder: "表現・訳・メモ・動画名を検索",
    "aria-label": "フレーズを探す",
  })
  const clear = action(icon("close"), () => {
    search.value = ""
    lastScope = "total"
    search.focus()
    return load()
  }, false, true)
  clear.title = "検索を解除してすべて表示"
  clear.setAttribute("aria-label", clear.title)
  clear.hidden = !lastQuery
  const list = el("div.phrase-book")
  const filters = el("div")
  const status = el("span.note", { role: "status" })
  const previous = action("前のページ", () => load(offset - size), false, true)
  const next = action("次のページ", () => load(offset + size), false, true)
  const pager = el("div.bar.apart.pager", {}, status, el("div.bar", {}, previous, next))
  const study = el("a.btn.btn-primary", { href: "#review" }, "今日の聞き取り")
  const preferences = {}
  let current = null,
    ticket = 0,
    timer,
    offset = 0,
    size = 20
  const deliver = action("チャットに送る", async () => {
    const ids = shown.map((item) => item.id)
    const preview = await api("/api/hermes/preview", { ids })
    if (preview.count !== ids.length) throw new Error("フレーズが変更されました。ページを更新してください。")
    const { hermes_to, hermes_host } = preview
    const close = modal("Hermes で送信", [
      el("p", {}, `${hermes_host || "このPC"} から ${hermes_to} に、表示中の ${ids.length} 件を送ります。`),
      !hermes_to.includes(":") ? el("p.note", {}, "Hermes で設定した既定のチャットに届きます。送り先は端末で hermes send --list を実行して確認できます。") : null,
      el("details", {open:true}, el("summary", {}, "送信内容を確認"), el("p.send-preview", {}, preview.message)),
    ], action(`${ids.length}件を送る`, async () => {
      const { sent } = await api("/api/hermes/send", { ids, ...preview })
      close()
      say(`${hermes_to} に ${sent} 件送りました。`)
    }, true))
  })
  let shown = []
  deliver.hidden = true
  let connections
  main.replaceChildren(
    el("div.bar.apart", {}, el("h1", {}, "フレーズ"), el("div.bar", {}, deliver, study)),
    el("div.bar.phrase-search", {}, search, clear),
    filters,
    list,
    pager,
  )

  function closePlayer() {
    if (!current) return
    current.controls.dispose()
    current.row.classList.remove("listening")
    current.button.setAttribute("aria-expanded", "false")
    current.button.setAttribute("aria-label", (current.button.title = current.name + " を再生"))
    current.button.replaceChildren(icon("play"))
    current.preview.remove()
    current = null
  }

  function rowOf(p, now) {
    const sentence = el("p", { lang: p.lang, dir: "auto" })
    const context = p.context || p.text
    const selected = context !== p.text
    const heading = el("h2", { lang: p.lang, dir: "auto" })
    if (selected) YtllTime.paint(heading, p.text, [], search.value.trim())
    const tick = YtllTime.paint(
      selected ? sentence : heading,
      context,
      p.words,
      selected ? p.text : search.value.trim(),
    )
    const repeat = el(
      "button.phrase-play",
      { type: "button", "aria-label": p.text + " を再生", title: "この場面を再生", "aria-expanded": "false" },
      icon("play"),
    )
    const progress = p.learning ? (p.due_at <= now ? "学習中・復習待ち" : "学習中・次回 " + day(p.due_at)) : "候補"
    const jump = p.video_id
      ? el(
          "a.note",
          { href: "#read/" + p.video_id + "/" + p.start },
          clock(p.start) + "　" + (p.title || "字幕を読む"),
        )
      : null
    const edit = action(
      "訳・メモ",
      () => {
        const tr = el("textarea.form-control", { id: "phrase-meaning", rows: 2, maxLength: 500, value: p.tr })
        const note = el("textarea.form-control", {
          id: "phrase-memo",
          rows: 3,
          maxLength: 500,
          value: p.note,
        })
        const done = modal(
          "訳・メモを編集",
          [
            el(
              "div.stack.tight",
              {},
              el("p", { lang: p.lang, dir: "auto" }, p.text),
              selected ? el("p.note", { lang: p.lang, dir: "auto" }, context) : null,
              el("label", { htmlFor: tr.id }, "意味"),
              tr,
              el("label", { htmlFor: note.id }, "メモ"),
              note,
            ),
          ],
          action(
            "変更を保存",
            () => update({ tr: tr.value, note: note.value }, "訳・メモを保存しました。", done),
            true,
          ),
        )
        tr.focus()
      },
      false,
      true,
    )
    const remove = action(
      "削除",
      () => {
        const done = modal(
          "フレーズを削除",
          [
            el("p", { lang: p.lang, dir: "auto" }, p.text),
            el("p.note", {}, "この表現のメモと復習記録も削除します。"),
          ],
          action("削除する", () => update({ delete: true }, "フレーズを削除しました。", done), true),
        )
      },
      false,
      true,
    )
    async function update(body, message, close) {
      await api("/api/phrases/" + p.id, body)
      close?.()
      if (signal.aborted) return
      await load(offset)
      say(message)
    }
    const toggle = action(
      p.learning ? "候補に戻す" : "学習に追加",
      () => update({ learning: !p.learning }, p.learning ? "候補に戻しました。" : "学習中に追加しました。"),
      !p.learning,
      true,
    )
    const row = el(
      "li",
      {},
      el(
        "div.phrase-front",
        {},
        p.video_id ? repeat : null,
        el(
          "div.stack.tight",
          {},
          heading,
          p.tr ? el("p", {}, p.tr) : null,
          p.note ? el("p.note", {}, p.note) : null,
        ),
      ),
      el(
        "div.stack.tight",
        {},
        selected ? sentence : null,
        jump,
        p.text.length <= 160 ? action("場面を聞き比べる", () => compareScenes(p.text, p), false, true) : null,
      ),
      el("div.stack.tight", {}, el("span.note", {}, progress), el("div.bar", {}, edit, toggle, remove)),
    )
    repeat.onclick = () => {
      if (current?.row === row) return current.controls.toggle()
      closePlayer()
      const controls = transport(p, p.offline, {
        tick, prefs: preferences, inlinePreview: true,
        onPlaying: (playing) => {
          if (current?.row !== row) return
          const verb = playing ? "一時停止" : "再生"
          repeat.setAttribute("aria-label", (repeat.title = p.text + " を" + verb))
          repeat.replaceChildren(icon(playing ? "pause" : "play"))
        },
      })
      const close = el("button.btn-close", {
        type: "button", title: "プレーヤーを閉じる", "aria-label": "プレーヤーを閉じる",
        onclick: () => { closePlayer(); repeat.focus() },
      })
      const preview = el("div.phrase-preview", {}, controls.node, close)
      current = { row, button: repeat, preview, controls, name: p.text }
      repeat.setAttribute("aria-expanded", "true")
      row.classList.add("listening")
      row.querySelector(".phrase-front").after(preview)
      controls.startOver()
    }
    return row
  }

  async function load(start = 0) {
    const viaPager = document.activeElement === previous || document.activeElement === next
    const seq = ++ticket
    clearTimeout(timer)
    if (lastQuery !== search.value.trim()) start = 0
    lastQuery = search.value.trim()
    clear.hidden = !lastQuery
    const params = new URLSearchParams({ view: "page", scope: lastScope, q: lastQuery, offset: start })
    const data = await readList("/api/phrases?" + params, () => load(start))
    if (seq !== ticket || signal.aborted) return
    if (!data) {
      closePlayer()
      shown = []
      filters.replaceChildren()
      deliver.textContent = "チャットに送る"
      deliver.setAttribute("aria-disabled", "true")
      deliver.disabled = pager.hidden = true
      list.replaceChildren(el("p.note", { role: "status" }, "再接続するとフレーズを表示します。"))
      return
    }
    closePlayer()
    const { items, counts, scope, now } = data
    // First load can be a retry after the page was opened without a connection.
    connections ??= api("/api/connections").then(
      ({ hermes }) => (deliver.hidden = !hermes),
      () => { connections = null },
    )
    shown = items
    deliver.textContent = shown.length ? "表示中の" + shown.length + "件をチャットに送る" : "チャットに送る"
    deliver.disabled = !shown.length
    deliver.setAttribute("aria-disabled", String(!shown.length))
    offset = data.offset
    size = data.size
    // The initial choice follows the contents. Explicit filters stay put after editing a row.
    const scopes = [
      ["learning", "学習中"],
      ["due", "うち復習待ち"],
      ["waiting", "候補"],
      ["total", "すべて"],
    ]
    filters.replaceChildren(
      switcher(
        "フレーズの種類",
        scopes.map(([key, title]) => [key, title + " " + counts[key].toLocaleString("ja-JP")]),
        scope,
        (key) => {
          lastScope = key
          return load()
        },
      ),
    )
    const selected = { learning: "学習中", due: "復習待ち", waiting: "候補" }[scope]
    const empty = selected && counts.total
      ? "「" + selected + "」にはありません。「すべて」で" + counts.total.toLocaleString("ja-JP") + "件を表示できます。"
      : lastQuery
        ? "一致するフレーズはありません。"
        : "まだフレーズはありません。"
    list.replaceChildren(
      items.length
        ? el("ul.phrases", {}, ...items.map((p) => rowOf(p, now)))
        : el(
            "div.stack.tight",
            {},
            el("p.note", {}, empty),
            lastQuery ? null : el("a", { href: "#history" }, "視聴履歴から選ぶ"),
          ),
    )
    pager.hidden = counts[scope] <= size
    status.textContent = `${offset + 1}–${offset + items.length} / ${counts[scope].toLocaleString("ja-JP")}`
    for (const [button, disabled] of [
      [previous, offset === 0],
      [next, offset + items.length >= counts[scope]],
    ]) {
      button.disabled = disabled
      button.setAttribute("aria-disabled", String(disabled))
    }
    if (viaPager) filters.scrollIntoView({ block: "nearest" })
  }
  function find() {
    load().catch((e) => {
      if (!signal.aborted) say(ytllErrorText(e), true)
    })
  }
  search.oninput = (e) => {
    ticket++
    clear.hidden = !search.value.trim()
    clearTimeout(timer)
    if (!e.isComposing) timer = setTimeout(find, 200)
  }
  search.onkeydown = (e) => {
    if (e.key === "Enter" && !e.isComposing) find()
  }
  // Pick up bookmarks from the extension without interrupting practice or an edit.
  document.addEventListener("visibilitychange", () => {
    if (document.hidden || current || document.querySelector(".modal.show")) return
    load(offset).catch((error) => {
      if (!signal.aborted) say(ytllErrorText(error), true)
    })
  }, { signal })
  signal.addEventListener(
    "abort",
    () => {
      clearTimeout(timer)
      closePlayer()
    },
    { once: true },
  )
  await load()
}
