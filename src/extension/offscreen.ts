// Edit src/extension/offscreen.ts, then run npm run build.
"use strict"
// Records the sound of one tab, cuts it at pauses in speech and sends it to the local server.
// The page tells us what the player shows, so every piece knows its time in the video.

const SERVER = "http://127.0.0.1:4820"
const RATE = 16000
const MIN_SECONDS = 2.4 // shorter pieces give the recogniser too little context
const MAX_SECONDS = 4
const QUIET = 0.006
const QUIET_SECONDS = 0.35

interface Playback {
  t: number
  wall: number
  rate: number
  playing: boolean
}

interface AudioPiece {
  start: number
  rate: number
  blocks: Float32Array[]
  samples: number
  peak: number
  quiet: number
}

type CaptureStart = { type: "start", videoId: string, tabId: number, streamId: string, session: string }
type RecorderMessage = { to: "recorder" } & (
  | CaptureStart
  | { type: "player", videoId: string, player: Playback | null }
  | { type: "status" | "finish" }
)

let recording: {
  stream: MediaStream
  speaker: AudioContext
  context: AudioContext
  tap: AudioWorkletNode
} | null = null
let listeningSince = 0
let lastHeard = 0
let sendFailed = false
let lastSent = 0
let session = ""
let videoId: string | null = null
let tabId: number | null = null
let player: Playback | null = null
let piece: AudioPiece | null = null

function videoTime(player: Playback, wall: number) {
  return player.t + (wall - player.wall) * player.rate
}

function send() {
  const done = piece
  piece = null
  if (!videoId || !done || done.samples < RATE || done.peak < QUIET) return
  const pcm = new Int16Array(done.samples)
  let at = 0
  for (const block of done.blocks) {
    for (const sample of block) pcm[at++] = Math.max(-1, Math.min(1, sample)) * 32767
  }
  const query = `start=${Math.max(0, Math.round(done.start))}&rate=${done.rate}`
  // Create this once per piece, never once per network attempt.
  const delivery = crypto.randomUUID()
  return deliver(videoId, query + "&delivery=" + delivery + (session ? "&session=" + session : ""), pcm)
}

// A short server interruption should not lose the utterance. Retries keep
// the original video and time, and never save tab audio to disk.
async function deliver(id: string, query: string, pcm: Int16Array<ArrayBuffer>) {
  for (const delay of [0, 500, 1500, 3000]) {
    if (delay) {
      await new Promise(resolve => setTimeout(resolve, delay))
      if (!recording || videoId !== id) return
    }
    try {
      const response = await fetch(`${SERVER}/api/videos/${id}/audio?${query}`, {
        method: "POST",
        signal: AbortSignal.timeout(5000),
        headers: { "X-YTLL": "1", "Content-Type": "application/octet-stream" },
        body: pcm,
      })
      sendFailed = !response.ok
      if (response.ok) lastSent = Date.now()
      if (response.status < 500) return
    } catch {
      sendFailed = true
    }
  }
}

function onBlock(block: Float32Array) {
  const wall = Date.now()
  // Nothing to place in time: paused, an advertisement, or the page stopped reporting.
  if (!player?.playing || wall - player.wall > 5000) {
    listeningSince = 0
    return send()
  }
  if (!listeningSince) listeningSince = wall
  const blockMs = (block.length / RATE) * 1000
  const start = videoTime(player, wall - blockMs)
  if (piece) {
    const expected = piece.start + (piece.samples / RATE) * 1000 * piece.rate
    if (piece.rate !== player.rate || Math.abs(expected - start) > 1200) send() // sought
  }
  piece ??= { start, rate: player.rate, blocks: [], samples: 0, quiet: 0, peak: 0 }
  let energy = 0
  for (const sample of block) energy += sample * sample
  const level = Math.sqrt(energy / block.length)
  piece.blocks.push(block)
  piece.samples += block.length
  piece.peak = Math.max(piece.peak, level)
  if (level >= QUIET) lastHeard = wall
  piece.quiet = level < QUIET ? piece.quiet + block.length / RATE : 0
  const seconds = piece.samples / RATE
  if (seconds >= MAX_SECONDS || (seconds >= MIN_SECONDS && piece.quiet >= QUIET_SECONDS)) send()
}

async function start(message: CaptureStart) {
  session = message.session
  videoId = message.videoId
  tabId = message.tabId
  // Chrome's tab capture constraint extends the standard getUserMedia options.
  const audio: MediaTrackConstraints & { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: string } } = {
    mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: message.streamId },
  }
  const stream = await navigator.mediaDevices.getUserMedia({ audio })
  // Capturing mutes the tab, so play it back at its own quality.
  const speaker = new AudioContext()
  speaker.createMediaStreamSource(stream).connect(speaker.destination)
  const context = new AudioContext({ sampleRate: RATE })
  await context.audioWorklet.addModule("recorder-worklet.js")
  const tap = new AudioWorkletNode(context, "tap", { numberOfOutputs: 0 })
  tap.port.onmessage = (event: MessageEvent<Float32Array>) => onBlock(event.data)
  context.createMediaStreamSource(stream).connect(tap)
  recording = { stream, speaker, context, tap }
  stream.getAudioTracks()[0].onended = () =>
    chrome.runtime.sendMessage({ to: "worker", type: "capture-stop", videoId, tabId })
  resumeAudio()
}

function resumeAudio() {
  if (!recording) return
  for (const audio of [recording.context, recording.speaker]) {
    if (["suspended", "interrupted"].includes(audio.state)) audio.resume().catch(() => {})
  }
}

chrome.runtime.onMessage.addListener((message: RecorderMessage, sender, reply) => {
  if (message.to === "recorder" && message.type === "status") {
    const now = Date.now()
    let problem = sendFailed
    let status = "再生を待っています"
    if (sendFailed) status = "音声を送れません。このPCの字幕サーバーが動いているか確認してください。"
    else if (player?.playing && now - player.wall <= 5000) {
      if (!listeningSince) status = "タブの音声を準備中です"
      else if (now - Math.max(listeningSince, lastHeard) > 5000) {
        problem = true
        status = "音声が届いていません。動画のミュートや音量を確認してください。"
      } else if (lastSent >= listeningSince) status = session ? "音声を処理中です" : "このPCで音声を認識中です"
      else status = "音声を取り込み中です"
    }
    reply({ status, problem })
    return false
  }
  if (message.to === "recorder" && message.type === "finish") {
    player = null
    recording = null
    session = ""
    Promise.resolve(send()).then(
      () => reply({ value: true }),
      () => reply({ value: false }),
    )
    return true
  }
  if (message.to === "recorder" && message.type === "start") {
    start(message).then(
      () => reply({ value: true }),
      () => reply({ error: "音声を取り込めません。音声は送信していません。動画のタブを開き直してください。" }),
    )
    return true
  }
  if (message.to === "recorder" && message.type === "player" && sender.tab?.id === tabId) {
    player = message.videoId === videoId ? message.player : null
    if (player?.playing) resumeAudio()
  }
  return false
})
