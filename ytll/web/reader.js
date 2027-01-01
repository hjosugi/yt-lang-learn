import { action, api, clock, el, modal, onPage, say } from "./app.js"
import { compareScenes, phraseButton } from "./scenes.js"
import { icon, passagePlayer, preloadNext, selectedSpan, stopSound } from "./player.js"

// Save a ratio rather than pixels so a narrower window still fits both panes.
function splitReader(body, dock) {
  const key = "ytll-reader-width"
  const divider = el("div.reader-divider", {
    role: "separator", tabIndex: 0, "aria-orientation": "vertical", "aria-label": "字幕と動画の幅",
    "aria-valuemin": "35", "aria-valuemax": "74", "aria-controls": "reader-text",
    title: "ドラッグか左右キーで幅を変更。ダブルクリックで元に戻す",
  })
  body.id = "reader-text"
  const layout = el("div.reader-layout", {}, body, divider, dock)
  let width = 68
  function resize(value, save = false) {
    width = Math.max(35, Math.min(74, Math.round(value)))
    layout.style.setProperty("--text-width", width + "fr")
    layout.style.setProperty("--video-width", (100 - width) + "fr")
    divider.setAttribute("aria-valuenow", width)
    divider.setAttribute("aria-valuetext", "字幕 " + width + "%、動画 " + (100 - width) + "%")
    if (save) {
      try { localStorage.setItem(key, width) } catch { /* private browsing */ }
    }
  }
  try { resize(Number(localStorage.getItem(key)) || width) } catch { resize(width) }
  divider.onpointerdown = (event) => {
    if (event.button !== 0) return
    divider.setPointerCapture(event.pointerId)
    layout.classList.add("resizing")
  }
  divider.onpointermove = (event) => {
    if (!divider.hasPointerCapture(event.pointerId)) return
    const rect = layout.getBoundingClientRect()
    const gap = divider.offsetWidth
    resize(100 * (event.clientX - rect.left - gap / 2) / (rect.width - gap))
  }
  divider.onlostpointercapture = () => {
    layout.classList.remove("resizing")
    resize(width, true)
  }
  divider.ondblclick = () => resize(68, true)
  divider.onkeydown = (event) => {
    const value = { ArrowLeft: width - 2, ArrowRight: width + 2, Home: 35, End: 74, Enter: 68 }[event.key]
    if (value == null) return
    event.preventDefault()
    event.stopPropagation()
    resize(value, true)
  }
  return layout
}

function parseClock(value) {
  const source = value.trim().normalize("NFKC")
  if (!/^(?:\d{1,5}:){0,2}\d{1,5}(?:\.\d{1,3})?$/.test(source)) return null
  const fields = source.split(":").map(Number)
  if (fields.slice(1).some((n) => n >= 60)) return null
  return Math.round(fields.reduce((out, n) => out * 60 + n, 0) * 1000)
}

function dropdown(label, choices) {
  return el(
    "select.form-select",
    { "aria-label": label },
    ...choices.map(([value, text]) => el("option", { value }, text)),
  )
}

// A merged display line may contain several timed cues. Edit the translations
// separately so exports and the extension keep every original boundary.
function editTranslation(scene, target, refresh) {
  stopSound()
  const fields = (scene.parts ?? [scene]).map((part, i) => {
    const input = el("textarea.form-control", {
      id: "translation-" + i,
      lang: target,
      dir: "auto",
      rows: 2,
      maxLength: 1000,
      value: part.tr,
      placeholder: "訳を入力",
    })
    const label = el(
      "label",
      { htmlFor: input.id },
      el("time.note", {}, clock(part.start) + "　"),
      el("span", { lang: scene.lang, dir: "auto" }, part.text),
    )
    const field = el("div.stack.tight", {}, label, input)
    const undo = el("input.form-check-input", { type: "checkbox" })
    if (part.prior !== undefined) {
      const backup = part.prior
      let draft = input.value
      undo.onchange = () => {
        if (undo.checked) draft = input.value
        input.value = undo.checked ? backup : draft
        input.disabled = undo.checked
      }
      field.append(el("label.bar", {}, undo, "元の訳に戻す"))
    }
    return { field, part, input, undo }
  })
  const close = modal(
    "字幕の訳を編集",
    fields.map((f) => f.field),
    action(
      "変更を保存",
      async () => {
        const changes = fields
          .filter((f) => f.undo.checked || f.input.value.trim() !== f.part.tr)
          .map(({ part, input, undo }) => {
            const { start, end, text, tr } = part
            return { start, end, text, tr, value: input.value, restore: undo.checked }
          })
        if (!changes.length) return close()
        await api("/api/videos/" + scene.video_id + "/translation", { target, changes })
        close()
        await refresh()
        say("字幕の訳を更新しました。")
      },
      true,
    ),
  )
  fields[0].input.focus()
}

// Keep transport and selection separate from the page so only a single clip is decoded.
export async function reader(root, video, offline, at) {
  const id = video.id
  function translation(node, item) {
    YtllTime.paint(node, item.tr || "—", [], search.value.trim())
    if (item.draft && item.tr) node.prepend(el("strong", { lang: "ja" }, "仮訳　"))
  }
  const fromHistory = new URLSearchParams(location.hash.split("?")[1]).get("q")?.slice(0, 160)
  const search = el("input.form-control", {
    type: "search",
    value: fromHistory || "",
    maxLength: 160,
    placeholder: "原文・訳を検索",
    "aria-label": "字幕を絞り込む",
  })
  const format = dropdown("表示言語", [
    ["both", "原文と訳"],
    ["original", "原文"],
    ["translated", "訳"],
  ])
  const mode = dropdown("区切り方", [
    ["passages", "会話でまとめる"],
    ["raw", "元の区間ごと"],
  ])
  const position = el("input.form-control", {
    placeholder: "分:秒",
    size: 7,
    maxLength: 14,
    "aria-label": "移動する時刻",
  })
  const list = el("ol.transcript", { "aria-label": "字幕" })
  const status = el("span.note", { role: "status" })
  const player = el("div.reader-player")
  const hand = el("div.selection-tools.bar")
  const heading = el("div.bar.apart")
  const selectedText = el("span.selected-text", { hidden: true })
  const help = el("div.explanation.stack.tight", { hidden: true })
  const busy = el("p.note", { role: "status", hidden: true }, "Muse で確認中…")
  const explain = action(
    "Muse で解説",
    async () => {
      const saved = current
      const item = current.scene
      const phrase = selection || item.text
      const found = item.notes?.find((n) => n.phrase === phrase)
      if (found) return showNote(found)
      const close = modal("Muse で解説", [
        el("p", { dir: "auto" }, phrase),
        el("p.note", {}, "選んだ表現と前後の字幕を Muse Code に送ります。契約の利用枠を使います。"),
      ], action("送信して解説を作る", async () => {
        close()
        if (saved !== current || !root.isConnected) return
        await requestNote(saved, item, phrase)
      }, true))
    },
    false,
    true,
  )
  async function requestNote(saved, item, phrase) {
    busy.hidden = false
    try {
      const note = await api("/api/videos/" + id + "/explain", {
        start: item.start,
        end: item.end,
        phrase,
        context: item.text,
      })
      if (saved !== current || !root.isConnected) return
      const slot = current.item.instances?.[current.item.occurrence] ?? current.item
      slot.notes = item.notes = [...(item.notes || []), note]
      slot.tr = item.tr = note.translation || item.tr
      if (note.translation) slot.draft = item.draft = false
      translation(current.row.querySelector(".translated"), item)
      updateSelection(selection)
    } finally {
      busy.hidden = true
    }
  }
  explain.title = "選んだ表現と前後の字幕を Muse Code に送ります。保存済みの解説は再利用します。"
  let selection = "",
    selecting = false
  const preferences = {}
  const follow = el("input.form-check-input", { type: "checkbox" })
  let generation = 0,
    current = null,
    page = null,
    index = 0,
    timer = null
  const jump = action(
    "移動",
    async () => {
      const ms = position.value.trim() ? parseClock(position.value) : (current?.scene.start ?? null)
      if (ms === null) throw new Error("分:秒 または 時:分:秒 で指定してください。")
      search.value = ""
      searchOrigin = undefined
      const value = position.value.trim().normalize("NFKC")
      await load({ at: ms, precision: value && !value.includes(".") ? "second" : "exact" })
    },
    false,
    true,
  )
  function navigation(play) {
    function move(name, label, delta, disabled) {
      const button = action(icon(name), () => step(delta, true))
      button.classList.add(delta < 0 ? "prev-line" : "next-line")
      button.title = label
      button.setAttribute("aria-label", label)
      button.disabled = disabled
      return button
    }
    const at = page.offset + index
    return el("div.reader-controls", { role: "group", "aria-label": "区間の再生" },
      move("back", "前の区間", -1, at === 0), play, move("forward", "次の区間", 1, at + 1 >= page.count))
  }
  const save = phraseButton(null, true)
  const edit = action(
    "訳を編集",
    () => {
      const { scene } = current
      editTranslation(scene, page.target, async () => {
        if (root.isConnected) await load({ at: scene.start })
      })
    },
    false,
    true,
  )
  const compare = action("場面を聞き比べる", () => compareScenes(selection, current.scene), false, true)
  const before = action(
    "前のページ",
    () => load({ offset: Math.max(0, page.offset - page.size) }),
    false,
    true,
  )
  const after = action("次のページ", () => load({ offset: page.offset + page.rows.length }), false, true)
  const first = action("先頭へ", () => load({ offset: 0 }), false, true)
  const jumpBar = el("div.bar.reader-jump", {}, position, jump)
  const pageControls = el("div.bar", {}, first, before, after)
  const pager = el("div.bar.apart.pager", {}, status, pageControls)
  const strip = el("div.bar.reader-fields", {}, search, format, mode, jumpBar)
  const dock = el("div.reader-dock", {}, player, hand, busy, help)
  const body = el("div.reader-body", {}, list, pager)
  root.replaceChildren(strip, splitReader(body, dock))

  function showNote(note) {
    help.hidden = !note
    if (!note) return
    help.replaceChildren(
      el("h3", { lang: video.lang, dir: "auto" }, note.phrase),
      el("p", {}, note.nuance),
      el("p.note", {}, el("strong", {}, "音のポイント　"), note.listening_hint),
    )
  }
  function updateSelection(text, span) {
    if (span || !text) current?.transport.selection(span)
    selection = text
    selectedText.textContent = selection
    selectedText.hidden = !selection
    compare.hidden = !selection || selection.length > 160
    const scene = current.scene
    save.setPhrase({
      video_id: id, lang: video.lang, start: scene.start, end: scene.end,
      text: selection || scene.text, context: scene.text,
      tr: selection && selection !== scene.text ? "" : scene.tr,
    }, Boolean(selection))
    const notes = current?.scene.notes || []
    const saved = selection ? notes.find((n) => n.phrase === selection) : notes[0]
    showNote(saved)
    explain.hidden = Boolean(saved)
    explain.textContent = selection ? "選択範囲を Muse で解説" : "Muse で解説"
  }
  list.addEventListener("mouseup", () => {
    const selected = getSelection()
    if (!selected?.rangeCount || selected.isCollapsed) return
    const target = selected.anchorNode?.parentElement?.closest(".original")
    if (!target || !target.contains(selected.focusNode)) return
    const i = Array.prototype.indexOf.call(list.children, target.closest("li"))
    if (i < 0) return
    const span = selectedSpan(target, selected)
    if (span) {
      selecting = true
      setTimeout(() => {
        selecting = false
      }, 0)
      select(i)
      if (current?.scene.text.includes(span.text)) updateSelection(span.text, span)
    }
  })

  function preload() {
    if (!current || !follow.checked || !offline || preferences.loop) return
    const parent = current.item
    const next = parent.instances?.[parent.occurrence + 1] ?? page.rows[index + 1]
    if (next) preloadNext(id, next)
  }
  follow.onchange = () => {
    if (follow.checked && preferences.loop) player.querySelector(".loop")?.click()
    preload()
  }
  player.addEventListener("click", (event) => {
    if (event.target.closest(".loop") && preferences.loop) follow.checked = false
  })

  function scrollToScene(row) {
    if (getComputedStyle(dock).gridRowStart !== "auto" && dock.getBoundingClientRect().bottom > innerHeight) {
      row.scrollIntoView({ block: "start" })
    } else row.scrollIntoView({ block: "nearest" })
  }

  function select(i, play = false, n = null, seek = null) {
    if (!root.isConnected || !page?.rows[i] || !location.hash.startsWith("#read/" + id)) return
    const parent = page.rows[i]
    if (n !== null) parent.occurrence = n
    const item = parent.instances?.[parent.occurrence] ?? parent
    const scene = { ...item, video_id: id, lang: video.lang }
    if (current?.scene.start === scene.start && current.item === parent) {
      if (play) {
        updateSelection("")
        if (seek !== null) current.transport.fromWord(seek)
        else current.transport.toggle()
      }
      return
    }
    current?.transport.dispose()
    if (current) current.row.removeAttribute("aria-current")
    index = i
    const row = list.children[i]
    row.setAttribute("aria-current", "true")
    dock.style.setProperty("--dock-row", String(i + 2))
    if (document.activeElement !== position) position.value = ""
    position.placeholder = clock(scene.start)
    const practice = root.closest(".video-detail")?.querySelector('.mode-nav a[href^="#practice/"]')
    if (practice) practice.href = "#practice/" + id + "/" + scene.start
    const positionLink = "#read/" + id + "/" + scene.start
    if (location.hash.startsWith("#read/" + id) && location.hash !== positionLink)
      history.replaceState(history.state, "", positionLink)
    const source = row.querySelector(".original")
    const update = YtllTime.paint(source, scene.text, scene.words, search.value.trim())
    row.querySelector("time").textContent = clock(scene.start)
    translation(row.querySelector(".translated"), scene)
    const tick = (ms) => {
      update(ms)
      row.classList.toggle("reading", ms >= scene.start && ms < scene.end)
    }
    const controls = passagePlayer(scene, offline, {
      navigation,
      tick,
      onPlaying: (playing) => {
        const line = row.querySelector(".line-pick")
        line.title = playing ? "この区間を一時停止" : "この区間を再生"
        line.lastElementChild.replaceWith(icon(playing ? "pause" : "play"))
      },
      warm: true,
      exact: true,
      prefs: preferences,
      ended: () => {
        if (!follow.checked || preferences.loop) return
        if (parent.instances && parent.occurrence + 1 < parent.instances.length)
          select(i, true, parent.occurrence + 1)
        else step(1, true).catch((e) => say(e.message, true))
      },
    })
    current = { item: parent, row, scene, transport: controls }
    updateSelection("")
    const modeLabel = !offline
      ? "YouTube"
      : !scene.words?.length
        ? "区間同期"
        : scene.timing === "youtube"
          ? "単語同期"
          : "単語同期（音声認識）"
    heading.replaceChildren(
      el("h2", {}, modeLabel),
      el(
        "span.note",
        {},
        (page.offset + i + 1).toLocaleString("ja-JP") + " / " + page.count.toLocaleString("ja-JP"),
      ),
    )
    player.replaceChildren(heading, controls.node)
    hand.replaceChildren()
    if (parent.instances) {
      const choices = dropdown(
        "繰り返しの位置",
        parent.instances.map((c, j) => [
          j,
          j + 1 + "回目　" + clock(c.start) + "." + String(c.start % 1000).padStart(3, "0"),
        ]),
      )
      choices.value = String(n ?? parent.occurrence)
      choices.onchange = () => select(i, true, Number(choices.value))
      hand.append(choices)
    }
    if (offline) hand.append(el("label.bar", {}, follow, "次の区間も続けて再生"))
    hand.append(selectedText, el("div.bar", {}, controls.choose, save, compare, explain, edit))
    if (follow.checked) queueMicrotask(preload)
    if (play) {
      if (seek !== null) controls.fromWord(seek)
      else controls.startOver()
      scrollToScene(row)
    }
  }

  async function step(delta, play) {
    if (!current) return
    const target = index + delta
    if (target >= 0 && target < page.rows.length) select(target, play)
    else if (delta === 1 && page.offset + target < page.count)
      await load({ offset: page.offset + target }, play)
    else if (delta === -1 && page.offset > 0)
      await load({ at: (page.rows[0].group_start ?? page.rows[0].start) - 1 }, play)
  }

  function row(item, i) {
    const name = page.speakers[item.speaker]
    const before = page.rows[i - 1]
    // Name a person where they begin to speak. Without voices, a dash marks another person.
    const who =
      name && (item.turn || before?.speaker !== item.speaker)
        ? el("span.voice-name", {}, name)
        : !name && item.turn
          ? el("span.voice-name", { "aria-label": "別の話者" }, "–")
          : null
    const original = el("span.original", { lang: video.lang, dir: "auto" })
    YtllTime.paint(original, item.text, item.words, search.value.trim())
    if (offline && item.words?.length) original.classList.add("seekable")
    const tr = el("span.translated", { lang: page.target, dir: "auto" })
    translation(tr, item)
    const time = el(
      "span.line-time",
      {},
      el("time", {}, clock(item.start)),
      item.instances ? el("span.repetitions", {}, item.instances.length + "回") : null,
    )
    const button = el(
      "button.line-pick",
      {
        type: "button",
        onclick: (event) => {
          const target = event.target.closest(".timed-word")
          if (event.detail && (selecting || getSelection()?.toString().trim())) return
          select(i, true, null, offline && target ? Number(target.dataset.start) : null)
        },
      },
      time,
      el("span.line-text", {}, who, original, tr),
      icon("play"),
    )
    button.title = "この区間を再生"
    const line = el("li", {}, button)
    if (name) {
      line.classList.add("voice")
      YtllVoice.paint(line, item.speaker)
    }
    return line
  }

  async function load(params = {}, play = false) {
    const ticket = ++generation
    clearTimeout(timer)
    const query = new URLSearchParams({ q: search.value.trim(), mode: mode.value, ...params })
    const data = await api("/api/videos/" + id + "/reader?" + query)
    if (ticket !== generation || !root.isConnected) return
    // A title, channel or saved phrase alone may have matched in history.
    if (ticket === 1 && fromHistory && !data.count) {
      search.value = ""
      return load(params)
    }
    current?.transport.dispose()
    current = null
    page = data
    list.dataset.language = format.value
    list.replaceChildren(...page.rows.map(row))
    dock.hidden = !page.count
    pageControls.hidden = page.count <= page.size
    before.disabled = first.disabled = !page.offset
    after.disabled = page.offset + page.rows.length >= page.count
    for (const b of [before, first, after]) b.setAttribute("aria-disabled", String(b.disabled))
    const range = page.count
      ? page.offset + 1 + "–" + (page.offset + page.rows.length) + " / " + page.count.toLocaleString("ja-JP")
      : "該当なし"
    status.textContent = range + "　元の字幕 " + page.total.toLocaleString("ja-JP") + "区間"
    if (page.rows.length) {
      select(page.index, play)
      if (!play && current && params.at !== undefined && document.activeElement !== search)
        scrollToScene(current.row)
    } else list.append(el("li.empty", {}, search.value ? "一致する字幕はありません。" : "字幕は準備中です。"))
  }
  let searchOrigin
  function searchNearScene() {
    searchOrigin ??= current?.scene.start ?? 0
    const at = searchOrigin
    if (!search.value.trim()) searchOrigin = undefined
    return load({ at })
  }
  search.oninput = () => {
    stopSound()
    generation++
    clearTimeout(timer)
    timer = setTimeout(
      () =>
        searchNearScene().catch((e) => {
          if (root.isConnected) say(e.message, true)
        }),
      220,
    )
  }
  search.onkeydown = (event) => {
    if (event.key === "Enter" && !event.isComposing) searchNearScene().catch((e) => say(e.message, true))
  }
  position.onkeydown = (event) => {
    if (event.key === "Enter" && !event.isComposing) jump.click()
  }
  mode.onchange = () => load({ at: current?.scene.start ?? 0 }).catch((e) => say(e.message, true))
  format.onchange = () => {
    list.dataset.language = format.value
  }
  onPage().signal.addEventListener(
    "abort",
    () => {
      clearTimeout(timer)
      generation++
    },
    { once: true },
  )
  await load(at == null ? {} : { at })
}
