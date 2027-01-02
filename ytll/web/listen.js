import { action, api, clock, day, el, link, main, modal, say, watch } from "./app.js"
import { resumeAt, thumbnail, videoImage, videoMenu, recognitionButton } from "./videos.js"
import { transport, stopSound, icon, passagePlayer, selectedSpan, spokenText } from "./player.js"
import { phraseButton } from "./scenes.js"
import { reader } from "./reader.js"
import { videoUsage } from "./usage.js"
export { stopSound }

function disposePlayers(root) {
  root.querySelectorAll(".transport").forEach((p) => p.controller.dispose())
}

function sceneList(cards, selected, choose, daily) {
  const list = el("ol.scene-list")
  cards.forEach((card, index) => {
    const button = el("button.scene-pick", { type: "button", onclick: () => choose(index) })
    if (index === selected) button.setAttribute("aria-current", "step")
    if (daily && card.video_id) button.append(videoImage(card.video_id))
    button.append(
      el("span.pick-label", {}, el("time", {}, clock(card.start)), card.reason || "練習"),
      el(
        "span.pick-caption",
        {},
        daily
          ? card.title || "保存したフレーズ"
          : card.end > card.start
            ? ((card.end - card.start) / 1000).toFixed(1) + "秒"
            : "聞き逃した箇所",
      ),
    )
    list.append(el("li", {}, button))
  })
  return list
}

function example(item, offline) {
  const sentence = el("p", { lang: item.lang, dir: "auto" })
  const sync = YtllTime.paint(sentence, item.context || item.text, item.words, item.matched)
  const player = transport(item, offline, { tick: sync })
  if (offline) spokenText(sentence, player)
  const show = el(
    "details",
    {},
    el("summary", {}, "原文と訳"),
    sentence,
    el("p.note", {}, item.translation || item.tr || "訳はまだありません。"),
  )
  return el("li.scene", {}, player?.node, show)
}

function compareAttempt(raw, card) {
  const normalize = (s) =>
    s
      .normalize("NFKC")
      .toLowerCase()
      .replace(/[‘’']/gu, "")
      .replace(/[^\p{L}\p{N}]+/gu, " ")
      .trim()
  const attempt = normalize(raw)
  if (!attempt) return ""
  const contains = (form) => {
    const needle = normalize(form)
    if (!needle) return false
    return /[ぁ-ヿ一-龯ก-๙]/u.test(needle)
      ? attempt.includes(needle)
      : (" " + attempt + " ").includes(" " + needle + " ")
  }
  if (contains(card.text)) return "今回の表現と一致"
  if (card.variants?.some(contains)) return "同じ表現の別の形です。"
  return ""
}

/** One scene in three steps: listen, read the original, then check the meaning. */
function question(card, finish, preferences) {
  const text = card.context || card.text || ""
  const phrase = el("p.sentence", { lang: card.lang, dir: "auto" })
  const sync = YtllTime.paint(phrase, text, card.words, text === card.text ? "" : card.text)
  const tick = (ms) => {
    sync(ms)
    phrase.classList.toggle("reading", ms >= card.start && ms < card.end)
  }
  const controls = passagePlayer(card, card.offline, { tick, warm: true, prefs: preferences })
  if (card.offline && controls) {
    spokenText(phrase, controls)
    phrase.addEventListener("mouseup", () => {
      const span = selectedSpan(phrase)
      if (span) controls.selection(span)
    })
  }
  const box = el("article.lesson.stack", {}, controls?.node)
  if (!card.text) {
    box.append(
      el("p", {}, "この場面の字幕は準備中です。"),
      el(
        "div.bar",
        {},
        action("字幕を確認し直す", async () => {
          await api(`/api/videos/${card.video_id}/refresh`, {})
          say("字幕を確認しています。少し待ってから、もう一度開いてください。")
        }),
      ),
    )
    return box
  }

  const attempt = el("input.form-control", {
    type: "text",
    id: "attempt",
    value: card.attempt || "",
    oninput: (event) => { card.attempt = event.target.value },
    autocomplete: "off",
    spellcheck: false,
  })
  attempt.placeholder = "聞こえた言葉を入力（任意）"
  attempt.setAttribute("aria-label", "聞こえた言葉のメモ")
  const memo = el("div.memo", {}, attempt)
  const transcript = el("p.note", { hidden: true })
  const comparison = el("p.note", { role: "status", hidden: true })
  const words = el("div.reveal.stack", { hidden: true })
  const answer = el("div.reveal.stack", { hidden: true })
  const original = action("原文を見る", async () => {
    memo.hidden = true
    words.hidden = false
    const memoText = attempt.value.trim()
    transcript.hidden = !memoText
    transcript.replaceChildren(el("strong", {}, "メモ　"), el("bdi", { dir: "auto" }, memoText))
    comparison.textContent = compareAttempt(memoText, card)
    comparison.hidden = !comparison.textContent
    if (controls) tick(controls.position())
    meaning.focus()
  })
  const meaning = action(finish ? "意味と自己評価へ" : "意味を見る", async () => {
    meaning.hidden = true
    answer.hidden = false
    answer.querySelector("button")?.focus()
  })
  attempt.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.isComposing) original.click()
  })
  memo.append(original)
  words.append(phrase, transcript, comparison, el("div.bar", {}, controls?.choose, meaning))

  if (card.text !== text)
    answer.append(el("p", {}, el("strong", {}, "対象の表現　"), el("bdi", { dir: "auto" }, card.text)))
  if (card.tr) answer.append(el("p.meaning", {}, card.tr))
  if (card.nuance) answer.append(el("p", {}, card.nuance))
  if (card.listening_hint) answer.append(el("p", {}, el("strong", {}, "音のポイント　"), card.listening_hint))
  else if (card.note) answer.append(el("p", {}, card.note))
  if (card.translation && card.translation !== card.tr) {
    answer.append(
      el(
        "p.note",
        {},
        (card.engine === "edited"
          ? "文の訳（編集済み）　"
          : card.engine === "youtube"
            ? "文の訳　"
            : /^(claude|codex|muse|hermes)/.test(card.engine)
              ? "文の訳（AI）　"
              : "文の自動訳　") + card.translation,
      ),
    )
  } else if (!card.note && !card.tr) {
    answer.append(el("p.note", {}, "この場面にはまだ訳がありません。"))
  }
  if (card.others?.length) {
    answer.append(
      el(
        "details",
        {},
        el("summary", {}, `同じ表現を別の場面で聞く（${card.others.length}か所）`),
        el("ul.lines.scenes", {}, ...card.others.map((other) => example(other, card.offline))),
      ),
    )
  }
  const again = controls
    ? action("字幕を隠して等速で再生", async () => {
        words.hidden = answer.hidden = true
        memo.hidden = meaning.hidden = false
        controls.selection(null)
        original.focus()
        controls.startOver(true)
      })
    : null
  if (finish) {
    let saving = false
    const grade = (label, value) =>
      action(label, async () => {
        if (saving) return
        saving = true
        try {
          await finish(card, value)
        } finally {
          saving = false
        }
      })
    answer.append(
      el("div.bar", {}, again),
      el(
        "div.stack.tight",
        {},
        el("h2", {}, "どこまで聞けましたか"),
        el("div.bar", {}, grade("まだ難しい", 0), grade("聞き直して分かった", 1), grade("一度で分かった", 2)),
      ),
    )
  } else {
    answer.append(
      el(
        "div.bar",
        {},
        again,
        phraseButton(card),
      ),
    )
  }
  box.append(memo, words, answer)
  return box
}

/** Hands the questions to Muse, and takes the answers back. */
function openMuse(data, video) {
  const start = video ? "ytll study --video " + video.id : "ytll study"
  const usage = el("p.note", { role: "status" })
  const body = [
    el(
      "div.stack.tight",
      {},
      el("h3", {}, "この PC で練習する"),
      el("p", {}, "端末で ", el("code", {}, start), " を実行"),
      el(
        "div.bar",
        {},
        action(
          "コマンドをコピー",
          async () => {
            await navigator.clipboard.writeText(start)
            say("起動コマンドをコピーしました。")
          },
          false,
          true,
        ),
        action(
          "利用枠を確認",
          async () => {
            usage.textContent = "確認中…"
            try {
              const status = await api("/api/muse/usage", {})
              usage.textContent = status.message
              if (status.busy)
                usage.append(
                  "。",
                  el(
                    "a",
                    { href: video ? "#practice/" + video.id : "#review", onclick: () => close() },
                    "ブラウザーで復習",
                  ),
                )
            } catch (error) {
              usage.textContent = ytllErrorText(error)
            }
          },
          false,
          true,
        ),
      ),
      usage,
    ),
  ]
  if (data.cards.some((c) => c.video_id && c.text && c.context && !c.nuance)) {
    body.push(
      el(
        "div.stack.tight",
        {},
        el("h3", {}, "解説を付ける"),
        el("p.note", {}, "問題と前後の字幕を Muse Code に1回送ります。契約の使用枠を使います。"),
        el(
          "div",
          {},
          action("Muse に解説を頼む", async () => {
            const page = location.hash
            say("解説を作っています。終わるとここに表示します。", false, true)
            const result = await api("/api/lesson/explain", video ? { video: video.id } : {})
            if (location.hash !== page) return
            if (result.prepared) {
              close()
              await (video ? practice(video.id) : showReview())
            }
            say(
              result.prepared
                ? `${result.prepared}場面の解説を保存しました。「意味を見る」で読めます。`
                : "新しく解説が必要な場面はありません。",
            )
          }),
        ),
      ),
    )
  }
  body.push(
    el(
      "div.stack.tight",
      {},
      el("h3", {}, "別の端末で練習する"),
      el(
        "p",
        {},
        "原文、訳、時刻のリンクをまとめて Muse に貼り付けます。",
        video ? "成績は記録しません。" : "",
      ),
      el(
        "div.bar",
        {},
        action("問題をコピー", async () => {
          await navigator.clipboard.writeText(data.muse)
          say("問題をコピーしました。Muse に貼り付けてください。")
        }),
        action("ファイルに保存", async () => {
          const url = URL.createObjectURL(new Blob([data.muse], { type: "text/plain;charset=utf-8" }))
          el("a", { href: url, download: "muse-ytll.txt" }).click()
          setTimeout(() => URL.revokeObjectURL(url), 1000)
        }),
      ),
    ),
  )
  if (!video) {
    const input = el("textarea.form-control", { rows: 3, id: "muse-result" })
    body.push(
      el(
        "div.stack.tight",
        {},
        el("label", { htmlFor: "muse-result" }, "Muse から返った結果を取り込む"),
        input,
        el("p.note", {}, "[ ] で囲まれた部分を貼り付けます。翌朝4時まで取り込めます。"),
        el(
          "div",
          {},
          action("取り込む", async () => {
            let answers
            try {
              answers = JSON.parse(input.value.trim().replace(/^```(?:json)?\s*|\s*```$/gi, ""))
            } catch {
              throw new Error("Muse から返った [ ] の部分を貼り付けてください。")
            }
            const result = await api("/api/lesson/grade", { answers })
            close()
            await showReview()
            say(result.recorded ? `${result.recorded}件の結果を記録しました。` : "すでに記録済みです。")
          }),
        ),
      ),
    )
  }
  const close = modal(video ? "この動画を Muse で練習" : "Muse で復習", body)
}

// Returning from the transcript should reopen the question. Drafts stay in this tab's memory.
const studyDays = new Map()

export async function showReview() {
  stopSound()
  const hash = location.hash
  const date = hash.match(/^#review\/(\d{4}-\d{2}-\d{2})$/)?.[1]
  const data = await api("/api/lesson", date ? { date } : {})
  if (hash !== location.hash) return
  const format = (value) => {
    const [year, month, day] = value.split("-")
    return year + "年" + Number(month) + "月" + Number(day) + "日"
  }
  const shortDate = (value) => {
    const [year, month, day] = value.split("-")
    return year === String(new Date().getFullYear()) ? Number(month) + "/" + Number(day) : value
  }
  const selector = el("select.form-select", {
    "aria-label": "聞き取りの日付",
    onchange: (event) => { location.hash = "review" + (event.target.value ? "/" + event.target.value : "") },
  }, el("option", { value: "" }, data.today ? shortDate(data.today) : "今日"),
    ...data.previous.map((value) => el("option", { value, selected: value === date }, shortDate(value))))
  const chooseDate = data.previous.length ? el("div.bar.lesson-date", {},
    el("label.bar", {}, "出題日", selector), date ? el("a", { href: "#review" }, "今日に戻る") : el("span.note", {}, "毎朝4時に更新")) : null
  const group = el("section.stack.practice")
  const side = el("aside")
  const heading = el("h1", { tabIndex: -1 }, date ? "過去の聞き取り" : "今日の聞き取り")
  const progress = !data.cards.length && !data.done ? null : date ? el("span.note", {}, format(date) + "　聞き直しは今日の採点に影響しません。") : el(
    "div.lesson-progress",
    {},
    el("progress", {
      max: data.limit,
      value: Math.min(data.done, data.limit),
      "aria-label": "今日の進み具合",
    }),
    el("span", {}, data.done + " / " + data.limit + " 問終了"),
  )
  const frame = el("div.learn", {}, group, side)
  disposePlayers(main)
  main.replaceChildren(el("div.bar.apart.section-heading", {}, heading, chooseDate, progress), frame)
  const p = data.progress
  const cards = data.cards
  const earlier = studyDays.get(data.day)
  const id = (card) => card.key || JSON.stringify([card.video_id, card.start, card.text])
  for (const card of cards) card.attempt = earlier?.attempts.get(id(card)) || ""
  const session = { attempts: earlier?.attempts ?? new Map(), selected: null }
  studyDays.set(data.day, session)
  const preferences = {}
  function choose(index) {
    stopSound()
    disposePlayers(group)
    const current = cards[index]
    const finish = async (item, grade) => {
      const result = await api("/api/lesson/grade", { answers: [{ key: item.key, grade }] })
      if (hash !== location.hash) return
      session.attempts.delete(item.key)
      await showReview()
      if (hash !== location.hash) return
      if (result.due_at) {
        const phrase = Array.from(item.text)
        const text = phrase.slice(0, 48).join("") + (phrase.length > 48 ? "…" : "")
        main.querySelector(".section-heading")?.after(
          el("p.note", { role: "status" }, "「" + text + "」を評価しました。次回の復習は " + day(result.due_at)),
        )
      }
      main.querySelector("h1")?.focus()
    }
    side.replaceChildren()
    let notice = null
    if (data.pending) {
      const { video_id, title, at } = data.pending
      notice = el(
        "div.stack.tight",
        {},
        el("h2", {}, ["cancelled", "dismissed"].includes(data.pending.state) ? "字幕取得を中止した聞き逃し"
          : data.pending.state === "failed" ? "字幕取得に失敗した聞き逃し" : "字幕待ちの聞き逃し"),
        el("a", { href: "#practice/" + video_id + "/" + at }, clock(at) + "　" + (title || "動画で確認")),
        data.pending.state && data.pending.state !== "dismissed" ? el("a", { href: "#exports" }, "作成状況を開く") : null,
      )
    }
    if (current) {
      session.selected = id(current)
      const label = el(
        "div.lesson-title.bar",
        {},
        current.reason !== "視聴した動画" ? current.reason : null,
        current.video_id ? el("time", {}, "出題位置 " + clock(current.start)) : null,
        current.video_id
          ? el("a", { href: "#read/" + current.video_id + "/" + current.start }, "前後の字幕")
          : null,
      )
      if (date && current.grade != null)
        label.append(el("span.note", {}, "当時の評価　" + ["まだ難しい", "聞き直して分かった", "一度で分かった"][current.grade]))
      const exercise = question(current, date ? null : finish, preferences)
      exercise.querySelector("#attempt")?.addEventListener("input", () => {
        session.attempts.set(id(current), current.attempt)
      })
      const title = el("div.lesson-video", {}, current.video_id ? videoImage(current.video_id) : null,
        el("h2", { tabIndex: -1 }, current.title || "保存したフレーズ"))
      group.replaceChildren(title, label, exercise)
      if (current.video_id)
        group.append(
          el(
            "div.bar.apart.under-player",
            {},
            el("a", { href: "#practice/" + current.video_id + "/" + current.start }, "この動画で練習"),
            el("span.note", {}, current.offline ? "このPCの音声" : "YouTube の音声"),
          ),
        )
      side.append(
        el("section", {}, el("h2", {}, (date ? "この日の問題 " : "残り ") + cards.length + "問"),
          sceneList(cards, index, (next) => {
            choose(next)
            const header = Math.max(0, document.querySelector(".top").getBoundingClientRect().bottom)
            if (group.getBoundingClientRect().top < header) group.scrollIntoView({ block: "start", behavior: "instant" })
            group.querySelector(".lesson-video h2").focus({ preventScroll: true })
          }, true)),
      )
    } else {
      group.replaceChildren(
        el(
          "h2",
          {},
          data.done >= data.limit
            ? "今日の聞き取りは完了です"
            : data.pending
              ? data.pending.state ? "次の問題には字幕の取得が必要です" : "次の問題は字幕待ちです"
              : "練習できる場面がありません",
        ),
        !data.done && !data.pending
          ? el("p", {}, "YouTube の再生中に Alt + M で聞き逃した場面を残すか、視聴履歴から動画を追加してください。")
          : "",
        notice,
        el("a.btn.btn-outline-secondary", { href: "#history" }, "履歴から動画を選ぶ"),
      )
      if (data.latest_miss) {
        const { video_id, title, pos } = data.latest_miss
        group.insertBefore(el("a", { href: "#practice/" + video_id + "/" + pos },
          "最後に残した場面を聞き直す　", clock(pos), "　", title), group.lastElementChild)
      }
      if (data.done >= data.limit) group.append(el("p.note", {}, "次の更新は午前4時です。"))
    }
    if (current && notice) side.append(notice)
    if (data.muse)
      side.append(
        el(
          "div",
          {},
          action("Muse で復習", () => openMuse(data)),
        ),
      )
    if (p?.total)
      side.append(
        el(
          "section",
          {},
          el("h2", {}, "過去7日間"),
          el(
            "dl.facts",
            {},
            el("dt", {}, "練習"),
            el("dd", {}, p.expressions + "表現・" + p.total + "回"),
            ...(p.transfers
              ? [el("dt", {}, "別の場面でも一度で"), el("dd", {}, p.first_try + " / " + p.transfers + "回")]
              : []),
          ),
        ),
      )
  }
  choose(Math.max(0, cards.findIndex((card) => id(card) === earlier?.selected)))
}

export async function practice(id, mode = "practice", at = null) {
  const hash = location.hash
  const path = "/api/videos/" + id + "/practice?view=" + mode +
    (mode === "practice" && at !== null ? "&at=" + at : "")
  const data = await api(path)
  if (location.hash !== hash) return
  const { cards, video, sessions, offline } = data
  const from = resumeAt(sessions[0]?.last_pos ?? 0, video.duration)
  const about = el(
    "div.about",
    {},
    thumbnail(video, sessions[0]?.last_pos ?? 0),
    el(
      "div.stack.tight",
      {},
      el("div", {}, el("h1", {}, video.title || id), el("p.note", {}, video.channel)),
      el(
        "div.bar.video-actions",
        {},
        el(
          "a.btn.btn-outline-secondary.btn-sm",
          { href: watch(id, from), target: "_blank", rel: "noreferrer" },
          from ? "YouTube で " + clock(from) + " から見る" : "YouTube で見る",
        ),
        data.muse || (mode !== "practice" && data.has_captions)
          ? action(
              "Muse で練習",
              async () => {
                const lesson = data.muse ? data : await api("/api/videos/" + id + "/practice?view=practice")
                if (lesson.muse) openMuse(lesson, video)
                else say("練習に使える場面がまだありません。")
              },
              false,
              true,
            )
          : null,
        recognitionButton(video, true),
        videoMenu(
          video,
          () => {
            location.hash = "history"
          },
          true,
          data.has_captions,
        ),
      ),
    ),
  )
  const tabs = el("nav.switch", { "aria-label": "動画の表示" })
  for (const [key, label] of [
    ["practice", "聞き取り"],
    ["read", "字幕を読む"],
    ["visits", "視聴記録 " + data.visits + "回"],
  ]) {
    const tab = el("a", { href: "#" + key + "/" + id }, label)
    if (mode === key) tab.setAttribute("aria-current", "page")
    tabs.append(tab)
  }
  const place = el("section.stack")
  const heading = el(
    "div.bar.apart.mode-nav",
    {},
    el("a.back", { href: "#history" }, icon("previous"), "視聴履歴"),
    tabs,
  )
  const area = el("div.video-detail.stack", {}, about, heading, place)
  area.dataset.view = mode
  main.replaceChildren(area)
  if (mode !== "visits" && !data.has_captions && !cards.some((card) => card.text)) {
    const { state, message } = data.caption_job ?? {}
    if (data.caption_job?.tab_only || data.blocked) {
      const why = data.caption_job?.tab_only ? message : data.trouble
      place.append(el("p", {}, why), link(watch(id, from), "YouTube で開く ↗"))
      return
    }
    const active = state === "waiting" || state === "running"
    const label = {
      failed: "字幕を取得できませんでした。", cancelled: "字幕の取得をキャンセルしました。",
      waiting: "字幕の取得待ちです。", running: "字幕を取得しています。",
    }[state] || "この動画にはまだ字幕がありません。"
    const why = message || data.trouble || ""
    const detail = why && !label.startsWith(why)
    // A reason says it all: not "waiting" and "cannot" in one line, nor "failed" twice.
    const alone = detail && !["running", "cancelled"].includes(state)
    place.append(el("p", {}, alone ? why : label + (detail ? "　" + why : "")))
    if (data.previous_captions) {
      place.append(action("言語を自動に戻して以前の字幕を読む", async () => {
        await api("/api/videos/" + id + "/recognition", {fixed_lang: ""})
        if (place.isConnected) await practice(id, mode, at)
      }))
    }
    if (active) {
      place.append(el("a", { href: "#exports" }, "作成状況を開く"))
      waitForCaptions(id, mode, at, place)
    } else {
      place.append(action(state === "failed" ? "もう一度試す" : "字幕を取得する", async () => {
        await api("/api/videos/" + id + "/retry", {})
        if (place.isConnected) await practice(id, mode, at)
      }, true))
    }
    return
  }
  if (mode === "read") {
    await reader(place, video, offline, at)
    return
  }
  if (mode === "visits") {
    if (data.usage?.total.length) place.append(videoUsage(data.usage))
    else place.append(el("p.note", {}, "この動画には翻訳プランの使用率の記録がありません。"))
    const list = el("ol.lines.visits")
    const more = action("以前の記録を表示", async () => {
      const next = await api(path + "&offset=" + list.children.length)
      append(next.sessions)
    })
    function append(batch) {
      list.append(
        ...batch.map((s) =>
          el(
            "li",
            {},
            el("time", {}, s.watched_ms ? "視聴時間 " + clock(s.watched_ms) : "日時のみ"),
            el("p", {}, day(s.started_at)),
            s.watched_ms
              ? el(
                  "div.bar",
                  {},
                  s.first_pos !== s.last_pos ? "開始位置 " + clock(s.first_pos) : null,
                  link(watch(id, s.last_pos), "YouTube で " + clock(s.last_pos) + " から見る"),
                  el("a", { href: "#read/" + id + "/" + s.last_pos }, "前後の字幕"),
                )
              : null,
          ),
        ),
      )
      more.hidden = list.children.length >= data.visits || !batch.length
    }
    append(sessions)
    place.append(sessions.length ? list : el("p", {}, "視聴の記録はありません。"), more)
    return
  }
  const preferences = {}
  function draw(index) {
    stopSound()
    disposePlayers(place)
    const card = cards[index]
    tabs.querySelector('a[href^="#read/"]').href = "#read/" + id + "/" + card.start
    const controls = el("div.bar.scene-nav")
    if (cards.length > 1) {
      const prev = action(index === 0 ? "最後へ" : "前へ", () => draw((index + cards.length - 1) % cards.length), false, true)
      const next = action(index === cards.length - 1 ? "最初へ" : "次へ", () => draw((index + 1) % cards.length), false, true)
      prev.prepend(icon("previous"))
      next.append(icon("next"))
      controls.append(prev, next)
    }
    const heading = el(
      "div.bar.apart.lesson-title",
      {},
      el(
        "h2",
        {},
        "場面 " + (index + 1) + " / " + cards.length + "　" + (card.reason === "聞き逃し" ? "聞き逃し" : "自由練習"),
      ),
      controls,
    )
    card.offline = offline
    const study = el("section.stack", {}, heading, question(card, null, preferences))
    const side = el(
      "aside",
      {},
      el("section", {}, el("h2", {}, "練習する場面"), sceneList(cards, index, draw, false)),
    )
    place.replaceChildren(el("div.learn", {}, study, side))
  }
  if (cards.length) {
    cards.sort((a, b) => a.start - b.start)
    const exact = cards.findIndex((card) => card.start === at)
    const marked = cards.findIndex((card) => card.at === at)
    const nearest = at == null ? 0 : cards.reduce((best, card, i) =>
      Math.abs(card.start - at) < Math.abs(cards[best].start - at) ? i : best, 0)
    draw(exact >= 0 ? exact : marked >= 0 ? marked : nearest)
  }
  else place.append(el("a", { href: "#read/" + id }, "字幕から場面を選ぶ"))
}

async function waitForCaptions(id, mode, at, place) {
  while (place.isConnected) {
    await new Promise((resolve) => setTimeout(resolve, 5000))
    if (!place.isConnected) return
    try {
      const data = await api("/api/videos/" + id + "/practice?view=read")
      if (!place.isConnected) return
      if (data.has_captions || !["waiting", "running"].includes(data.caption_job?.state))
        return practice(id, mode, at)
      place.querySelector("p").textContent = data.caption_job.message ||
        (data.caption_job.state === "running" ? "字幕を取得しています。" : "字幕の取得待ちです。")
    } catch (error) {
      if (place.isConnected) say(ytllErrorText(error), true)
      return
    }
  }
}
