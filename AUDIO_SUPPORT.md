# Multimodal Audio Support

Rigel AI Hub supports native audio attachment upload, in-browser voice recording, transparent container transcoding, and multimodal inference when the active model pairs with an audio-capable projector.

## 1. Model & Engine Capability Detection

- **Projector GGUF inspection (`backend/models/gguf_meta.py`)**: Reads `clip.has_audio_encoder` (`True` on `gemma4-e4b-mmproj-f16.gguf`) and `clip.audio.projector_type` (`"gemma4a"`), setting `audio_supported = True` on matching models (`Everyday` / `gemma4-e4b-Q4_K_M.gguf`).
- **Engine `/props` verification**: When loaded, `InferenceManager` attaches `--mmproj` (`gemma4-e4b-mmproj-f16.gguf`) to `llama-server`, whose native `mtmd` Gemma 4 audio conformer encoder (`tools/mtmd/models/gemma4a.cpp`) exposes `miniaudio` decoding for `/v1/chat/completions` `input_audio` parts (`wav`, `mp3`, `flac`).
- **UI capability gating (`frontend/js/app.js`)**:
  - The `#mic-btn` voice recorder control displays only when the active model reports `audio_supported === true`.
  - Uploading audio while another model (`Coding`, `Think Mini`, `Balanced`, `Instant`) is selected prompts the user clearly before submission rather than silently dropping the clip.

## 2. Audio Upload Validation & Normalization (`backend/audio/media.py`, `backend/security/uploads.py`)

Uploads via `POST /api/conversations/{cid}/attachments` enforce strict magic-byte verification (rejecting disguised executables/non-audio files), `<= 16 MB` size caps, and bounded `<= 300 s` duration:
- **Native pass-through (`audio/wav`, `audio/mpeg`, `audio/flac`)**: Validated via file signatures (`RIFF...WAVE`, `ID3`/MP3 sync, `fLaC`); WAV duration, sample rate, and channel count are extracted cleanly using Python stdlib `wave`.
- **Browser & mobile containers (`audio/ogg`, `audio/webm`, `audio/mp4` / `.m4a`)**: Automatically decoded and resampled via bounded GStreamer pipeline (`gst-launch-1.0 decodebin ! audioconvert ! audioresample ! audio/x-raw,format=S16LE,channels=1,rate=16000 ! wavenc`) to compact `16 kHz` mono PCM16 WAV so both `<audio controls>` playback and `llama-server` `miniaudio` decode reliably without external network calls.
- **SQLite persistence (`backend/database/migrations.py` v4)**: Rebuilt `attachments` table supports `kind IN ('image', 'document', 'audio')` alongside JSON `meta` (`duration_s`, `sample_rate`, `channels`).
- **Optional-text prompts**: Users can submit audio attachments with empty text; `chat_stream.py` supplies an internal audio instruction automatically without requiring typed text in the composer.

## 3. Browser Microphone Recording & LAN HTTPS Setup

Modern mobile and desktop browsers restrict `navigator.mediaDevices.getUserMedia()` to **secure contexts**:
- **`http://localhost` / `http://127.0.0.1`**: Secure by browser standard — microphone button and WebAudio WAV normalization (`frontend/js/audio.js`, resampling to `16 kHz` mono PCM16 WAV with bounded 120s auto-stop) work directly.
- **`http://10.77.0.1:8000` (plain HTTP over LAN Wi-Fi)**: Mobile browsers block `getUserMedia()` over non-localhost HTTP; Rigel Hub shows a clear status explanation and recommends attaching an existing audio file or enabling optional private-LAN HTTPS.
- **Optional private-LAN HTTPS (`scripts/generate_lan_cert.sh`, `start.sh`)**:
  ```bash
  ./start.sh --init-https          # Creates data/certs/rigel-local-ca.crt & SAN cert for 10.77.0.1 / rigel.local
  ./start.sh --private-lan --https # Serves Rigel Hub over HTTPS (optional, LAN-only)
  ```
  - Installing `data/certs/rigel-local-ca.crt` as a trusted user/CA certificate on the client phone enables full HTTPS lock and native browser microphone recording over the private `10.77.0.1` hotspot without opening external WAN ports.

## 4. Verified Audio Behaviour

- **GStreamer OGG → WAV transcoding & duration bounds (`tests/test_reasoning_audio_ux.py`)**: Tested live with `gst-launch-1.0` (`1.5 s` and `0.4 s` clips normalized to `16000 Hz`, mono PCM16 WAV; malformed/disguised headers and over-duration clips rejected).
- **Playwright Chromium E2E (`tests/test_browser_e2e.py`)**: Verified `.wav` file upload, inline `<audio controls>` player rendering, empty-text submission, capability toggle when switching between `Everyday` and `Coding`, and mocked `getUserMedia` + `MediaRecorder` recording bar flow (`#mic-btn` → `#rec-bar` → `#rec-stop-btn`).
- **Live Gemma 4 Vulkan audio inference (`scripts/live_smoke_reasoning_audio.py`)**:
  - Uploaded `1.5 s` synthesized C4–E4–G4 WAV (`48,044` bytes) + tested `1.5 s` OGG transcode (`tones.ogg` → `48,044`-byte PCM16 WAV).
  - Real `/v1/chat/completions` request with `input_audio` succeeded cleanly on `/home/richard/Desktop/rigelcpp/rigel.cpp/build-vulkan/bin/llama-server` (`HTTP 200`, `TTFT = 1493.1 ms`, `gen_tps = 9.65 tok/s`): *"The audio clip contains a series of distinct, deep, and reverberating bell-like chimes or gongs."*
