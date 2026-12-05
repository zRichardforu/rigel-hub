# Voice

Phase 18 pending. Existing microphone recording/upload and supported audio/projector metadata remain. They do not establish a local VAD/STT/LLM/TTS voice conversation. FFmpeg is absent from this executor; no actual Russian/English STT or TTS was validated.

Inspect installed whisper.cpp/Piper or other local models and licensing before choosing adapters. Keep lightweight CPU processing where feasible, use bounded audio conversion, cancellation and playback, and describe this as a cascaded pipeline unless native speech-to-speech is actually implemented.
