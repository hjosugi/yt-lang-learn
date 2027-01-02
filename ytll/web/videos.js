// The list of videos, and everything that can be done to one of them.
import { action, api, readList, choice, clock, el, languageName, link, main, modal, onPage, open, say, switcher, watch } from "./app.js"
import { icon } from "./player.js"
import { destination } from "./storage.js"
import { sceneSearch } from "./scenes.js"

const SOURCES = { manual: "投稿者の字幕", auto: "自動字幕", asr: "音声認識", live: "再生中の音声" }

/** Where to go on from. A few seconds in, or the end credits, count as the beginning. */
export const resumeAt = (pos, duration) => (pos > 10000 && !(duration && pos >= duration * 970) ? pos : 0)

function dayName(seconds) {
  const date = new Date(seconds * 1000),
    today = new Date()
  const ago = Math.round(
    (new Date(today).setHours(0, 0, 0, 0) - new Date(date).setHours(0, 0, 0, 0)) / 86400000,
  )
  if (ago === 0) return "今日"
  if (ago === 1) return "昨日"
  return date.toLocaleDateString("ja-JP", {
    ...(date.getFullYear() === today.getFullYear() ? {} : { year: "numeric" }),
    month: "long",
    day: "numeric",
    weekday: "short",
  })
}
const timeOf = (seconds) =>
  new Date(seconds * 1000).toLocaleTimeString("ja-JP", { hour: "numeric", minute: "2-digit" })

export function videoImage(id) {
  return el("img", {
    alt: "", loading: "lazy", referrerPolicy: "no-referrer",
    onerror: (event) => event.target.remove(),
    src: `https://i.ytimg.com/vi/${id}/mqdefault.jpg`,
  })
}

export function thumbnail(video, pos = 0) {
  const part = video.duration ? Math.min(1, pos / (video.duration * 1000)) : 0
  return el(
    "a.thumb",
    {
      href: watch(video.id, resumeAt(pos, video.duration)),
      target: "_blank",
      rel: "noreferrer",
      tabIndex: -1,
      "aria-hidden": "true",
    },
    videoImage(video.id),
    video.duration ? el("time", {}, clock(video.duration * 1000)) : null,
    part ? el("progress", { max: 1, value: part }) : null,
  )
}

// ---- the list -----------------------------------------------------------------------------------

const FILTERS = [
  ["all", "すべて"],
  ["new", "未視聴"],
  ["halfway", "途中まで"],
  ["finished", "終盤まで"],
]
const STORAGE = [
  ["all", "指定なし"],
  ["pc", "このPC"],
  ["drive", "Drive"],
  ["saved", "PCまたはDrive"],
  ["none", "未保存"],
]
const ORDER = [
  ["recent", "最近の順"],
  ["long", "視聴時間順"],
  ["frequent", "再生回数順"],
  ["title", "タイトル順"],
]
const PAGE = 30
const quantity = (n) => n.toLocaleString("ja-JP")
const current = { scope: "all", storage: "all", missed: "0", order: "recent", q: "", offset: 0 }

// Filters operate on the whole library, even when a Takeout import contains thousands of videos.
export async function showHistory() {
  const { signal } = onPage()
  const list = el("div.stack.video-list")
  const stats = el("div.library-stats", { "aria-label": "全履歴の集計" })
  const count = el("span.note", { role: "status" })
  const query = el("input.form-control", {
    type: "search",
    maxLength: 160,
    value: current.q,
    placeholder: "動画・字幕・訳を検索",
    "aria-label": "動画を探す",
  })
  const scenes = sceneSearch(query)
  const order = el(
    "select.form-select",
    { "aria-label": "動画の並び順" },
    ...ORDER.map(([value, text]) => el("option", { value, selected: value === current.order }, text)),
  )
  const storage = el("select.form-select", { "aria-label": "動画・音声の保存" },
    ...STORAGE.map(([value, text]) => el("option", { value, selected: value === current.storage }, text)))
  const missed = el("input.form-check-input", { type: "checkbox", checked: current.missed === "1" })
  storage.onchange = missed.onchange = () => {
    current.storage = storage.value
    current.missed = missed.checked ? "1" : "0"
    load(0).catch((error) => say(ytllErrorText(error), true))
  }
  let version = 0,
    timer,
    lastDraw = 0,
    previousData = ""
  const prev = action("前のページ", () => load(Math.max(0, current.offset - PAGE), true), false, true)
  const next = action("次のページ", () => load(current.offset + PAGE, true), false, true)
  const pages = el("div.bar", { hidden: true }, prev, next)
  const update = action(icon("refresh"), () => load(), false, true)
  update.title = "視聴履歴を更新"
  update.setAttribute("aria-label", update.title)
  const menu = switcher("視聴状況", FILTERS, current.scope, (key) => {
    current.scope = key
    return load(0)
  })
  const policy = el("p.note", { hidden: true, role: "status" })
  function draw({ items, summary, total, history_skip = "" }) {
    policy.hidden = !history_skip
    if (history_skip) {
      const only = history_skip.startsWith("*")
      const codes = history_skip.split(",").filter(code => code !== "*")
      const names = codes.length > 3 ? codes.length + "言語" : codes.map(languageName).join("・")
      policy.textContent = !codes.length ? "新しい視聴履歴は記録しません。"
        : only ? `今後は${names}の動画だけを記録します。` : `今後は${names}の動画を記録しません。`
    }
    stats.hidden = filters.hidden = update.hidden = !summary.videos
    const all = [
      "動画 " + quantity(summary.videos) + "本",
      "再生した動画 " + quantity(summary.watched) + "本",
      "視聴時間 " + clock(summary.spent),
      "聞き逃し " + quantity(summary.pending) + "件",
      "学習中 " + quantity(summary.learning) + "件",
    ]
    stats.replaceChildren(...all.map((text) => el("span", {}, text)))
    count.textContent =
      total > PAGE
        ? current.offset + 1 + "–" + (current.offset + items.length) + " / " + quantity(total) + "本"
        : quantity(total) + "本"
    pages.hidden = total <= PAGE
    for (const [button, disabled] of [
      [prev, current.offset === 0],
      [next, current.offset + items.length >= total],
    ]) {
      button.disabled = disabled
      button.setAttribute("aria-disabled", String(disabled))
    }
    const fragment = document.createDocumentFragment()
    let day = null,
      rows
    for (const video of items) {
      const name = current.order === "recent" ? dayName(video.last_at) : ""
      if (name !== day) {
        day = name
        rows = el("ul.videos")
        fragment.append(name ? el("section", {}, el("h2.day", {}, name), rows) : rows)
      }
      rows.append(videoRow(video, () => load().catch((e) => say(ytllErrorText(e), true)), Boolean(name)))
    }
    if (!items.length) {
      fragment.append(
        el(
          "p",
          {},
          summary.videos
            ? "当てはまる動画はありません。"
            : "まだ履歴がありません。「動画を追加」から URL や過去の再生履歴を取り込めます。",
        ),
      )
    }
    list.replaceChildren(fragment)
  }
  async function load(offset = current.offset, scroll = false) {
    const token = ++version
    clearTimeout(timer)
    current.q = query.value.trim()
    const args = new URLSearchParams({ ...current, offset, limit: PAGE })
    const data = await readList("/api/library?" + args, () => load(offset, scroll))
    if (token !== version || signal.aborted) return
    if (!data) {
      previousData = ""
      pages.hidden = true
      count.textContent = ""
      list.replaceChildren(el("p.note", { role: "status" }, "再接続すると視聴履歴を表示します。"))
      return
    }
    if (offset && !data.items.length) return load(Math.max(0, offset - PAGE))
    current.offset = offset
    lastDraw = Date.now()
    const snapshot = JSON.stringify([data, current.order, current.q])
    if (previousData !== snapshot) {
      previousData = snapshot
      draw(data)
    }
    if (scroll) menu.scrollIntoView({ block: "start" })
  }
  function refresh() {
    if (
      document.hidden ||
      !list.isConnected ||
      document.querySelector(".modal,.dropdown-menu.show") ||
      list.contains(document.activeElement) ||
      Date.now() - lastDraw < 800
    )
      return
    load().catch((e) => {
      if (!signal.aborted) say(ytllErrorText(e), true)
    })
  }
  function hasQuery() {
    scenes.search.hidden = !query.value.trim()
  }
  function find(event) {
    ++version
    hasQuery()
    clearTimeout(timer)
    if (!event.isComposing)
      timer = setTimeout(
        () =>
          load(0).catch((e) => {
            if (!signal.aborted) say(ytllErrorText(e), true)
          }),
        220,
      )
  }
  query.addEventListener("input", find)
  order.onchange = () => {
    current.order = order.value
    load(0).catch((e) => say(ytllErrorText(e), true))
  }
  signal.addEventListener("abort", () => clearTimeout(timer), { once: true })
  window.addEventListener("focus", refresh, { signal })
  document.addEventListener("visibilitychange", refresh, { signal })
  hasQuery()
  list.append(el("p.note", { role: "status" }, "履歴を読み込んでいます…"))
  const filters = el("div.stack", { hidden: true },
    el("div.bar.library-search", {}, query, scenes.search, order),
    scenes.panel,
    el("div.bar.library-filters", {},
      el("label.bar", {}, "動画・音声の保存", storage),
      el("label.form-check", {}, missed, "聞き逃しありのみ")),
    el("div.bar.apart.library-menu", {}, menu, count))
  main.replaceChildren(
    el(
      "div.stack.tight",
      {},
      el(
        "div.bar.apart.section-heading",
        {},
        el("h1", {}, "視聴履歴"),
        el(
          "div.bar",
          {},
          el("a", { href: "#settings/history" }, "履歴に残す言語を選ぶ"),
          update,
          action("動画を追加", () => addVideos(() => load(0)), true),
        ),
      ),
      policy,
      stats,
    ),
    filters,
    list,
    pages,
  )
  await load()
}

function videoRow(video, removed, grouped) {
  const read = "#read/" + video.id + (current.q ? "?" + new URLSearchParams({ q: current.q }) : "")
  const from = resumeAt(video.last_pos, video.duration)
  const fact = (name, value) => [el("dt", {}, name), el("dd", {}, value)]
  const kind = SOURCES[video.source.split(":")[0]] || "字幕"
  const at = (grouped ? "" : dayName(video.last_at) + " ") + timeOf(video.last_at)
  const status = {
    waiting: "取得待ち", running: "取得中", failed: "再試行が必要", tab: "再生が必要", final: "作れません",
  }
  const watched = video.times
    ? video.watched_ms
      ? video.times + "回・" + clock(video.watched_ms)
      : video.times + "回"
    : "未視聴"
  const summary = [
    video.channel,
    video.viewing === "finished" ? "終盤まで" : video.viewing === "halfway" ? "途中まで" : "",
    at + (video.times ? " に視聴" : " に追加"),
    video.downloaded ? (video.audio_only ? "音声をPCに保存済み" : "動画をPCに保存済み") : "",
    video.pending ? "聞き逃し " + video.pending + "件" : "",
  ].filter(Boolean)
  return el(
    "li",
    {},
    thumbnail(video, video.last_pos),
    el(
      "div.stack.tight",
      {},
      el(
        "div",
        {},
        el(
          "h3",
          {},
          el(
            "a.name",
            { href: read, title: (video.title || video.id) + " の字幕を読む" },
            video.title || video.id,
          ),
        ),
        el("p.note", {}, summary.join("　"), video.drive_id
          ? link("https://drive.google.com/open?id=" + encodeURIComponent(video.drive_id), "　Google Drive で見る ↗")
          : null),
      ),
      el(
        "div.bar.video-actions",
        {},
        el(
          "a.btn.btn-outline-secondary.btn-sm.resume",
          { href: watch(video.id, from), target: "_blank", rel: "noreferrer" },
          from ? "YouTube で " + clock(from) + " から見る" : "YouTube で見る",
        ),
        el("a.btn.btn-outline-secondary.btn-sm", { href: "#practice/" + video.id }, "聞き取り"),
        el("a.btn.btn-outline-secondary.btn-sm", { href: read }, "字幕を読む"),
        recognitionButton(video),
        videoMenu(video, removed, true),
      ),
    ),
    el(
      "dl.facts",
      {},
      ...fact("視聴記録", video.times ? el("a", { href: "#visits/" + video.id }, watched) : watched),
      ...fact(
        "字幕",
        video.units ? kind + " " + quantity(video.units) + "区間" : status[video.job] || "なし",
      ),
      ...fact("翻訳", el("span", {}, video.translated ? quantity(video.translated) + "区間" : "なし",
        video.has_usage ? el("a", { href: "#visits/" + video.id }, "　使用率") : null)),
      ...fact("フレーズ", quantity(video.phrases) + "件"),
    ),
  )
}

// ---- one video ----------------------------------------------------------------------------------

export function recognitionButton(video, detail = false) {
  const label = (v) => v.fixed_lang || v.speaker_count ? "言語・話者数　" + YtllRecognition.summary(v) : "言語・話者数"
  const button = action(label(video), () => {
    const body = el("div")
    const close = modal("この動画の言語・話者数", [el("div.stack", {}, subject(video), body)])
    YtllRecognition.edit(body, video.id, api, async (_, result) => {
      close()
      await open()
      say(result)
    })
  }, false, true)
  if (detail) window.addEventListener("focus", async () => {
    if (!button.isConnected) return
    const current = await api("/api/videos/" + video.id + "/recognition").catch(() => null)
    if (current) button.textContent = label(current)
  }, onPage())
  return button
}

export function videoMenu(video, removed, small = false, hasCaptions = Boolean(video.units)) {
  const item = (label, work) =>
    el(
      "li",
      {},
      el(
        "button.dropdown-item",
        {
          type: "button",
          onclick: () => Promise.resolve(work()).catch((error) => say(ytllErrorText(error), true)),
        },
        label,
      ),
    )
  const rule = () => el("li", {}, el("hr.dropdown-divider"))
  return el(
    "div.dropdown",
    {},
    el(
      "button.btn.btn-outline-secondary.dropdown-toggle" + (small ? ".btn-sm" : ""),
      { type: "button", "data-bs-toggle": "dropdown", "aria-expanded": "false" },
      "保存・管理",
    ),
    el(
      "ul.dropdown-menu",
      {},
      hasCaptions ? item("字幕をファイルに保存…", () => saveSubtitles(video)) : null,
      item("字幕付きの動画を作る…", () => makeVideo(video)),
      rule(),
      item("最後まで字幕と訳を作る", async () => {
        await api(`/api/videos/${video.id}/complete`, {})
        say("続きの字幕と訳を作っています。終わるまでサーバーを動かしておいてください。")
      }),
      hasCaptions ? item("字幕からフレーズ候補を自動追加", async () => {
        say("全文からフレーズを選んでいます。終わるとここに表示します。", false, true)
        const { added } = await api(`/api/videos/${video.id}/phrases`, {})
        say(
          added
            ? `候補を ${added} 件追加しました。「フレーズ」で学習するものを選んでください。`
            : "新しい候補はありませんでした。",
        )
      }) : null,
      item("YouTube の字幕を取り直す", async () => {
        await api(`/api/videos/${video.id}/refresh`, {})
        say("新しい字幕が取れたら差し替えます。今の字幕はそれまで残します。")
      }),
      rule(),
      item("履歴から消す…", () => removeVideo(video, removed)),
    ),
  )
}

const subject = (video) => el("p.note", {}, video.title || video.id)

async function saveSubtitles(video) {
  const target = await destination("subtitle")
  const lines = choice(
    "内容",
    "lines",
    [
      ["both", "原文と訳"],
      ["source", "原文だけ"],
      ["target", "訳だけ"],
    ],
    "both",
  )
  const format = choice(
    "形式",
    "format",
    [
      ["srt", "SRT", "ほとんどの動画プレーヤーで使えます"],
      ["vtt", "VTT", "ブラウザの動画で使えます"],
      ["txt", "TXT", "時刻のない文章として読めます"],
    ],
    "srt",
  )
  const close = modal(
    "字幕をファイルに保存",
    [subject(video), target.node, lines, format],
    action(
      "保存する",
      async () => {
        const folder = await target.apply()
        const file = await api(`/api/videos/${video.id}/text?format=${format.value()}&lines=${lines.value()}`, { folder })
        close()
        say(`字幕を保存しました。　${file.path}`)
      },
      true,
    ),
  )
}

async function makeVideo(video) {
  const target = await destination("video")
  const quality = choice(
    "画質",
    "quality",
    [
      ["480", "480p"],
      ["720", "720p"],
      ["1080", "1080p"],
    ],
    "720",
  )
  const burn = choice(
    "字幕の入れ方",
    "burn",
    [
      ["", "あとから切り替えられる (MKV)", "字幕とコメントを、プレーヤーで表示したり消したりできます"],
      ["1", "映像に書き込む (MP4)", "どの端末でも字幕が出ます。作成に時間がかかります"],
    ],
    "",
  )
  const from = el("input.form-control", { value: "0:00", "aria-label": "始まりの時刻" })
  const to = el("input.form-control", { value: clock(Math.min(video.duration || 60, 60) * 1000), "aria-label": "終わりの時刻" })
  const times = el("div.range", { hidden: true }, from, "から", to, "まで")
  const range = choice(
    "範囲",
    "range",
    [
      ["", "動画の全部"],
      ["1", "一部だけ"],
    ],
    "",
    (value) => {
      times.hidden = !value
      if (value) from.focus()
    },
  )
  range.append(times)
  const comments = el("input.form-check-input", { type: "checkbox", id: "with-comments", checked: true })
  const close = modal(
    "字幕付きの動画を作る",
    [
      subject(video),
      target.node,
      range,
      burn,
      quality,
      el(
        "div.form-check",
        {},
        comments,
        el("label.form-check-label", { htmlFor: "with-comments" }, "コメントを画面に流す"),
      ),
    ],
    action(
      "動画を作る",
      async () => {
        let start = 0,
          end = 0
        if (range.value()) {
          start = parseTime(from.value || "0")
          end = parseTime(to.value)
          if (end <= start) throw new Error("終わりの時刻は、始まりより後にしてください。")
        }
        await api(`/api/videos/${video.id}/export`, {
          folder: await target.apply(),
          drive: target.drive,
          days: target.days,
          comments: comments.checked,
          burn: !!burn.value(),
          quality: quality.value(),
          start,
          end,
        })
        close()
        location.hash = "exports"
      },
      true,
    ),
  )
}

function removeVideo(video, removed) {
  const close = modal(
    "履歴から消しますか？",
    [
      el("p", {}, video.title || video.id),
      el("p", {}, "視聴の記録とアプリ内の字幕を削除します。元に戻せません。書き出した字幕、PCとDriveの動画、フレーズは残ります。この動画の転送待ちと自動削除の予定も取り消します。"),
    ],
    action(
      "履歴から消す",
      async () => {
        await api(`/api/videos/${video.id}/remove`, {})
        close()
        say("履歴から消しました。")
        removed()
      },
      true,
    ),
  )
}

function parseTime(text) {
  const parts = text.trim().split(":").map(Number)
  if (!text.trim() || parts.length > 3 || parts.some((n) => !Number.isFinite(n) || n < 0))
    throw new Error("時刻は 12:30 や 1:05:00 のように入れてください。")
  return parts.reduce((sum, n) => sum * 60 + n, 0) * 1000
}

// ---- adding -------------------------------------------------------------------------------------

function addVideos(refresh) {
  const url = el("input.form-control", {
    type: "url",
    id: "video-url",
    placeholder: "https://www.youtube.com/watch?v=…",
  })
  const one = el(
    "div.stack.tight",
    {},
    el("label", { htmlFor: "video-url" }, "YouTube の URL"),
    url,
    el("p.note", {}, "字幕を取得して、練習できるようにします。動画ファイルは保存しません。"),
    action(
      "追加する",
      async () => {
        const { id } = await api("/api/library", { url: url.value.trim() })
        close()
        location.hash = "practice/" + id
      },
      true,
    ),
  )

  const file = el("input", { hidden: true, type: "file", id: "takeout", accept: ".json,application/json" })
  const filename = el("span", { role: "status" }, "未選択")
  file.onchange = () => { filename.textContent = file.files[0]?.name || "未選択" }
  const captions = el("input.form-check-input", { type: "checkbox", id: "takeout-captions", checked: true })
  const status = el("p.note", { role: "status" })
  const many = el(
    "div.stack.tight",
    { hidden: true },
    el("label", { htmlFor: "takeout" }, "Google Takeout の再生履歴 (JSON)"),
    el("div.bar", {}, action("JSONファイルを選ぶ", () => file.click()), file, filename),
    el("p.note", {}, "動画と視聴した日時をこの PC に登録します。"),
    el(
      "div.form-check",
      {},
      captions,
      el(
        "label.form-check-label",
        { htmlFor: "takeout-captions" },
        "すべての動画の字幕も取得する",
        el("span.note", {}, "　本数が多いと時間がかかります。「作成状況」で一時停止できます。"),
      ),
    ),
    action("取り込む", () => importTakeout(file, captions.checked, status, refresh), true),
    status,
  )

  const close = modal("動画を追加", [
    switcher(
      "追加の方法",
      [
        ["one", "URL から"],
        ["many", "過去の再生履歴から"],
      ],
      "one",
      (key) => {
        say("")
        one.hidden = key !== "one"
        many.hidden = key !== "many"
      },
    ),
    one,
    many,
  ])
  url.focus()
}

async function importTakeout(file, captions, status, refresh) {
  if (!file.files[0]) throw new Error("再生履歴の JSON ファイルを選んでください。")
  let items
  try {
    items = JSON.parse(await file.files[0].text())
  } catch {
    throw new Error("JSON を読み取れません。展開した再生履歴ファイルを選んでください。")
  }
  if (!Array.isArray(items)) throw new Error("再生履歴のファイルを選んでください。")
  const sum = { added: 0, duplicates: 0, skipped: 0, queued: 0 }
  const line = () =>
    `${sum.added}件追加、${sum.duplicates}件は登録済み、${sum.skipped}件は対象外` +
    (captions ? `、${sum.queued}本の字幕を予約` : "")
  for (let start = 0; start < items.length; start += 100) {
    // Only video identifiers, dates and display names are needed by the local library.
    const entries = items.slice(start, start + 100).map((item) => ({
      title: String(item?.title || "").slice(0, 320),
      titleUrl: String(item?.titleUrl || "").slice(0, 500),
      time: String(item?.time || "").slice(0, 40),
      subtitles: [{ name: String(item?.subtitles?.[0]?.name || "").slice(0, 200) }],
    }))
    const result = await api("/api/history/import", { entries, captions })
    for (const key of Object.keys(sum)) sum[key] += result[key] || 0
    status.textContent = line()
  }
  status.textContent = `取り込みました。${line()}`
  await refresh()
}
