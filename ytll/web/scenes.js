// One player for all examples, even when a phrase occurs thousands of times.
import { action, api, clock, el, modal, onPage, say } from "./app.js"
import { spokenText, stopSound, transport } from "./player.js"

export async function savePhrase(card) {
  const result = await api("/api/phrases", card)
  say(result.new ? "フレーズに保存しました。" : "保存済みのフレーズです。")
}

export function compareScenes(text, from) {
  stopSound()
  const query = el("input.form-control", {
    type: "search",
    "aria-label": "聞き比べる表現",
    maxLength: 160,
    value: text,
  })
  const { panel, search, close } = sceneSearch(query, from)
  search.textContent = "検索"
  modal("場面を聞き比べる", [el("div.bar", {}, query, search), panel])
  panel.closest(".modal").addEventListener("hide.bs.modal", close, { once: true })
  search.click()
}

export function sceneSearch(query, from = null) {
  const title = el("h2", { role: "status" })
  const count = el("span.note", { "aria-live": "polite" })
  const prev = action("前の場面", () => step(-1), false, true)
  const next = action("次の場面", () => step(1), false, true)
  prev.classList.add("prev-line")
  next.classList.add("next-line")
  const nav = el("div.bar", {}, prev, count, next)
  const place = el("div.scene.stack.tight")
  const panel = el("section.comparison.stack", { hidden: true }, el("div.bar.apart", {}, title, nav), place)
  const prefs = {}
  let generation = 0,
    page,
    offset,
    index,
    player,
    showText = false
  const search = action(from ? "場面を聞き比べる" : "全履歴から場面を聞き比べる", () => load(0, 0))
  const close = () => {
    generation++
    player?.dispose()
    player = page = null
    panel.hidden = true
    place.replaceChildren()
  }
  if (!from) {
    onPage().signal.addEventListener("abort", close, { once: true })
    panel.firstElementChild.append(action("聞き比べを閉じる", () => {
      close()
      search.focus()
    }, false, true))
  }
  query.addEventListener("input", close)
  query.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.isComposing && query.value.trim()) search.click()
  })
  function enable(button, disabled) {
    button.disabled = disabled
    button.setAttribute("aria-disabled", String(disabled))
  }
  function show(i, play) {
    player?.dispose()
    index = i
    const item = page.scenes[index]
    const total = offset + page.scenes.length
    count.textContent = offset + i + 1 + " / " + total + (page.more ? "+" : "")
    enable(prev, !offset && !i)
    enable(next, i + 1 === page.scenes.length && !page.more)
    const source = el(
      "a.note",
      { href: "#read/" + item.video_id + "/" + item.start },
      clock(item.start) + "　" + (item.title || item.video_id),
    )
    source.addEventListener("click", () => {
      const dialog = panel.closest(".modal")
      if (dialog && source.hash === location.hash) window.bootstrap.Modal.getInstance(dialog)?.hide()
    })
    const sentence = el("p", { lang: item.lang, dir: "auto" })
    const tick = YtllTime.paint(sentence, item.text, item.words, item.matched)
    player = transport(item, item.offline, { tick, prefs })
    if (item.offline) spokenText(sentence, player)
    const translation = el("p.note", { dir: "auto" })
    YtllTime.paint(translation, item.tr || "訳はまだありません。", [], item.matched ? "" : query.value.trim())
    const details = el(
      "details",
      { open: showText },
      el("summary", {}, "原文と訳"),
      sentence,
      translation,
      action("フレーズに保存", () => savePhrase({ ...item, context: item.text }), false, true),
    )
    details.ontoggle = () => {
      if (details.isConnected) showText = details.open
    }
    place.replaceChildren(source, player.node, details)
    if (play && item.offline) player.startOver()
  }
  async function step(direction) {
    if (!page) return
    const i = index + direction
    if (i >= 0 && i < page.scenes.length) return show(i, true)
    if (i < 0 && offset) return load(Math.max(0, offset - page.size), -1)
    if (page.more) return load(offset + page.scenes.length, 1)
  }
  async function load(start, direction) {
    const value = query.value.trim()
    if (!value) {
      query.focus()
      return
    }
    const token = ++generation
    enable(prev, true)
    enable(next, true)
    stopSound()
    const result = await api("/api/scenes", { query: value, offset: start }).catch((error) => {
      if (token !== generation || !panel.isConnected) return
      close()
      throw error
    })
    if (token !== generation || !panel.isConnected || !result) return
    panel.hidden = false
    page = result
    offset = start
    nav.hidden = !page.scenes.length
    if (!page.scenes.length) {
      player?.dispose()
      place.replaceChildren()
      title.textContent = "履歴の字幕に見つかりませんでした。"
      return
    }
    title.textContent =
      (page.forms.length ? page.forms.join(" / ") : "「" + value + "」") + " が字幕・訳にある場面"
    // Stable within a page. Prefer a playable example from a different
    // time, then another source. Keep the starting scene accessible.
    function rank(s) {
      if (from && s.video_id === from.video_id && s.end > from.start && s.start < from.end) return 2
      return s.offline ? 0 : 1
    }
    page.scenes.sort((a, b) => rank(a) - rank(b))
    const i = direction < 0 ? page.scenes.length - 1 : 0
    show(i, Boolean(direction || from))
  }
  return { panel, search, close }
}
