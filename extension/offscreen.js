"use strict"
// Records the sound of one tab, cuts it at pauses in speech and sends it to the local server.
// The page tells us what the player shows, so every piece knows its time in the video.

const SERVER = "http://127.0.0.1:4820"
const RATE = 16000
const MIN_SECONDS = 4 // shorter pieces give the recogniser too little context
const MAX_SECONDS = 12
const QUIET = 0.006
const QUIET_SECONDS = 0.35

let videoId = null
let tabId = null
let player = null // {t: ms in the video, wall, rate, playing}
let piece = null // {start: ms in the video, rate, blocks, samples, quiet}

function videoTime(wall) {
  return player.t + (wall - player.wall) * player.rate
}

function send() {
  const done = piece
  piece = null
  if (!done || done.samples < RATE || done.peak < QUIET) return
  const pcm = new Int16Array(done.samples)
  let at = 0
  for (const block of done.blocks) {
    for (const sample of block) pcm[at++] = Math.max(-1, Math.min(1, sample)) * 32767
  }
  const query = `start=${Math.max(0, Math.round(done.start))}&rate=${done.rate}`
  fetch(`${SERVER}/api/videos/${videoId}/audio?${query}`, {
    method: "POST",
    headers: { "X-YTLL": "1", "Content-Type": "application/octet-stream" },
    body: pcm,
  }).catch(() => {}) // the popup and the page already say when the server is away
}

function onBlock(block) {
  const wall = Date.now()
  // Nothing to place in time: paused, an advertisement, or the page stopped reporting.
  if (!player?.playing || wall - player.wall > 5000) return send()
  const blockMs = (block.length / RATE) * 1000
  const start = videoTime(wall - blockMs)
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
  piece.quiet = level < QUIET ? piece.quiet + block.length / RATE : 0
  const seconds = piece.samples / RATE
  if (seconds >= MAX_SECONDS || (seconds >= MIN_SECONDS && piece.quiet >= QUIET_SECONDS)) send()
}

async function start(message) {
  videoId = message.videoId
  tabId = message.tabId
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { mandatory: { chromeMediaSource: "tab", chromeMediaSourceId: message.streamId } },
  })
  // Capturing mutes the tab, so play it back at its own quality.
  const speaker = new AudioContext()
  speaker.createMediaStreamSource(stream).connect(speaker.destination)
  const context = new AudioContext({ sampleRate: RATE })
  await context.audioWorklet.addModule("recorder-worklet.js")
  const tap = new AudioWorkletNode(context, "tap", { numberOfOutputs: 0 })
  tap.port.onmessage = event => onBlock(event.data)
  context.createMediaStreamSource(stream).connect(tap)
  stream.getAudioTracks()[0].onended = () => chrome.runtime.sendMessage({ to: "worker", type: "capture-stop" })
}

chrome.runtime.onMessage.addListener((message, sender, reply) => {
  if (message.to === "recorder" && message.type === "start") {
    start(message).then(
      () => reply({ value: true }),
      error => reply({ error: `音声を取り込めません: ${error.message}` }),
    )
    return true
  }
  if (message.to === "recorder" && message.type === "player" && sender.tab?.id === tabId) {
    if (message.videoId !== videoId) {
      send() // the next video in the same tab
      videoId = message.videoId
    }
    player = message.player
  }
  return false
})
