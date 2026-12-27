// Hands the raw samples to the recorder in pieces of about 50 ms.
class Tap extends AudioWorkletProcessor {
  constructor() {
    super()
    this.buffer = new Float32Array(800)
    this.used = 0
  }
  process(inputs) {
    const channels = inputs[0]
    if (!channels.length) return true
    for (let i = 0; i < channels[0].length; i++) {
      let sum = 0
      for (const channel of channels) sum += channel[i]
      this.buffer[this.used++] = sum / channels.length
      if (this.used === this.buffer.length) {
        this.port.postMessage(this.buffer.slice())
        this.used = 0
      }
    }
    return true
  }
}
registerProcessor("tap", Tap)
