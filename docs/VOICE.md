# Nerva — Voice Subsystem

> How voice works end-to-end, what is real vs. scaffolded, and how to extend it.
> Module index: [ARCHITECTURE.md](ARCHITECTURE.md) §3
> Delivered: PR #162 (browser loop + settings), PR #164 (barge-in), H527 (its own voice does not interrupt it), H611 (talking over an answer stops it and is heard).

---

## 1. Two voice paths (don't confuse them)

Nerva has **two independent voice front-ends** that share the same engines:

| Path | Mic lives on | Status | Entry point |
|------|--------------|--------|-------------|
| **A. Server-side pipeline** ("Howard") | the **host** running `serve.py` | scaffolded, optional deps, hardware-required | `agents/core/voice/pipeline.py` |
| **B. Browser HUD loop** | the **user's browser** (`/v2`) | **real**, shipped, degrades honestly | `frontend/src/voice.ts` |

The engines (`stt.py`, `tts.py`) were originally written for **Path A** — a microphone wired
to the server. But the HUD runs in a browser on a different machine, so its mic button used
to be a dead toggle. **Path B** is the bridge that makes "talk to Nerva in the interface"
actually work. Most users want Path B.

---

## 2. Path B — the browser HUD loop (the one that ships)

### Data flow (hands-free)

```
mic (getUserMedia)
  → MediaRecorder, VAD-segmented utterance      [voice.ts: recordUtterance]
  → POST /api/voice/stt  (raw audio body)        [web.py: stt_endpoint → STTEngine]
  → transcript
  → runTurn(text)  → POST /chat/stream           [app.tsx: runTurn, resolves final reply]
  → reply text
  → speak(reply): POST /tts (cloned voice)        [voice.ts: speak → web.py /tts]
        ↳ fallback: browser speechSynthesis (fully local, no network)
  → playback
  → loop back to listen (hands-free) until toggled off or a stop phrase is all that was said
```

Push-to-talk mode runs one pass of the same flow per mic tap.

The briefing wall's **hold to talk** button (`m`, then `b`) is a real hold: it records while the button
(or space) is down, through pauses, for up to a minute. Letting go closes the microphone and sends what
was said once; the spoken reply plays to its end unless you press again. Letting go without having spoken
sends nothing. Muting, losing the trust status or leaving the wall before the words have been asked throws
the recording away. When Nerva is still working on another message, the wall says that your words were not
sent instead of dropping them silently.

What a press does during a reply:

- **The answer is complete, only the reading is left:** the reading stops and Nerva listens to you.
- **Nerva reads aloud but is still writing the answer:** the button says "press to silence". The press stops
  the reading and does not record; the text still arrives in the chat, and the button listens again once the
  answer is complete.
- **Nerva has read a sentence and is silent before the next one** (it may be looking something up): the wall
  says "thinking", and the button still says "press to silence". A press means the rest of this answer is not
  read aloud; the text still arrives in the chat.
- **Nerva is working and has not started to read:** the button says "one moment…" and a press does nothing.
- **The microphone is muted or the trust status is missing:** once a reply has started to be read aloud, the button
  says "press to silence" until its end, and only stops the reading.

### Stop phrases, tones and the talk key (H532)

What steers a conversation is set once, in Settings → voice, and every client follows it: a page in a browser or in
the desktop window, the wall screen, and the hub's own microphone. `agents/core/voice/client_config.py` checks the
settings and spells them one way; a page reads them from `GET /api/voice/config` when it loads and at each start.
A changed key works in an open page after a reload. A page that gets no answer uses the shipped values. The two halves are held to one list of
cases, `frontend/src/test/voice-control-cases.json`.

| Setting | Shipped | Meaning |
|---------|---------|---------|
| `voice.stop_phrases` | `stop`, `gata`, `oprește-te`, `stop listening` | Said alone, one ends the conversation. Case, accents and punctuation do not count; one more word makes it a question. Empty: none does. |
| `voice.cues` | on | The tones. **TONES** in the ⚙ popover overrides it for one browser. |
| `voice.talk_key` | `mod+shift+m` | `mod` is Ctrl, on a Mac also Cmd. `alt` with a letter does not work on a Mac, where Option types another sign. Empty: no key. The Keyboard shortcuts panel (`mod+/`) overrides it for one browser. |
| `voice.silence_ms` | 0 | The pause that ends a sentence. 0 is 1100 ms on a page and 1500 ms at the hub's microphone. |

- **A stop phrase only ends things.** `POST /api/voice/stt` adds `"stop": true` to such a transcript and the client sends
  no message, so it is no second way to start a turn. Said over an answer it also ends the turn that is still being
  written, with `talkOver: "quiet"` too. The hub's microphone does the same, also when the answer is not heard yet
  ("Jarvis", then "stop"). Said to a question that Nerva asks aloud (H316) it ends the turn too, unless it is one of
  the choices. Between such a question and its answer no tone sounds. A Wyoming satellite's stop phrase is answered with silence.
- **Tones:** `start` (speak now), `stop` (heard), `thinking` (after 1.5 s, then every 2.5 s, until the answer is heard) and
  `end`. `start` comes only when nobody has spoken for 0.3 s (0.4 s at the hub), and the recorder is paused for it, so it
  is not in what is transcribed. A silent round of hands-free listening repeats no tone. A browser that may not play sound yet
  stays silent. (`voice-cues.ts`; on the hub `tones.py`, which needs `pygame`.)
- **The talk key** (`talk-key.tsx`, the action `voice.talk`): held, it records like the wall's button and sends once when any
  key of the chord is let go. Pressed for less than 0.35 s it switches listening on or off. Escape and a window that
  loses the focus throw the recording away. It does nothing in a text field, while the shortcuts panel is open, or while
  Nerva is muted, and says so in that last case. In Cinema it also needs a current trust status with the microphone on.
  While a question waits for its answer it records nothing; if the answer is being read, the reading stops.
  It is a key of the page: no other program's window passes it on, and a program that registered the same keys with the
  system takes them before the page sees them. The desktop app does that with `CommandOrControl+Shift+Space` (Quick Entry,
  `NERVA_DESKTOP_QUICK_ENTRY`), so the two are shipped with different keys; set to the same ones, only Quick
  Entry answers. A line at the bottom of the page or of the desktop app's floating window says what the key does.

### Backend endpoints (`agents/web.py`)

| Endpoint | Purpose | Honest degradation |
|----------|---------|--------------------|
| `POST /api/voice/stt?lang=ro` | Raw audio body (browser `MediaRecorder` blob) → local Whisper transcript `{text, lang}`, with `stop: true` when a stop phrase was all that was said. `detail=1` adds times and speakers ([below](#who-said-what-and-when-h529)). Engine cached via `_stt_engine()`. | `503 {stt:false, error:"…pip install faster-whisper"}` when Whisper absent, `503 {stt:false, stt_error:"… did not load (<the error's name>)…"}` when it is installed and its model did not load — **never a fabricated transcript**. |
| `GET /api/voice/config` | The stop phrases, tones, talk key and thresholds for every client: `{talk_key, cues, stop_phrases, silence_ms, speech_level, max_utterance_ms, wait_speech_ms}`. | A setting that cannot be read or used gives its shipped value. |
| `GET /api/voice/capabilities` | What this host can actually do: `{stt, stt_error, tts, tts_local, providers}`; `providers.kokoro_status` says why an installed Kokoro cannot speak. Drives the HUD's honest state. | Always returns real booleans; browser knows it always has a local `speechSynthesis` fallback. |
| `POST /tts` | Text → audio (cloned voice). `TTSEngine.speak` fallback chain. | `503` when no engine is installed or set up, and when the only engine here does not speak the reply's language (`reason: "language_not_supported"`). |
| `POST /tts/stream` | **Sentence-level streaming (H5.16, opt-in).** Splits the reply into sentences (`core/voice/sentence_stream.py:split_sentences`) and streams each sentence's audio as soon as it's synthesized, so playback can start after sentence #1 instead of the whole reply. | `409 {enabled:false}` when the `voice.sentence_streaming` setting is off (**default**); `503` when `edge-tts` absent. |

> **Sentence-level streaming wire framing.** `/tts/stream` returns a single
> `application/octet-stream` body of ordered frames, one per sentence:
> a single-line JSON header `{"idx","text","lang","bytes","done"}` + `\n` + exactly
> `bytes` raw audio bytes. A terminal `{"done":true,"bytes":0}` frame closes the
> stream; a sentence that failed to synthesize gets `bytes:0` (skip it). Segmentation
> is pure/unit-tested (`SentenceAggregator` also supports incremental token streams);
> only per-chunk synthesis touches a backend. Gated by `voice.sentence_streaming`
> (default off — fully back-compatible; the browser loop still uses `/tts`).

> **Raw body, not multipart.** `/api/voice/stt` reads `await request.body()` rather than an
> `UploadFile` — deliberately, so it needs **no `python-multipart`** dependency. (A `File(...)`
> route makes FastAPI demand `python-multipart` at *route registration*, which broke `import web`
> and 21 test files at collection — see PR #162's fix commit.) The frontend POSTs the `Blob`
> directly as the body with `Content-Type: audio/webm`.

### Frontend hook (`frontend/src/voice.ts`)

`useVoice({ lang, mode, ttsSource, micMuted, barge, wakeWord, cues, onTurn, onInterrupt, onStop })` →
`{ supported, wakeSupported, caps, config, ended, finished, status, error, transcript, level, active, micLive, busy, sounding, reading, waiting, heardItself, measured, start, stop, finish, discard, refuse, toggle, speak, cancelSpeak }`.

- **Capture + VAD:** `getUserMedia({audio:{echoCancellation,noiseSuppression,autoGainControl}})`,
  an `AnalyserNode` computes mic RMS. `recordUtterance()` stops on trailing silence
  (`silence_ms`), a hard cap (`max_utterance_ms`), or no-speech timeout (`wait_speech_ms`), as the hub says (`config`).
- **Three ways to end:** `stop()` throws the recording away and cuts the reply; `finish()` closes the
  microphone, sends the recording and ends the loop after its answer; `discard()` drops a finished
  recording that has not reached `onTurn` yet. (`refuse(why)` is how `onTurn` says it did not take the words.) `start({ hold: true })` records until `finish()` or
  `HOLD_MAX_MS`, and drops a recording whose level never reached `HOLD_SILENT_RMS`.
- **STT call:** `transcribe()` POSTs the blob; treats `[silence]`/`[STT unavailable]` and 503 as
  "nothing said" / honest error, never text.
- **Turn loop:** `loop()` = listen → `onTurn(text)` (the app's `runTurn`, which streams the chat
  reply and resolves the final text) → `speak(reply)` → repeat while `active`.
- **TTS:** `speak()` honors `ttsSource`: `'server'` (cloned voice via `/tts`, falls back to local),
  `'browser'` (fully-local `speechSynthesis`), `'off'` (silent). `cancelSpeak()` cuts it at once,
  also while the answer is still streaming. `sounding` is true only while a clip or the browser voice
  plays; `reading` lasts from the first sound of a reply to its end or cut, silences included.
- **Early speech:** each sentence of a spoken turn is synthesised as soon as the model has closed it
  (`pushSpeakDelta`), so the first is heard while the rest is still being written. `measured.firstSoundMs`
  is the time from the first words of the last reply to its first sound.
- **Barge-in:** talking over the reply stops it. While something sounds, and for 0.6 s after it, every 40 ms
  `BargeDetector` (`barge-detector.ts`) gets the loudness in the microphone and the loudness of the clip at that
  moment (the clip is decoded once more for this). From the two it learns how much later and how loud Nerva's own
  voice comes back, and only what stays well above that for 360 ms counts as a person. It does not rely on the
  browser's echo canceller. A clip that cannot be decoded and the browser's own voice have no known loudness:
  there the bar is higher and the first second only teaches. Talk while Nerva works in silence stops nothing.
  The switch `talkOver` is on by default. Settings saved before December 2026 hold `barge: "off"`, which every page
  wrote without being asked; it is not read any more.
- **What is said over the reply** is recorded from the first sound that may be somebody (about a tenth of a second
  after they began), so their question is in it. `onInterrupt` stops the turn that is still being written, through the
  same request as the Stop button (`POST /chat/interrupt` with that turn's id): the hub ends it, records the stop, keeps
  what was on the page as interrupted text, and a step that has already begun may still finish. Unlike the Stop button it
  holds no later messages back. The next question is sent once the old turn has ended. With `talkOver: "quiet"` there is no
  `onInterrupt`: the old turn ends by itself and the question waits for that (`waiting`). In push-to-talk mode talking over
  a reply stops it and records nothing.
- **Its own words are no question.** A transcript of four words or more that is nearly all, in order, what Nerva was saying
  until 1.5 s before the recording is dropped, and the page says "heard only itself" (`isOwnSpeech`).

### Settings (persisted in `localStorage['hud.voice']`)

Edited via the ⚙ popover next to the mic (`cockpit.tsx: InputBar`):

| Key | Values | Default | Meaning |
|-----|--------|---------|---------|
| `mode` | `hands-free` \| `ptt` | `hands-free` | Continuous loop vs. push-to-talk. |
| `tts` | `server` \| `browser` \| `off` | `server` | `server` = the `/tts` chain (your **cloned** voice *only if XTTS is configured*, else edge); `browser` = local `speechSynthesis`. |
| `lang` | `auto` \| `ro` \| `en` | `auto` | `auto` follows the HUD language. |
| `talkOver` | `stop` \| `quiet` \| `off` | `stop` | What talking over a reply does (**BARGE-IN**). |
| `cues` | `on` \| `off`, or absent | absent | The tones in this browser; absent follows `voice.cues` (**TONES**). |
| `wake` | `off` \| `on` \| `browser` | `off` | Wait for one of `general.wake_words`. `on`: the page sends the sound to its hub (`wake-feed.ts`), which listens. `browser`: `SpeechRecognition`, whose maker may receive the sound. |

The mic respects `JARVIS_MIC_MUTED` (surfaced via `/api/trust/status` → `trust.mic`): when the
physical/soft mute is on, the loop won't start. Muting while it runs closes the microphone at once: what is being recorded is thrown away, a question already asked keeps its answer, and hands-free does not listen again.

### The voice orb (what the loop *looks* like)

`frontend/src/orb.tsx` renders `VoiceOrb` — a Canvas-2D particle sphere bound to the same
`useVoice()` state machine documented above, so a glance from across the room says whether Nerva is
off, standing by, listening, transcribing, speaking, or broken. Two places use it:

- **cinema mode** (`m` from the HUD, then `o`) — full-bleed on a wall screen; `n` returns to the
  Neural Mesh, which stays the default stage, and `b` opens the briefing wall (`wall.tsx`), where
  the same voice state drives the neural field and the spoken line along the bottom;
- **the cockpit voice pill** — the same orb inline, in place of the old flat status dot.

The honesty rule is narrower than it looks: **only the LISTENING state is driven by a measured
signal** — the real mic RMS the analyser in `voice.ts` already computes. Every other state has no
signal to show, so the sphere runs a fixed breathing animation, labels itself `state animation`,
and never prints a number. An animation is a state indicator; it must never read as a metric.

No new dependency (no three.js, no WebGL, no CDN), no endpoint, no backend change. It degrades the
same way the Neural Mesh does — a null 2D context leaves a quiet, non-throwing shell — and it
honours both `prefers-reduced-motion` and the HUD's calm-motion preference.

---

## 3. Path A — the server-side pipeline ("Howard")

For a mic attached to the **server** (e.g. a computer only for Nerva). Scaffolded; every part needs
an optional dependency and real hardware, and **fails silently (logs a warning) when absent** —
so a headless deploy is unaffected.

A reply is said while the model writes it (`agents/core/voice/early_speech.py`): each closed sentence becomes a clip
while the one before it plays, and what was said is not said again. `channels.streaming_replies` off, or
`streaming: false` for `voice` in `llm.channel_overrides`, makes it wait for the whole reply. The hub's microphone has one
listener at a time (`pipeline.py`): the recorder while somebody speaks, `echo_guard.py` while Nerva is heard and for 0.6 s
after it, the wake word otherwise, so "Jarvis" from the loudspeaker wakes nobody and talk in the room while Nerva works in
silence between two sentences stops nothing. Talking over an answer stops its turn
(`Orchestrator.stop_spoken_turn`, recorded as `chat.stop`), and what was said, with the second before it, is the next
question. `voice.talk_over` set to `quiet` stops only the voice, `off` nothing. An announcement can be talked over too. `echo_guard.py` is the twin of `barge-detector.ts` and both are held to `frontend/src/test/barge-cases.json`.

| File | Purpose | Optional dep |
|------|---------|--------------|
| `agents/core/voice/pipeline.py` (`VoicePipeline`) | wake → record → STT → orchestrator → TTS → play (`pygame`) | `pyaudio`, `pygame` |
| `agents/core/voice/early_speech.py` (`SpokenDraft`), `echo_guard.py` (`EchoGuard`) | says a reply while it is written; tells a person from Nerva's own voice | `numpy` |
| `agents/core/voice/wake_word.py` (`WakeWordDetector`), `wake_ears.py`, `micro_wake.py`, `wake_setup.py` | the microphone, open for one of the owner's wake words ([below](#the-wake-word-h602-h533)) | `pyaudio`; for any typed word `faster-whisper` |
| `agents/core/voice/client_config.py`, `tones.py` | the stop phrases, talk key and pause of every client; the tones of the hub's loudspeaker (H532) | `numpy`, `pygame` |
| `agents/core/voice/mic_environment.py` | what keeps this computer from recording and what helps on its system, for `nerva channels test voice` and the Channels page | — |
| `agents/core/voice/cue.py`, `cue_window.py` | the small sign in front of every window while a microphone is open (`voice.mic_cue`) | `tkinter`; on Linux the X library is enough |
| `agents/core/voice/stt.py` (`STTEngine`) | faster-whisper (CUDA/CPU), RO default | `faster-whisper` (`torch` only to use an NVIDIA card) |
| `agents/core/voice/voice_capability.py`, `voice_consent.py` | what each voice is, and the owner's consent to the ones that can sound like a person | — |
| `agents/core/voice/tts.py` (`TTSEngine.speak`) | the voice `auto` (a new install): **Piper → Kokoro → edge-tts**. A voice of XTTS, ElevenLabs, Fish Audio or a speech server first asks that service. An engine that fails leaves the reply to the next one | `edge-tts`, `kokoro-onnx`, `piper-tts` (+ XTTS server / `ELEVENLABS_API_KEY` / `FISH_AUDIO_API_KEY` for cloning) |
| `agents/core/voice/openai_speech.py` | one speech server that speaks the OpenAI API (the voice `openai`), and the size limit on what any speech service answers | — |
| `agents/core/voice/clip_tool.py` | the model's tool `text_to_speech`: a sound clip as a file | — |
| `agents/core/channels/voice.py` (`VoiceChannel`) | wraps the pipeline as an orchestrator channel | — |
| `agents/core/voice/wyoming.py` (`WyomingServer`), `room_voice.py` (`RoomVoice`) | [room satellites](#room-satellites-h534) over the Wyoming protocol, off as shipped | `faster-whisper` for spoken questions; `ffmpeg` (or PyAV) unless the voice writes wav |

### The wake word (H602, H533)

**Settings → Voice support → Wake word** (`GET /api/voice/wake`) says whether this computer can be called, and what
helps where something is missing: the channel, your permission, a microphone, who hears each word, the speech model for
what you say next, and whether somebody else has the microphone. It asks this computer only. No address is contacted
and no microphone is opened for it.

`general.wake_words` are the words. A change counts at the next sound, without a restart. Each word is heard by the
first of these that knows it:

| Who hears it | Words | What it needs |
|--------------|-------|---------------|
| `openwakeword`, when you installed it | those of its models | the package and its own model download. Its published models may not be used commercially |
| your own microWakeWord model | the phrase it was trained for | `<name>.tflite` and `<name>.json`, as microWakeWord writes them, in `<data>/voice/wake` |
| the model that comes with Nerva | "Hey Jarvis" (the wake word `jarvis`) | nothing: `wake_models/hey_jarvis.tflite`, 52 KB, Apache-2.0, from ESPHome's collection, runs in numpy |
| Whisper `base`, set up with a button | any word or short phrase | `faster-whisper` and 148 MB (MIT), in `<data>/voice/wake/whisper-base` |

While nobody can hear any of the words the microphone stays closed (`no_wake_word`).

**The model for any word** is downloaded when an administrator presses **set up**, never by itself. Each file has the size and
SHA-256 that `wake_models/models.json` names, or nothing is kept. Without the internet, copy the files into the folder
by hand: the same digests decide. A full backup of Nerva holds the model too. In a quiet room it does nothing. When somebody begins to talk, the first words, 2.5
seconds at most, are written down, as English and then in the language of `voice.stt_language`, compared with the wake words and
dropped. The wake word has to come first, after a
greeting such as "hey" at most. What was said in the same breath is kept: "Nerva, what time is it?" is one sentence.

A wake word that is the name of an agent ("Friday") calls that agent. The words after it are asked, not the wake word.

**Stop.** A bar on every page names the open microphone of the hub, of a page and of a phone (`frame/MicrophoneBar.tsx`); a phone's
closes on the phone, and a satellite's is not in the bar. **Stop** there, in **Voice settings…** or
in **Wake word** closes the hub's microphone; a new setting does not open it again, **start listening**
(`POST /api/voice/wake/listen`) and a restart do. A page that was stopped from elsewhere closes its microphone at its next
renewal, within 20 seconds, and does not take it back by itself.

**A page that waits for the wake word** sends 16-bit sound to `POST /api/voice/wake/feed`, a quarter of a second at a
time, and must hold its microphone lease. The hub answers with the word and with what was said after it.

**Fewer false starts.** Say two words ("Hey Nerva" is heard as well as "Nerva"), choose a word that no common word
sounds like, and keep the microphone away from a television. To stop all of it, take `host` out of
`voice.mic_surfaces`.

*What was measured (28 December 2026, made-up voices of Piper):* "Hey Jarvis" was heard in 38 of 40 sentences and
"Jarvis" alone in none of 20; "Hey Travis" woke it in 17 of 20. With Whisper `base` a sentence that began with "Nerva" was
heard in 10 of 10 in English and 8 of 10 in Romanian; of 20 other sentences none woke it, but in an earlier round "Nirvana
was a band" and "Nerves of steel" were written with "Nerva" in front. Nobody has tried a real room yet.
On macOS and Windows the program that runs Nerva needs the system's permission for the microphone; the check says where.

TTS env: `XTTS_SERVER_URL` (default `http://localhost:8020/api/tts`), `XTTS_SPEAKER_WAV`
(default `data/voice_clone/andrei.wav`), `ELEVENLABS_API_KEY`, `FISH_AUDIO_API_KEY` +
`FISH_AUDIO_VOICE_ID` (reference voice; or `voice="fish:<reference_id>"`) + `FISH_AUDIO_MODEL`
(default `s1`).

**Emotion tags.** Replies may carry inline square-bracket emotion tags (`[calm]`, `[amused]`,
… — the full set is `tts.py:EMOTION_TAGS`). Fish Audio S-series models render them as delivery;
every other backend gets the text through `strip_emotion_tags()` so tags are never read aloud.
Fish voices count as cloned voices and need the consent below, as XTTS and ElevenLabs do.

### Room satellites (H534)

A satellite is a small computer with a microphone and a loudspeaker in another room. `scripts/room_satellite.py` runs
there: one file for Python 3.9 or newer, with `arecord` and `aplay` on Linux or `pyaudio` elsewhere. You press Enter,
speak, press Enter, and the answer is heard in that room and in no other.

1. **Settings → Voice support → Room satellites**: type a name, the room and the address of that computer, and press
   **pair a satellite**. The key is shown once.
2. Under **this computer's address** write the address of Nerva's computer in your network, such as `192.168.1.20`
   (`voice.wyoming_host`), and press **switch on** (`voice.wyoming_enabled`). The card says when the port 10700 is open.
3. On the satellite: `python3 room_satellite.py --hub 192.168.1.20 --name kitchen`. It asks for the key and keeps it.
   `--ask "what time is it" --save answer.wav` tries it without a microphone or a loudspeaker.

- **When the port is open.** Only while the setting is on, at least one satellite is paired and its pairing is not over, and
  neither the emergency stop nor safe mode is on. The hub looks every two seconds. A port that another program has is named and does not
  keep the hub from starting. Only private addresses are taken: this computer, a home network, a Tailscale address.
- **What a satellite is.** Its key works from the one address it was paired with, until the date it was paired for. A key is
  used with a new random number and the time, so a recorded sign-in does not work again. **unpair** ends its connection at once.
- **What it may do.** Whoever stands in the room can ask and everybody there hears the answer. So a question has a guest's
  rights, a conversation of its own for each satellite, and none of your private context. What asks for approval waits in the
  Decision Inbox (the door `satellite` of [`security.unattended_policy`](FLAGS.md#securityunattended_policy-default---h676)).
- **When the answer comes in writing only**: you did not tick **say the answers aloud in this room**; the hub has no voice; the
  voice writes a format that needs `ffmpeg`; or Frigga, Ultron or Howard answered and `voice.local_only` is off, since their words
  may not go to a speech service. The satellite prints the reason.
- **What is not protected.** Words and sound cross your network unencrypted, and so does the key. On a network you share
  with others, use the address of a private overlay such as Tailscale on both computers.
- **`presence:auto`** of the [Media Director](manual/screens.md) means the room somebody spoke in during the last ten minutes, and
  after that the room in `JARVIS_MEDIA_PRESENCE_ROOM`. The two need the same room name.

A stock `wyoming-satellite` does not work: it waits for a server to call it and knows no key. The protocol is Wyoming's
events with one of Nerva's own in front, `satellite-auth`; a program of yours can speak it (the script shows how).

### Which voice speaks (H524)

`voice.tts_voice` in **Settings → All settings → Voice** is one of these:

| Voice | Who speaks | Where the text goes |
|-------|------------|---------------------|
| `auto` (a new install) | the first voice this computer has for the language: a Piper model, then Kokoro (English); only without either, Edge | stays here; with Edge, to Microsoft |
| `piper:<model>`, `kokoro:<voice>` | that voice of this computer | stays here |
| `openai`, `openai:<voice>` | your speech server, see below | to that server |
| an Edge voice such as `ro-RO-EmilNeural` | Edge | to Microsoft |
| `xtts`, `elevenlabs:<id>`, `fish:<id>`, `command`, `provider:<name>` | that service or program | to that service; of a command the hub cannot tell |

An installation that had a voice before this version keeps it. Choose `auto` to change over.

**A speech server.** Many speech programs answer `POST /v1/audio/speech` as OpenAI does, for example Kokoro-FastAPI,
LocalAI and openedai-speech. Start one, then set in **Settings → All settings → Voice**:

- `voice.speech_server_url`: its address, such as `http://127.0.0.1:8880/v1`. It has to be this computer, your home
  network or `https://api.openai.com/v1`; any other address is refused.
- `voice.speech_server_voice`: the voice it is asked for, such as `af_heart`.
- `voice.speech_server_model`: only when it wants a name other than `tts-1`.
- `voice.tts_voice`: `openai`.

OpenAI's own service gets the text and your `OPENAI_API_KEY`; no other server gets a key. A voice that OpenAI
publishes, or a Kokoro voice of a server of yours, is a stock voice; any other name needs the consent below. With
`voice.local_only` on, only a server on this computer speaks.

A speech service's answer over 8 MiB, or one that is not a sound file, is not used, and another voice speaks.

### A sound clip on request: `text_to_speech` (H524)

Ask in the chat or on Telegram for a voice note or a sound file. The model's tools have to be on
(`llm.tool_loop_enabled`, off in a new install). The model calls `text_to_speech` with the text and,
if you named one, the voice. The clip stands in the answer: a player in the desktop chat, a sound message on Telegram.

- **A voice of this computer** makes it at once. Nothing leaves.
- **Any other voice waits for your approval.** Its card in the app and in the terminal shows the whole text, the voice
  and who gets the text. A Telegram chat shows them on `/approve <id>`; a text too long to be shown there whole is
  approved in the app. The clip comes to the same conversation after you approve it, also when Nerva was restarted in between. Nothing is sent before,
  and nothing is sent when the address has changed since. If the approved voice does not answer, a voice of this
  computer speaks instead, or none; no other service gets the text.
- **Refused:** a text over 1,500 characters (it is never cut), one with something that looks like a key, one with
  nothing to read out, and a voice no engine has.
- **Never asked, always local:** what an agent that stays on this computer says, and everything while
  `voice.local_only` or the strict-local switch is on. A scheduled job gets a clip only from a voice of this computer.
- A guest and a group are not offered it.

Clips are kept with the other generated media (`<data>/media/generated`), the newest 500 and at most
512 MiB; the media gallery lists them when `JARVIS_MEDIA_CATALOG` is on.

### Which voices need your consent (H525)

`agents/core/voice/voice_capability.py` gives every voice one of three classes, by the engine that speaks it and
not by what it is called:

| Class | Which voices | Spoken |
|-------|--------------|--------|
| stock | an Edge voice, a Kokoro or Piper voice by its published name (`voice_catalogue.py`), a voice OpenAI publishes at OpenAI, a Kokoro voice of your speech server, a command you declared to speak in a stock voice | always |
| cloning | XTTS, ElevenLabs and Fish Audio, a command you declared to clone, a command that names such an engine | with your consent |
| unclassified | a Piper or Kokoro voice or a voice of the speech server under any other name, a command without a declaration, a name no engine here has | with your consent; a name no engine has, never |

Two things have to hold for the last two classes: the switch `voice.persona_voice_consent` is on, and the consent
ledger has your consent for exactly that voice. Without one of them a stock voice speaks, and
`last_consent_status` in the capabilities, the voice card and `/voice` on Telegram say why. When the refused voice
was on this machine or a command, Piper and Kokoro are tried before Edge.

To give a consent: **Settings → Voice support**, turn the switch on, then **ask for consent** beside the
voice (a voice that is not listed, for example `elevenlabs:<voice id>`, can be looked up there). That files a card
in the Decision Inbox; the voice is spoken after you approve it. **revoke** ends it with the next sentence. The list
keeps every consent with who gave and ended it and when.

A consent is for one voice as it is now: the digest of the XTTS recording, the Piper model, Kokoro's voices file or
the approved program and every file its command line names is part of it, so a changed file asks again. What a program
finds by itself, or in a folder it is given, is not seen: name the recording or the model file in the command, and no file
that changes with every run. Of a hosted voice only its id is known. A published
name is taken at its word: a model you put in the folder under the name of a published one counts as that one.

**After an update** a cloned voice, a Piper model of your own and an approved TTS command are not spoken until you do
this once (a stock voice answers), also when the switch was already on: the switch never said for which voice. For a command you can instead
ask again in Settings, Voice, Command providers and say that it speaks in a stock voice.

A new engine needs a row in `BACKENDS`; `tests/test_h525_voice_capability.py` fails for one without.

**Spoken morning brief.** The HUD Autonomy panel's MORNING BRIEF header has a 🔊 SPEAK button
(`frontend/src/modes2.tsx`): it reads the brief aloud via `POST /tts` (the chain above) with
the fully-local `speechSynthesis` fallback — same honest degradation as the voice loop.

---

## 4. What's real vs. needs a device (headless / CI)

| Component | Headless-testable? | Notes |
|-----------|--------------------|-------|
| `/api/voice/capabilities`, `/tts` (edge-tts) | ✅ | HTTP-only; edge-tts mocked in tests. |
| `/api/voice/stt` logic | ✅ | `tests/test_voice_stt.py` mocks `HAS_WHISPER` + `_stt_engine` (no model load). |
| Whisper transcription (real) | ❌ | Needs `faster-whisper` + model download + CPU/GPU. |
| Browser playback, recorder, early speech, barge-in over its own echo | ✅ | `npx playwright test -c playwright.voice.config.ts` in `frontend/`: a real Chromium whose microphone hears what the page plays, delayed and without an echo canceller, and the real hub with a slow model. The speech engines are stand-ins and the voices are synthetic. With `NERVA_VOICE_ROOM=pulse` on Linux the sound goes out through a PulseAudio playback device and comes back through a recording device. |
| Your microphone, loudspeaker and room | ❌ | **Try it on your workstation:** ask for something long. Say nothing, and it must be read to its end; talk over it, and it must stop within about a second. |
| Server-side pipeline: early speech, echo, barge-in, its own wake word | ✅ | `tests/test_h527_host_voice.py`: the real hub with stand-ins for the sound libraries, in one simulated room. |
| The bundled wake word model on recorded sound, held to TensorFlow Lite's own answers | ✅ | `tests/test_h533_wake_words.py`: the real model and the real hub, from the clip to the turn. |
| Real sound card and room | ❌ | Needs hardware. |
| Wyoming protocol framing | ✅ | `tests/test_h12_4_wyoming.py` (offline). |
| Room satellites: pairing, the port, a recorded question answered aloud in its room only | ✅ | `tests/test_h534_room_satellite.py`: the real hub and the program that ships, over the real port, with stand-ins for the speech engines and the microphone. |
| A real satellite in another room | ❌ | Needs a second computer: [the steps](OWNER_TASKS.md#step-room-satellite). |

Speech recognition and how a real room sounds must be confirmed on a real device.

---

## 5. Try it / enable it

```bash
pip install faster-whisper          # local STT (required for Path B mic input)
pip install edge-tts                # online TTS (optional; or run an XTTS server for the clone)
pip install kokoro-onnx             # offline English TTS (optional; needs two files, see below)
# launch the hub, then open the HUD:
#   /v2  →  click the 🎤  →  speak.
#   ⚙ (next to the mic): MODE / SPEAK / LANG / BARGE-IN
```

If `faster-whisper` isn't installed, the HUD says so (amber note in the ⚙ popover) instead of
pretending to listen.

### Speech to text: `faster-whisper`

`pip install faster-whisper` is enough. The first recording downloads the model (`voice.stt_model_size`)
from Hugging Face, so that one needs the network and is slow; later ones run on this machine.

- **Processor or graphics card.** Nerva uses the card only when `torch` is installed and sees CUDA.
  Without torch it uses the processor, also on a machine with an NVIDIA card: the CUDA maths library that
  Whisper needs usually comes with torch. When the card turns out to be unusable (at the load or at the first
  recording), Nerva switches to the processor until the next restart and logs
  `Whisper cannot use the graphics card`. A compute type that only a card has (`float16`, `int8_float16`)
  is ignored on the processor.
- **When the model does not load** (no network at the first download, too little memory, a damaged file), the
  first recording gets the reason, and from then on the HUD, `GET /api/voice/capabilities` (`stt_error`) and
  the `voice` row of `python scripts/doctor.py` name it instead of `ready`. Before the first recording nobody
  has tried, so the row says `stt faster-whisper`. Read the hub log, fix the cause and restart the hub.
- **PyAV.** faster-whisper 1.2.1 cannot open a recording with the PyAV that pip installs beside it
  (19.1.0, December 2026). Nerva then decodes the recording itself; nothing to pin.

### Who said what, and when (H529)

`voice.stt_engine` in **Settings → All settings → Voice** chooses who listens. What else than the words comes back
depends on it:

| Engine | Setting | Time of each part | Time of each word | Who speaks |
|--------|---------|-------------------|-------------------|------------|
| faster-whisper on this computer | `whisper`, `auto` | yes | yes | no |
| your approved command | `command`; `auto` without Whisper | when it prints them | when it prints them | when it prints them |
| your transcription server | `server` | when it answers them | when it answers them | when it answers them |

**A command** can print plain text, lines with whisper.cpp's times (`[00:00:00.000 --> 00:00:02.500]  text`), or one
JSON object as WhisperX and OpenAI write it: `text`, `segments` with `start`, `end`, `text` and `speaker`, and `words`
with `word`, `start` and `end`. With a script around WhisperX or pyannote this is the way to tell people apart without
a server. The `(speaker 0)` that whisper.cpp writes in a line when it is started with `--diarize` is read as who
speaks, when the line has its time, and is never part of the words.

**A server** is one that answers `POST /v1/audio/transcriptions` as OpenAI does, for example LocalAI,
Speaches, or whisper.cpp's server started with `--convert --inference-path /v1/audio/transcriptions` (`--convert`
needs ffmpeg; without it that server cannot open a voice note, and it tells two people apart only when each is on a
channel of a stereo recording). Start it, then set `voice.stt_server_url`, such as `http://127.0.0.1:8000/v1`,
`voice.stt_server_model` when it wants a name other than `whisper-1`, and `voice.stt_engine` = `server`.

- It has to be this computer or your home network. OpenAI and every other service of the internet is refused, because
  a recording is made before anybody knows which agent it is for, and some agents never use a cloud. With
  `voice.local_only` or strict local mode only a server on this computer listens. No key is sent.
- `auto` never chooses it. When it does not answer, that is said and no other engine takes its place.
- Nerva asks for word times and for the speakers (`diarize`). A server that refuses that is asked once more for the
  words alone.

`POST /api/voice/stt?detail=1` answers all of it: `engine`, `duration`, `words`, `segments`, `speakers` and `problems`.
A field is null when the engine does not give it, so "one speaker" and "cannot tell" stay apart. Times that cannot be
right (backwards, past the end, not a number) are left out and `problems` says so. whisper.cpp's server gives a time
for each piece of a word; the pieces are put together, and the word lasts from the first to the last. Speakers are
numbered in the order they speak; the names a program or a server gives them are not used. **Settings → Voice support
→ Words of a recording** shows it for a file. A voice note or an audio file on Telegram in which two or more people
are told apart reaches the model as `Speaker 1: …`, `Speaker 2: …`.

The tests use made-up times and a stand-in for each engine. No real model or server has been compared with them.

### An English voice offline: `kokoro-onnx`

1. `pip install kokoro-onnx`. The packages `kokoro` and `kokoro-tts` are others; Nerva does not use them.
2. Put two files in `<data>/voice/kokoro`, where `<data>` is `JARVIS_HOME`, or `memory_logs` in the checkout.
   They are on the package's
   [release page](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0):
   - `voices-v1.0.bin`;
   - one model: `kokoro-v1.0.onnx` (the best), `kokoro-v1.0.fp16.onnx` or `kokoro-v1.0.int8.onnx` (the
     smallest). With more than one, the first in this order is used.
3. Restart the hub after installing the package. The files alone need no restart.

With the voice `auto`, Kokoro speaks English when no Piper model answers first. With an edge voice it speaks when
`edge-tts` is not installed or fails, for example offline. To hear it first, choose
a voice such as `kokoro:bm_george` in the settings (`voice.tts_voice`). With `voice.local_only` on and no such
choice, Piper is tried first. A voice name Kokoro does not have,
such as an edge voice, becomes `bm_george`, or `am_michael` for an `en-US` voice.

**Kokoro speaks English only.** Romanian text goes to Piper, or to edge-tts (a Microsoft service) when that is
installed and either comes first or Piper cannot answer; `voice.local_only` rules edge-tts out. Without either
the hub does not speak the reply, `/tts` says why, and the HUD uses the browser's voice. The words of the reply decide the
language; when they do not tell, the language of the request does. The check is a list of common words, so a very
short Romanian sentence without its diacritics can still be read by the English voice when the page is in
English: set **LANG** to **RO** to prevent that.

A long reply is slow on a weak processor: after 120 seconds (or `NERVA_VOICE_COMMAND_TIMEOUT_S`) it is given up
and the next engine answers. A fifth reply that arrives while four wait goes to the next engine at once. If a file is missing or the model does not load, `providers.kokoro_status` in the capabilities, the voice card
in the HUD and the doctor's `voice` row say which.

**Dictation cleanup (0.24, opt-in).** Setting `voice.dictation_cleanup` (default off) runs
`core/voice/dictation.py:clean_dictation` on every `/api/voice/stt` transcript — strips
fillers/stutters, applies spoken punctuation ("period" → "."), and reports the removal counts
in the response (`dictation.removed`) so the edit stays inspectable. Sentinel transcripts are
never touched.

---

## 6. Known gaps / future work

- **A loud loudspeaker beside the microphone.** The detector compares loudness; it does not subtract Nerva's
  voice from the recording. Somebody who is quieter at the microphone than the loudspeaker is not heard over it.
- **Browser wake word.** `hud.voice.wake === 'on'` (default `'off'`) has the hub listen (H533). `'browser'` runs
  the browser's own `SpeechRecognition` for the same words (H5.16); browsers without it surface
  `wakeSupported: false` in the voice popover, and Chromium/WebKit may send the sound to the browser's vendor.
- **Satellites.** The program that ships has no wake word: you press Enter to speak (H534).
- **Sentence-level TTS streaming** — **server side landed** (H5.16): `POST /tts/stream` +
  `core/voice/sentence_stream.py` split a reply into sentences and synthesize/emit each as it's
  ready (opt-in via `voice.sentence_streaming`, default off). **Browser wiring landed too**:
  `voice.ts:speak()` tries `streamTts()` first and falls back cleanly to the whole-reply `/tts`
  path when the setting is off (409). A spoken turn does not need it: its sentences are synthesised
  one by one while the chat is still being written (early speech, section 2).
- **No live `voice_state`** — `/status` reports a static `"idle"`; the HUD owns loop state client-side.

---

## 7. Voice on chat channels (Telegram) — H071

A third front-end for the same engines: the chat platform. Both halves are in
`agents/core/channels/`, and both refuse honestly on a host without the engine.

| Direction | Module | What happens |
|-----------|--------|--------------|
| **In** — a voice note arrives | `inbound_voice.py` (`InboundVoiceReader`) | The local gate is asked *before* the download (no speech engine → the recording is never pulled), bytes are size-capped and handed to Whisper through `BytesIO` (never written to disk; an approved STT command gets a file in a private folder that is deleted after the run), it is heard in the language of `voice.stt_language`, the hallucination filter runs inside the engine, and the transcript becomes an ordinary turn — the sender's own words, not fenced. Every failure is one plain line back. |
| **Echo** | setting `voice.stt_echo_transcripts` (default off) | Hermes's `stt_echo_transcripts`: one service line, `🎙️ I heard: “…”`, before the answer, so a misheard note is caught by the person who sent it. Never spoken, never counted as the reply. |
| **Out** — the reply is spoken | `voice_mode.py` + `spoken_reply.py` | `/voice off\|voice\|always` sets a **per-chat** mode (`voice` = a voice note back when you sent one; `always` = every reply). The text goes out first, on the ordinary path; the clip follows only from a delivery that succeeded (`TelegramChannel.send()` / the streaming draft's `finish()`), so a mode can never hand a chat as audio what the router withheld as text. Prose only — fenced code dropped, links become "link", markers stripped — spoken in parts of at most 1,500 characters that end at a sentence, up to `voice.spoken_reply_max_chars` (6,000), and joined into as few clips as Telegram's upload limit allows ([details](INBOUND_MEDIA.md#voice-replies)); each file is read once and unlinked. Telegram's 400 on `sendVoice` is retried once as `sendAudio`. |

**Off by default, and the backend is named.** Speaking a reply hands its text to the
host's TTS backend. With the voice `auto` that is a voice of this computer when one is installed, else `edge-tts`, a
Microsoft cloud service. Nothing
turns that on for anyone; `/voice` shows the current mode and says which engine would
speak, calling cloud "cloud". A host with no engine records the wish and keeps
answering in text until one is installed.

**When a part fails.** The words always go first, so they stand whatever happens to the clip:

| What fails | What the chat gets |
|------------|--------------------|
| no speech engine, a failed transcription, a recording that cannot be fetched | one line that says which, and no answer from a model |
| speaking the answer | the answer in words |
| Telegram refuses `sendVoice` | the same clip once as an audio file, then once as a plain file |

**Check it on your own bot.** Send `/voice voice` to the bot, then run
`nerva channels trial telegram --steps voice` (or press **voice check** in the Channels panel) and record a note
when the bot asks for one. The report says how long the note was, how much text it became, which engine spoke the
answer, how the clip arrived and its digest; it holds none of the words.

**Not there yet:** the clip is synthesized after the whole reply (no clause-by-clause
speaking while the model still generates — see §6), Discord live voice channels are
deliberately out of scope, and Slack/Discord replies stay text through `channel.reply`.
`tests/test_h071_voice_note_roundtrip.py` runs the whole way over TLS to a stand-in for Telegram, with speech
programs as child processes. On 25 December 2026 the same way was run by hand with faster-whisper `base` and the
Piper voices `en_US-amy-low` and `ro_RO-mihai-medium`, in English and Romanian; Whisper also read the answer back
from the voice note that was sent. It has not been run against the real Telegram service yet; `nerva channels trial
telegram --steps voice` does that with your own bot.
