# Footage runbook — capturing the TEASER_PACK shot list

**Purpose.** Turn `docs/marketing/TEASER_PACK.md` §6 (the five-shot asset list) into actual
video, off the real product, repeatably, without anyone having to remember which page
each shot lives on.

**The rule this whole runbook exists to keep.** From the shot list itself:

> Reuse rule: never stage fake data for a shot. Demo mode is clearly badged; use it, or use
> real data. The honesty *is* the marketing.

That rule is enforced, not just written down. `frontend/e2e/footage.spec.ts` accepts exactly
two sources — `live` and `demo` — and asserts the difference in both directions: a demo clip
must have the notice `Demo sample on screen — seeded data, not your live hub.` visible on
screen, and a live clip must not. A third source fails at collection with a message naming
both. The specs never write app state; they navigate and wait. There is no seam for feeding
the HUD a prettier corpus, and that is deliberate.

---

## Run it

```bash
# once: the bundle is the thing being filmed
cd frontend && npm ci && npx playwright install chromium && npm run build && cd ..

node scripts/hud_footage.mjs                      # real data, 6s per shot
node scripts/hud_footage.mjs --source demo        # seeded corpus, notice in frame
node scripts/hud_footage.mjs --seconds 12         # longer takes
node scripts/hud_footage.mjs --shot trust-center  # re-shoot one
```

Playwright boots the real backend itself (`serve.py` on `E2E_PORT`, default 8123), so no hub
needs to be running. Clips land in `frontend/e2e/artifacts/footage/` — gitignored, 1920×1080
`.webm`, one per shot, plus `manifest.json` recording what was filmed, from which source,
and the exit code of the run.

The same commands work in the Windows Command Prompt: the runner starts Playwright with the `node` it
runs on, not through `npx`.

`FOOTAGE=1` is what makes the `footage` Playwright project exist at all; the runner sets it.
Every other project carries `testIgnore: /footage\.spec\.ts$/`, so `npm run e2e`, the PR lane
and the nightly soak never record video even if the flag leaks into their environment.

## The shots

| id | surface | §6 | reached by |
| --- | --- | --- | --- |
| `hero` | Today at rest: the day, the conversation, the docket | 1 | first page |
| `trust-center` | the record's verdict + runs sent to local runners | 2 | Find → *Trust* |
| `governed-autonomy` | the approval queue beside its task | 3 | Find → *Autonomy* |
| `morning-brief` | research queue + daily digest | 4 | Find → *Knowledge* |
| `strict-local` | local-only family space, Frigga's page | 5 | Find → *Family* |

Navigation goes through the search sheet (the masthead's Find, Ctrl K) and picks each row by its
command id, so it survives a language toggle; the spec proves it arrived by the page's address
and by that page being drawn.

### §6.3, the approved action — recorded by hand

The script films one page at a time and approves nothing, so `governed-autonomy` shows only the
waiting queue. The moment the 60-second video turns on is one real action being approved. Use a file
delete: it always waits for you, it needs no model, and it runs after you approve in every approval mode.
Record it with a screen recorder, in one take.

Before you record, make a folder with one file in it and start the hub with that folder approved:

```bash
# Windows Command Prompt
mkdir C:\nerva-footage
echo Notes from last spring > C:\nerva-footage\old-notes.txt
set NERVA_FILE_BROWSER_DIRS=C:\nerva-footage
python serve.py

# macOS / Linux
mkdir ~/nerva-footage && echo "Notes from last spring" > ~/nerva-footage/old-notes.txt
NERVA_FILE_BROWSER_DIRS=~/nerva-footage python serve.py
```

1. Open `http://127.0.0.1:8080/v2`. Press Ctrl K, type *Files* and open the first row. The page lists
   `old-notes.txt`.
2. Press *delete…* beside the file. The page answers that the delete waits for your decision, and the
   file is still in the list.
3. Open *Home*. Under "awaits your signature" is *Delete old-notes.txt in nerva-footage*. Type `delete`
   in the signature line and press *Sign*. The entry says "Signed."
4. The hub runs signed work once a minute, so wait up to a minute. Then open *Files* again: the
   list no longer has the file.
5. Open *Trust*. The record shows your decision (`autonomy.decision.accept`) and the finished action
   (`autonomy.done`).

Do not use a terminal command or a browser step for this take unless the approval mode is *Auto*: under
*Ask* or *Off* an approved one does not run, and the task ends as failed.

For the Telegram version the hub needs two things: a bot, and the number of your own chat with it. With
only the bot, no card is sent.

1. Create a bot with @BotFather, put its token in `.env` as `TELEGRAM_BOT_TOKEN=…` and start the hub.
2. From your own account, open a private chat with the bot and send it any message. Press Ctrl K, open
   *Pairing*: the pending Telegram sender shown there is a number, and in a private chat that is also the
   number of the chat. If `TELEGRAM_ALLOWED_USER_IDS` already lists you, use that number instead.
3. Add `AUTONOMY_OWNER_CHAT_ID=` with that number to `.env` and restart the hub, again with
   `NERVA_FILE_BROWSER_DIRS` set. The card is wired when the hub starts, so the restart is needed.

The same delete then also arrives in that chat as a card, while the day's interrupts are not used up
(four a day by default). The card itself cannot approve: press *🔎 Arată cererea* (show the request) and the
whole request arrives as a second message, then press *Approve once* under it. Record the phone's own
screen while you press both. The card's own words are in Romanian today, the request's are in English. Do
not composite a mock card onto the clip — that is staging under a different name.

## Choosing a source

**`live` is the default and the better shot when the machine has real work on it.** A live
clip is proof: it shows this build, this data, this moment. Its cost is that a surface with
nothing in it films as an empty state — the modes gate their content honestly (`ModeEmpty`
until that mode's source is live), so a fresh install produces five clips of empty pages.
That is the product telling the truth, not a bug in the capture.

**`demo` is the honest alternative when you need a full-looking surface.** It seeds the same
corpus the HUD ships for evaluation, and it puts the demo notice on screen. Keep the
notice in frame when you cut. A demo clip with the notice cropped out is exactly the staged
screenshot the reuse rule forbids, and no automated check can catch it after the fact — that
one is on the editor.

If you want live footage that is also full, the answer is to give the machine real work
before filming, not to reach for a third source.

## Post

- Clips are silent and uncut, six seconds by default; whatever moves in them is the
  product's own.
- Crop and trim freely. Do not composite data that was not on screen.
- Re-shoot rather than retouch: `--shot <id>` is cheap.
- `manifest.json` carries the source for every clip. If you hand clips to someone else,
  hand them the manifest too — it is the only record of which of the two sources they are.

## When a shot fails

The spec fails loudly rather than saving a bad clip:

- **`no sheet row …`** or **`the page never changed`** — the command id in `SHOTS` no longer
  matches `frontend/src/nav/commands.ts`. Fix the id in the spec; the shot list is the source of
  truth for *what* is filmed, `commands.ts` for *how* to reach it.
- **`live footage must not secretly be demo footage`** — a `?demo=1` leaked into the URL, or
  demo mode became sticky. Do not work around it; a live clip that is really demo is the
  failure this assertion exists for.
- **`demo footage must carry the demo notice in frame`** — the notice was made dismissable,
  conditional or subtler. That is a product decision with a marketing consequence; make it
  deliberately, then update this runbook.
- **`is empty — the recorder produced no frames`** — the page closed before the encoder
  flushed, usually a crashed browser. Re-run the single shot.
