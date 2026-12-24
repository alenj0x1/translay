// Captures the audio playing in the video, mixes it to mono and downsamples it to 16 kHz.
// Sends Int16 blocks of `chunk` samples (100 ms by default) to the main thread.
class Capture extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const o = options.processorOptions || {};
    this.ratio = sampleRate / (o.target || 16000);
    this.out = new Int16Array(o.chunk || 1600);
    this.n = 0;
    this.acc = 0;
    this.sum = 0;
    this.cnt = 0;
  }

  process(inputs) {
    const ch = inputs[0];
    if (!ch || ch.length === 0) return true;
    const L = ch[0];
    const R = ch[1] || L;
    for (let i = 0; i < L.length; i++) {
      // box filter + decimation: enough for voice at 16 kHz
      this.sum += (L[i] + R[i]) * 0.5;
      this.cnt++;
      this.acc += 1;
      if (this.acc >= this.ratio) {
        this.acc -= this.ratio;
        const v = Math.max(-1, Math.min(1, this.sum / this.cnt));
        this.sum = 0;
        this.cnt = 0;
        this.out[this.n++] = v * 32767;
        if (this.n === this.out.length) {
          this.port.postMessage(this.out.slice(0));
          this.n = 0;
        }
      }
    }
    return true;
  }
}

registerProcessor("capture", Capture);
