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

# what the 60-second script uses: the filled sample first, then the two pages that need real data
node scripts/hud_footage.mjs --source demo --seconds 16
node scripts/hud_footage.mjs --seconds 16 --shot hero
node scripts/hud_footage.mjs --seconds 16 --shot trust-center
```

Playwright boots the real backend itself (`serve.py` on `E2E_PORT`, default 8123), so no hub
needs to be running. Without `--source` a clip shows real data, without `--seconds` it is 6 seconds
long, and without `--shot` all five are recorded. Clips land in `frontend/e2e/artifacts/footage/` —
gitignored, 1920×1080 `.webm`, one per shot, plus `manifest.json` recording what was filmed, the source
of each clip, and the exit code of the last run. A new take of a shot replaces the one before it.

The recorder's browser is not signed in. If your hub asks for a user or admin token, its real pages say
so instead of showing data. Film those by hand, with a screen recorder in your own signed-in browser.

The same commands work in the Windows Command Prompt: the runner starts Playwright with the `node` it
runs on, not through `npx`.

`FOOTAGE=1` is what makes the `footage` Playwright project exist at all; the runner sets it.
Every other project carries `testIgnore: /footage\.spec\.ts$/`, so `npm run e2e`, the PR lane
and the nightly soak never record video even if the flag leaks into their environment.

## The shots

| Clip | Page | On screen | Source | Reached by |
| --- | --- | --- | --- | --- |
| `hero` | *Home*, *Today* | the day, the conversation, the docket | live or demo | opens first, `/v2` |
| `trust-center` | *Trust* | "The record" with "Chain intact"; "Where work ran" with the runs "sent to local runners" | live | Find → *Trust*, `/v2/trust` |
| `governed-autonomy` | *Work*, *Autonomy* | "Morning brief", "Observer log" and "Autonomy mode" | demo | Find → *Autonomy*, `/v2/autonomy` |
| `morning-brief` | *Agents*, *Vision · Knowledge* | "Research queue", "Daily digest" and "Saved" | demo | Find → *Knowledge*, `/v2/knowledge` |
| `strict-local` | *Agents*, *Frigga · Family* | the banner "Local-only space" over the family sample | demo | Find → *Family*, `/v2/family` |

"Page" is the area in the top bar and the page's own name. "On screen" gives the words the page draws,
some of them in capitals. "Source" is where the clip shows them; "Choosing a source" below says why.

Two clip names are older than the pages they film. `morning-brief` films Vision's research page; the
morning brief is in `governed-autonomy`. And `governed-autonomy` shows no approval queue: decisions wait
on Home's docket and under *Work*, *Decisions*.

Navigation goes through the search sheet (the top bar's Find, Ctrl K) and picks each row by its
command id, so it survives a language toggle; the spec proves it arrived by the page's address
and by that page being drawn.

### §6.3, the approved action — recorded by hand

The script films one page at a time and approves nothing, so none of its clips shows an approval being
given. The moment the 60-second video turns on is one real action being approved. Use a file delete: it always waits for you, it needs no model, and it runs after you approve in every approval mode.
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

**`live` is the default and the better shot when the page can show real work.** A live
clip is proof: it shows this build, this data, this moment. Two of the five are worth filming live:

- `hero`, once the machine has a day behind it. Load a local model first: without one, a line across the
  top of every live page says that no language model is loaded.
- `trust-center`, always. The sample is not a real chain, so in demo the page says "A demo sample: this
  is not a real chain" and draws no count of runs. Live, the count appears after the first run.

**The other three need `demo`.** On a real hub *Autonomy* and *Frigga · Family* have no source that fills
them, and they film as "Nothing to show yet". *Vision · Knowledge* can fill only "Saved", and only with the
web search plugin on and a knowledge graph that is not empty. That is the product telling the truth, not
a bug in the capture.

**`demo` seeds the sample data the interface ships with, and it puts the demo notice on screen.** Keep the
notice in frame when you cut. A demo clip with the notice cropped out is exactly the staged
screenshot the reuse rule forbids, and no automated check can catch it after the fact — that
one is on the editor. Look at the sample before you publish it: *Today*, *Autonomy* and *Vision ·
Knowledge* name a real bank, and *Today* and *Frigga · Family* show first names.

If a live page is thin, the answer is to give the machine real work before filming, not to reach for
a third source.

## Post

- Clips are silent and uncut; whatever moves in them is the product's own.
- Crop and trim freely. Do not composite data that was not on screen.
- Re-shoot rather than retouch: `--shot <id>` is cheap.
- `manifest.json` carries the source for every clip, also when the folder holds both kinds. If you hand
  clips to someone else, hand them the manifest too — it is the only record of which of the two sources
  they are.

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
