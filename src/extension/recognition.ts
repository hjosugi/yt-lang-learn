// Edit src/extension/recognition.ts, then run npm run build.
"use strict"

interface RecognitionSummary {
  rev: number
  lang: string
  fixed_lang: string
  speaker_count: number
}

interface VideoRecognition extends RecognitionSummary {
  automatic_lang: string
  live: string
  source: string
  languages: string[]
  limit: number
  voices: boolean
  asr: boolean
  rebuilding: boolean
}

type RecognitionPatch = Partial<Pick<RecognitionSummary, "fixed_lang" | "speaker_count">>
type RecognitionPath = `/api/videos/${string}/recognition`
type RecognitionApi = (path: RecognitionPath, patch?: RecognitionPatch) => Promise<VideoRecognition>
type RecognitionOption = [value: string, label: string]

// Same controls for a playing tab and a video reopened from history.
const YtllRecognition = (() => {
  const languages = new Intl.DisplayNames("ja", { type: "language" })
  const language = (code: string) => code && /^[a-z]{2,3}$/i.test(code.split("-")[0]) ? languages.of(code.split("-")[0]) ?? code : ""
  const summary = (video?: Partial<RecognitionSummary>) => [
    video?.fixed_lang ? language(video.fixed_lang) + "に固定" : (video?.lang ? language(video.lang) + "（自動）" : "自動判定"),
    video?.speaker_count ? video.speaker_count + "人" : "",
  ].filter(Boolean).join("・")

  function select(label: string, options: RecognitionOption[]) {
    const field = document.createElement("label")
    const control = document.createElement("select")
    field.className = "stack"
    control.className = "form-select"
    for (const [value, text] of options) control.add(new Option(text, value))
    control.setAttribute("aria-label", label)
    field.append(label, control)
    return { field, control }
  }

  async function edit(
    box: HTMLElement,
    id: string,
    api: RecognitionApi,
    saved: (video: VideoRecognition, result: string) => void,
  ): Promise<void> {
    const path: RecognitionPath = `/api/videos/${id}/recognition`
    const area = document.createElement("div")
    area.className = "stack tight"
    box.dataset.dirty = "false"
    box.replaceChildren(area)
    const note = document.createElement("p")
    note.className = "note"
    note.setAttribute("role", "status")
    note.textContent = "読み込み中…"
    const apply = document.createElement("button")
    apply.type = "button"
    apply.className = "btn btn-primary"
    area.append(note)
    let video: VideoRecognition
    try {
      video = await api(path)
    } catch (error) {
      note.textContent = error instanceof Error ? error.message : String(error)
      apply.textContent = "もう一度読み込む"
      apply.onclick = () => edit(box, id, api, saved)
      area.append(apply)
      return
    }
    if (!box.contains(area)) return
    const { field: lang, control: spoken } = select("話している言語", [
      ["", "自動判定"],
      ...video.languages.map((code): RecognitionOption => [code, language(code)]),
    ])
    const { field: count, control: people } = select("話者数", [
      ["0", "自動判定"],
      ...Array.from({ length: video.limit }, (_, i): RecognitionOption => [String(i + 1), (i + 1) + "人"]),
    ])
    const fields = document.createElement("div")
    fields.className = "recognition-fields"
    fields.append(lang, count)
    const changes = (): RecognitionPatch => ({
      ...(spoken.value === video.fixed_lang ? {} : { fixed_lang: spoken.value }),
      ...(Number(people.value) === video.speaker_count ? {} : { speaker_count: Number(people.value) }),
    })
    function reset() {
      spoken.value = video.fixed_lang
      people.value = String(video.speaker_count)
      update()
    }
    function update() {
      const pending = changes()
      const live = ["is_live", "is_upcoming", "post_live"].includes(video.live)
      const switching = "fixed_lang" in pending && (spoken.value || video.automatic_lang) !== video.lang
      const notes = []
      if (!spoken.value && video.automatic_lang && !("fixed_lang" in pending && live)) {
        notes.push("自動判定は" + language(video.automatic_lang) + "です。")
      }
      if ("fixed_lang" in pending && live) notes.push("次の音声から適用します。これまでの字幕は残ります。")
      else if (switching) {
        notes.push("今の字幕と訳はいったん非表示になります。元の言語に戻すと再び読めます。")
        if (!video.asr) notes.push("音声認識はオフです。YouTube にある字幕だけを使います。")
      }
      if (people.value === "1") notes.push("1人のときは話者名を表示しません。")
      else if (Number(people.value)) notes.push("似た声をまとめます。自動に戻すと元の名前も戻ります。")
      if (!video.voices) notes.push("設定で話者の聞き分けがオフです。新しい声は判定しません。")
      note.textContent = notes.join(" ")
      apply.textContent = "この動画に適用"
      apply.disabled = !Object.keys(pending).length
      box.dataset.dirty = String(!apply.disabled)
    }
    fields.onchange = update
    reset()
    const actions = document.createElement("div")
    actions.className = "bar"
    actions.append(apply)
    area.replaceChildren(fields, note, actions)
    apply.onclick = async () => {
      const patch = changes()
      if (!Object.keys(patch).length) return
      apply.disabled = spoken.disabled = people.disabled = true
      note.textContent = "保存中…"
      try {
        video = await api(path, patch)
        if (!box.contains(area)) return
        reset()
        const result = video.rebuilding ? "保存しました。字幕の取得を開始します。" : "この動画に適用しました。"
        note.textContent = result + note.textContent
        saved(video, result)
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error)
        note.textContent = message.includes("自動で再確認")
          ? "接続できません。復旧後に「この動画に適用」をもう一度押してください。"
          : message + " 保存を確認できませんでした。もう一度「この動画に適用」を押してください。"
        apply.disabled = false
      } finally {
        spoken.disabled = people.disabled = false
      }
    }
  }
  return { edit, summary }
})()
