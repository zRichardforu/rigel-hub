// Browser microphone capture and bounded PCM16 WAV normalization helper.

const MAX_RECORDING_S = 120;

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || Number.isNaN(Number(seconds))) return "";
  const s = Math.max(0, Math.round(Number(seconds)));
  const m = Math.floor(s / 60);
  const rem = String(s % 60).padStart(2, "0");
  return `${m}:${rem}`;
}

function encodeWavFromAudioBuffer(buffer, targetRate = 16000) {
  const numCh = buffer.numberOfChannels || 1;
  const srcRate = buffer.sampleRate || targetRate;
  const srcLen = buffer.length;
  // Mix down to mono
  const mono = new Float32Array(srcLen);
  for (let ch = 0; ch < numCh; ch++) {
    const chData = buffer.getChannelData(ch);
    for (let i = 0; i < srcLen; i++) mono[i] += chData[i] / numCh;
  }

  // Linear resample to 16 kHz mono for compact WAV compatible with Gemma 4 & miniaudio
  const ratio = srcRate / targetRate;
  const outLen = Math.max(1, Math.round(srcLen / ratio));
  const pcm = new Int16Array(outLen);
  for (let i = 0; i < outLen; i++) {
    const pos = i * ratio;
    const i0 = Math.min(srcLen - 1, Math.floor(pos));
    const i1 = Math.min(srcLen - 1, i0 + 1);
    const frac = pos - i0;
    const sample = Math.max(-1, Math.min(1, mono[i0] * (1 - frac) + mono[i1] * frac));
    pcm[i] = sample < 0 ? sample * 0x8000 : sample * 0x7fff;
  }

  const byteLen = 44 + pcm.length * 2;
  const ab = new ArrayBuffer(byteLen);
  const view = new DataView(ab);
  const writeStr = (off, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
  };
  writeStr(0, "RIFF");
  view.setUint32(4, byteLen - 8, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // Mono
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, pcm.length * 2, true);
  let off = 44;
  for (let i = 0; i < pcm.length; i++, off += 2) view.setInt16(off, pcm[i], true);
  return new Blob([ab], { type: "audio/wav" });
}

export async function normalizeRecordedBlob(blob) {
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (AudioCtx) {
    let ctx = null;
    try {
      ctx = new AudioCtx();
      const arr = await blob.arrayBuffer();
      const audioBuf = await ctx.decodeAudioData(arr);
      const wavBlob = encodeWavFromAudioBuffer(audioBuf, 16000);
      return { blob: wavBlob, filename: `voice_${Date.now()}.wav`, durationS: audioBuf.duration };
    } catch {
      // Fallback to raw recorded container (backend GStreamer decodes WebM/OGG cleanly)
    } finally {
      if (ctx) await ctx.close().catch(() => {});
    }
  }
  const ext = (blob.type || "").includes("ogg") ? ".ogg" : ".webm";
  return { blob, filename: `voice_${Date.now()}${ext}`, durationS: null };
}

export function createMicSession({ onTick, onFinish, onCancel, onError }) {
  let mediaRecorder = null;
  let stream = null;
  let chunks = [];
  let timerId = null;
  let startMs = 0;
  let cancelled = false;

  const cleanup = () => {
    if (timerId) { clearInterval(timerId); timerId = null; }
    if (stream) {
      for (const tr of stream.getTracks()) {
        try { tr.stop(); } catch {}
      }
      stream = null;
    }
    mediaRecorder = null;
  };

  return {
    async start() {
      if (!window.isSecureContext) {
        throw new Error("Microphone capture requires HTTPS on LAN URLs (see Audio docs) — attach audio files instead.");
      }
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
        throw new Error("Audio recording API unavailable in this browser — attach an audio file instead.");
      }
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mimePrefs = ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "audio/ogg"];
      const chosenMime = mimePrefs.find((m) => MediaRecorder.isTypeSupported?.(m)) || "";
      mediaRecorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
      chunks = [];
      cancelled = false;
      startMs = Date.now();

      mediaRecorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunks.push(ev.data);
      };
      mediaRecorder.onstop = async () => {
        const elapsedS = (Date.now() - startMs) / 1000;
        const rawBlob = new Blob(chunks, { type: mediaRecorder?.mimeType || "audio/webm" });
        cleanup();
        if (cancelled) {
          onCancel?.();
          return;
        }
        try {
          const norm = await normalizeRecordedBlob(rawBlob);
          onFinish?.({ ...norm, durationS: norm.durationS ?? elapsedS });
        } catch (err) {
          onError?.(err);
        }
      };

      mediaRecorder.start(250);
      onTick?.(0);
      timerId = setInterval(() => {
        const s = (Date.now() - startMs) / 1000;
        onTick?.(s);
        if (s >= MAX_RECORDING_S && mediaRecorder && mediaRecorder.state === "recording") {
          mediaRecorder.stop();
        }
      }, 250);
    },
    stop() {
      if (mediaRecorder && mediaRecorder.state === "recording") mediaRecorder.stop();
      else cleanup();
    },
    cancel() {
      cancelled = true;
      if (mediaRecorder && mediaRecorder.state === "recording") mediaRecorder.stop();
      else { cleanup(); onCancel?.(); }
    },
  };
}
