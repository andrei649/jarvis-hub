---
summary: Say what you want instead of typing it, and hear the answer, also in another room.
pages: /v2/chat, /v2/console/channels-config, /v2/console/support-voice
commands: nerva channels test, nerva channels activate, nerva config set
settings: voice.talk_over, voice.stop_phrases, voice.cues, voice.talk_key, voice.silence_ms, voice.stt_model_size, voice.stt_engine, voice.stt_server_url, voice.stt_language, voice.tts_voice, voice.local_only, voice.dictation_cleanup, voice.mic_surfaces, voice.mic_cue, general.wake_words, voice.persona_voice_consent, voice.wyoming_enabled, voice.wyoming_host, llm.tool_loop_enabled
variables: XTTS_SERVER_URL, NERVA_VOICE_COMMANDS, NERVA_DESKTOP_QUICK_ENTRY
tests: tests/test_h534_room_satellite.py, frontend/src/panels/room-satellites.test.tsx, tests/test_h602_wake_setup.py, tests/test_h533_wake_words.py, frontend/src/panels/wake-setup.test.tsx, frontend/src/frame/MicrophoneBar.test.tsx, frontend/src/test/voice.test.tsx, frontend/src/test/voice-stream-speak.test.tsx, frontend/src/test/voice-early-speech.test.tsx, frontend/src/test/voice-talk-over.test.tsx, frontend/src/test/voice-controls.test.tsx, frontend/src/test/talk-key.test.tsx, tests/test_h532_voice_control.py, frontend/src/test/voice-barge-cancel.test.tsx, tests/test_h527_host_voice.py, tests/test_local_speech_packages.py, tests/test_voice_stt.py, tests/test_h613_piper_command_voice.py, tests/test_h247_mic_lease.py, tests/test_h222_cue_window.py, tests/test_h109_voice_round_trip.py, tests/test_learning_state_and_phone_mic.py, tests/test_h316_questions_as_shipped.py, tests/test_h529_transcripts.py, frontend/src/panels/heard-recording.test.tsx
---
# Voice

The **Voice** button under a chat turns what you say into a message and reads the answer aloud. Your words are recognised on the computer that Nerva runs on.

## What it does

- **Takes one sentence or keeps listening.** With **PUSH-TO-TALK** one press takes what you say until you pause, for 15 seconds at most. With **HANDS-FREE**, as shipped, Nerva listens again after each answer.
- **Recognises speech without a service**, with the program `faster-whisper`. The recording is deleted as soon as it is text.
- **Reads the answer aloud while it is still being written**, sentence by sentence, without code and formatting. The voice comes from a speech program on your computer, from a service, or from the browser itself.
- **Is quiet when you want it.** Press **Voice** again and the reading stops; the text still arrives.
- **Lets you interrupt it.** Talk over the answer and the reading stops within about a second. Nerva compares what the microphone hears with what it is saying, so its own voice from the loudspeaker does not stop it. With **BARGE-IN** you choose what happens then:
  - **STOP**, as shipped: the answer is not written any further, and what you say is your next question.
  - **QUIET**: the answer is written to its end in the chat; what you say is sent after it.
  - **OFF**: nothing stops it but the **Voice** button.
- **Has one key for every page.** Hold **Ctrl+Shift+M** (**⌘⇧M** on a Mac), speak and let go: what you said is sent once and answered, on the wall screen and in the desktop app too. A line at the bottom says what the key does, also when Nerva is muted and the microphone stays closed. A short press starts listening, another ends it. **Esc**, or another window in front, throws away what you are saying.
- **Listens in the terminal chat too.** In `nerva chat -i`, press Ctrl+X Ctrl+B, speak, and press it again: the words come into your message, and you send it. It needs a program that records, such as `arecord` or SoX.
- **Ends when you say so.** Say only "stop", "gata", "oprește-te" or "stop listening". The conversation is over, with the answer that is being written, and nothing is sent. "Stop the backup" is still a question.
- **Tells you by tones where you are**: two rising notes, speak now; one note, you were heard; a soft one now and then, Nerva is still working; two falling notes, it is over. Who speaks at once is not talked into.
- **Wakes when it is called.** "Hey Jarvis" works at once. For any other word, such as "Nerva", you set up one model with a button, and your wake words are the ones you type. A name of an agent calls that agent.
- **Listens without a page**, if you allow it: the microphone of the computer that Nerva runs on, always waiting for its wake word. With **WAKE WORD** on, an open page waits for it too and has its hub listen.
- **Answers in the room you ask in.** A small computer with a microphone and a loudspeaker becomes a room satellite: you ask in the kitchen and hear the answer in the kitchen. You pair each one under **Settings → Voice support → Room satellites**.
- **Asks back aloud** when you spoke to that microphone and an agent that may use tools (`llm.tool_loop_enabled`) needs to know more. Your next words are the answer, without a wake word: say the choice, its number ("the second one" when the choices are numbers themselves), or something else. "Cancel" ends the question, unless it is one of the choices, and so do two silences or two minutes. "Stop" said to a question ends the conversation, unless it is one of the choices. No tone comes between the question and your answer.
- **Shows who has the microphone.** Only one page or program uses a microphone at a time. **Voice settings…** names it, with **pause** and **stop**.
- **Has a Stop wherever you are.** While a microphone is open, a bar on every page says whose it is, with **Stop**. The microphone of Nerva's computer then stays closed until you start it again or Nerva starts again. Another page closes its own within 20 seconds. A phone's closes when the phone lets go of it, and the microphone of a room satellite is not shown there.
- **Shows that a microphone is open, also when you see no page of Nerva.** The computer that Nerva runs on has a small sign with a red dot in front of every window. In a browser the title of the tab begins with "● mic open". The setting `voice.mic_cue` turns the sign off.
- **Shows who says what in a recording, and when.** Under **Settings → Voice support**, **Words of a recording** takes an audio file. `faster-whisper` gives the times; to tell people apart you need a [speech program or server of your own](../VOICE.md#who-said-what-and-when-h529) that can.
- **Answers voice notes** on [Telegram](telegram.md).

## Example

See what is missing. The command changes nothing and records nothing:

```bash
nerva channels test voice
```

On a fresh installation it answers "Nothing here turns speech into text: install faster-whisper …". Add it in Nerva's folder, then restart Nerva:

```bash
.venv/bin/python -m pip install faster-whisper
```

On Windows the first word is `.venv\Scripts\python`. In a chat, open **Options**, **Voice settings…**, and set MODE to **PUSH-TO-TALK** and LANG to **EN**. Press **Voice**, allow the microphone and say "What is planned for today?". Your words appear as a message, and the answer is written and read aloud.

To choose the words that end a conversation, or the key:

```bash
nerva config set voice.stop_phrases "stop, that is all"
nerva config set voice.talk_key mod+shift+l
```

`voice.cues` switches the tones off, and `voice.silence_ms` is the pause that ends what you say. An open page takes a new key when it is loaded again. In one browser, **TONES** in **Voice settings…** and the list of keys (**Ctrl+/**) have their own choice.

To call Nerva without touching anything, on the computer it runs on: open **Settings → Voice support**. **Wake word** lists what is there and what is missing. Allow the microphone and choose the words:

```bash
nerva config set voice.mic_surfaces "host, hud, mobile"
nerva config set general.wake_words "nerva, jarvis"
```

Press **set up** once for a word other than "jarvis", then say "Nerva, what is planned for today?".

To let a transcription server of your own listen instead of `faster-whisper`, on this computer or in your home network:

```bash
nerva config set voice.stt_server_url http://127.0.0.1:8000/v1
nerva config set voice.stt_engine server
```

To let only programs on this computer speak for Nerva, and no service:

```bash
nerva config set voice.local_only true
```

To ask from another room, pair a satellite on **Settings → Voice support** with the address of the computer that stands there. Tell Nerva which address of its own to use, and switch it on:

```bash
nerva config set voice.wyoming_host 192.168.1.20
nerva config set voice.wyoming_enabled true
```

Copy `scripts/room_satellite.py` to the other computer and run `python3 room_satellite.py --hub 192.168.1.20 --name kitchen` there. [Room satellites](../VOICE.md#room-satellites-h534) has every step.

## Limits

- A room satellite answers like to a guest: it knows nothing private of yours, and what needs your approval waits. You press Enter to speak; it has no wake word. What is said crosses your network unencrypted.
- Nerva installs no speech program by itself. Without `faster-whisper` the button says so and records nothing. Without a voice of its own, Nerva uses the one of the browser.
- The first recording downloads the speech model from Hugging Face, about 1.5 GB for the size `medium`. The setting `voice.stt_model_size` takes a smaller one, which makes more mistakes. It runs on the processor; an NVIDIA card is used only when `torch` is installed too.
- The voices of `edge-tts`, ElevenLabs and Fish Audio are services: the text of the answer goes to them. Kokoro and Piper speak on this computer; Kokoro speaks only English. A voice that can sound like a real person (ElevenLabs, Fish Audio, XTTS) is replaced by an ordinary one until you switch `voice.persona_voice_consent` on and approve a card for exactly that voice, under **Settings → Voice support**.
- A page on another device gets the microphone only over `https`. On a page, LANG set to **AUTO** follows the language of the page. Voice notes are taken for Romanian until you change `voice.stt_language`.
- The key works while a page of Nerva is in front and the cursor is in no text field. Ctrl+Shift+Space opens the floating window of the desktop app with the cursor in one: press Tab first. A talk key that works in other programs does not exist. On the wall screen it needs what the button there needs: a current status that says the microphone is on.
- While it runs, the desktop app takes Ctrl+Shift+Space from every program, browsers included (not under Wayland), to open its floating chat (`NERVA_DESKTOP_QUICK_ENTRY`). Set to the same keys, the talk key does nothing there, so give the two different ones. The same holds for a key that your browser or another program keeps for itself. In a text field the browser may use Ctrl+Shift+M itself: Chrome opens its profile menu.
- **WAKE WORD** set to **BROWSER** uses the speech recognition of the browser instead of your hub. It may send the sound to the maker of the browser, and not every browser has it.
- "Hey Jarvis" is heard by a model of 52 KB; "Jarvis" alone is not, and a word that sounds like it, such as "Hey Travis", can wake Nerva too. Other words need `faster-whisper` and a model of 148 MB, and take a second or more to be recognised; what you say in the same breath is not lost. They have to be the first words you say, and a word that sounds almost the same can pass for one. Where somebody talks all day the model works at the beginning of every sentence.
- The computer's own microphone stays closed until you add `host` to `voice.mic_surfaces`. It needs `pyaudio`, and `pygame` to play the answer. It can be talked over too; `voice.talk_over` says what that does (`stop`, `quiet` or `off`). When this computer cannot record, `nerva channels test voice` says what is missing and how to add it. What follows the wake word is always taken for Romanian there.
- The sign needs a desktop. Where Nerva runs without one, or the sign cannot be drawn, **Voice settings…** says so and why. With several monitors it is on the main one. The microphone button of the Galaxy page has no sign: it listens to one sentence, and only the browser marks its tab. A microphone of another computer or a phone has no such sign there: a browser marks the tab, and on Windows the desktop app only says it when you point at its icon next to the clock.
- Stopping an answer does not undo a step that has already begun. An action that waits for your approval keeps waiting.
- To interrupt a loud loudspeaker you have to be louder than it is at the microphone. In the first second of the first answer Nerva still learns how the room sounds. With SPEAK set to **LOCAL** the browser speaks and Nerva cannot tell how loud, so you have to raise your voice.
- Interrupting is tested with made-up voices, in a browser whose microphone hears its own loudspeaker. Your own microphone and room are not. **Voice settings…** shows after an answer how soon it was heard and how loud Nerva's voice comes back.

## More

- [Voice, in detail](../VOICE.md): speech programs, an English voice without the internet, graphics cards
- [HTTPS for the microphone](../PHONE_ACCESS.md#https-for-the-microphone)
- [Files and voice notes in Telegram](../INBOUND_MEDIA.md#voice-replies)
- [What leaves this computer](local-and-cloud.md)
