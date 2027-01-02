// Edit src/extension/errors.ts, then run npm run build.
"use strict"

// The browser and Chrome describe failures in English. The viewer reads what to do instead.
const YTLL_ERRORS: [RegExp, string][] = [
  [/context invalidated/i, "拡張機能が更新されました。このページを再読み込みしてください。"],
  [/could not establish connection|receiving end does not exist|(?:port|channel) closed|no tab with id/i,
    "拡張機能とページの接続が切れました。ページを再読み込みしてください。"],
  [/has not been invoked|activeTab/i,
    "このタブの音声を取り込めません。YouTube の動画のタブで、yt-lang-learn のアイコンを押し直してください。"],
  [/tab with an active stream/i, "このタブの音声は別の取り込みが使っています。ページを再読み込みしてください。"],
  [/pages? cannot be captured|cannot capture/i,
    "このページの音声は取り込めません。YouTube の動画のタブで開始してください。"],
  [/single offscreen document/i, "取り込みの準備中です。少し待ってから、もう一度押してください。"],
  [/NotAllowedError|user didn't interact|permission denied/i,
    "ブラウザーが許可しませんでした。画面のボタンを押して、もう一度試してください。"],
  [/NotSupportedError|no supported source|EncodingError|unable to decode/i, "この音声や動画は再生できません。"],
  [/QuotaExceeded|quota.{0,20}exceeded|QUOTA_BYTES/i,
    "ブラウザーの保存容量が足りません。不要なサイトのデータを消してください。"],
  [/failed to fetch|NetworkError|load failed/i,
    "このPCの字幕サーバーに接続できません。このPCを再起動すると自動で起動します。"],
  [/TimeoutError|AbortError|timed out/i, "サーバーの応答がありません。少し待ってから、もう一度試してください。"],
]

/** What to show for a caught error. Our own Japanese sentences pass unchanged. */
function ytllErrorText(error: unknown): string {
  const message = error instanceof Error ? error.message : String(error ?? "")
  if (/[\u3040-\u30ff\u4e00-\u9fff]/.test(message)) return message
  const raw = error instanceof Error || (error && typeof error === "object" && "name" in error)
    ? `${(error as Error).name}: ${message}` : message
  console.warn("yt-lang-learn:", raw)
  return YTLL_ERRORS.find(([pattern]) => pattern.test(raw))?.[1] ??
    "処理の途中で問題が起きました。ページを再読み込みして、もう一度試してください。"
}

declare const module: { exports: unknown } | undefined
if (typeof module !== "undefined") module.exports = { ytllErrorText }
