---
summary: Make a TV, a tablet or an old laptop play a sound or show a picture or film that you approved, and go back to what it did before.
pages: /v2/console/media-director, /v2/console/decision-inbox
commands: nerva config env-path
settings: voice.tts_voice
variables: NERVA_MEDIA_DIRECTOR, NERVA_UNIFIED_ACTION_API, NERVA_ACTION_KERNEL, NERVA_MEDIA_DRIVERS, NERVA_MEDIA_ROOTS, NERVA_MEDIA_URL_ALLOWLIST
tests: tests/test_h535_browser_screen.py, tests/test_media_present_approval_path.py, tests/test_speak_tool.py, frontend/e2e/media-screen.spec.ts, frontend/src/panels/media-screens.test.tsx, frontend/src/test/media-director-panel.test.tsx
---
# Screens in the house

Any device with a browser can be a screen of Nerva: a TV, a tablet on the kitchen wall, an old laptop. It needs no app and no account. It is off as shipped.

## What it does

- **Plays and shows what you approve.** Each request is a card in **Work → Decisions** that names the file and the device.
- **Tells you whether it really happened.** The page on the device reports what its own player does. "Verified" stands there only when the page said that it plays your file.
- **Does not cut into a film.** A request waits its turn. Only one marked **urgency: high** may interrupt, and it uses one of the day's interruptions.
- **Goes back.** **restore** brings the earlier film or song back at the place where it was cut. When nothing played before, the screen becomes empty.
- **Speaks in a room.** An agent that has the tool `speak` can ask to say a sentence there. That needs a [voice](voice.md). "The room I am in" is the one where somebody last spoke to a room satellite, for ten minutes.

## Example

1. Run `nerva config env-path`. In the file it names, write these lines, with a folder of your own, and start Nerva again:

```bash
NERVA_MEDIA_DIRECTOR=1
NERVA_UNIFIED_ACTION_API=1
NERVA_ACTION_KERNEL=1
NERVA_MEDIA_DRIVERS=browser_tab
NERVA_MEDIA_ROOTS=/home/me/Media
```

2. Open **Build → Media director**. Under **Screens** type a name and a room, and press **add a screen**. You get a code.
3. On the TV or the tablet open the address that stands there, for example `http://192.168.1.20:8080/screen`, and type the code. It says "Ready".
4. Under **Present** choose `local`, write the whole path of a film in your folder, choose the screen and press **present**.
5. Approve the card in **Work → Decisions**. The film starts within a minute, and the row under **Sessions** shows how far it is.
6. Press **restore** and approve that card too: the screen goes back to what it did before.

## Limits

- The device has to reach Nerva over your network, and the page has to stay open. See [Nerva on your phone](../PHONE_ACCESS.md) for the address.
- It plays what a browser knows: `mp3`, `wav`, `ogg`, `opus`, `m4a`, `aac`, `flac`, `mp4`, `m4v`, `webm`, `ogv`, `mov`, `png`, `jpg`, `gif`, `webp`, `avif`. Whether a TV plays a certain film depends on its browser. If it cannot, the answer says so and what played before goes on.
- Browsers play no sound on a page that nobody has touched. After a restart of the device press **Start this screen** once.
- A film from the internet plays only from the sites in `NERVA_MEDIA_URL_ALLOWLIST`.
- The page holds a key for this one screen: it opens its own films and nothing else of yours. **unpair** ends it at once. Everybody in the room sees and hears what you send there.
- The page is written for browsers from 2018 on; an older one says that it is too old. It is tried with the browser Chromium on one computer. Your TV is not.

## More

- [What each switch does](../FLAGS.md#jarvis_unified_action_api)
- [What waits for your approval](tasks-and-approvals.md)
