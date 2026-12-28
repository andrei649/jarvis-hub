# Video generation

Nerva can make short videos from a text prompt, animate a still image, follow reference
images (xAI), and edit or extend a video it made with xAI. The provider code is Hermes
Agent's own, adopted as it is (`docs/hermes/ADOPT_LANE.md`, "Video generation"); every
request still goes through Nerva's approvals, egress rules and media store.

A program on your own computer that speaks OpenAI's videos protocol works too, without a key or a
price: see [your own media backends](MEDIA_BACKENDS.md).

## Turning it on

Video generation is off until you do two things:

1. **Set a key.** HUD → Connect → **Integrations** → filter **video** → open the
   provider → paste the key. Or set it in `.env`:
   - FAL: `FAL_KEY` (21 model families: Pixverse, Veo 3.1, Kling, Seedance, Wan, MiniMax, …)
   - xAI Grok Imagine: `XAI_API_KEY` (text, image and reference-guided video; edit; extend)
   - DeepInfra: `DEEPINFRA_API_KEY` (name the model, e.g. `Wan-AI/Wan2.1-T2V-1.3B`)
2. **Choose the provider.** Press **use for videos**. A consent card says what the
   provider receives (your video prompts and the images you animate), that its data
   handling is not verified, and that it bills per second. "I understand, use it" writes
   your consent to the audit log and turns the provider on (`JARVIS_VIDEO_PROVIDER`).
   **turn video off** turns it off again. You can also set `NERVA_VIDEO_PROVIDER=fal` in
   `.env` (your own edit; not audited).

It also needs what paid cloud images need: the Action Kernel on (`NERVA_ACTION_KERNEL=1`),
enforced task mediation, and a system profile with heavy features on.

**Test** on a video provider sends nothing: any video request is billed, so the first
video's approval card is the test.

## Making a video

Ask in chat ("make a 5 second video of a red fox running in snow"). The model calls the
`video_generate` tool, which is gated: nothing is sent, and you get an approval card:

- the title names the provider, the model, the seconds and **an upper-bound cost**
  ("up to $0.45");
- the card's payload shows the exact prompt and settings, and `amount` (the same cost,
  counted by the approval policy's money accounting);
- the cost comes from verified list prices only (checked 2026-11-10): FAL Pixverse v6, Veo
  3.1, Kling 3.0 (standard, pro, 4K), Seedance 2.0 and 2.0 Mini, Wan 3.0 and 2.7, MiniMax H3,
  FLUX 3, Happy Horse; xAI `grok-imagine-video` and `grok-imagine-video-1.5`; DeepInfra
  `Wan-AI/Wan3.0-Video` and `Wan-AI/Wan2.6-T2V`. A model, resolution or image-to-video use
  without a verified price is refused (`price_unverified`) rather than guessed. When audio is
  left to the provider it is priced as on, and an unset duration at the model's longest.
- after the run, a price the provider reports (xAI) is recorded next to the estimate; if it is
  higher, the result warns you and the approval policy's daily spend counts the real amount.
- an xAI edit is priced on the length of the video it edits, plus xAI's input-video charge.

Approve it in the Decision Inbox (or with `nerva approvals`). The video runs once on the
autonomy worker. While a conversation is in plan mode the tool is refused; while the
e-stop is engaged no card is created and a running video stops at its next request.

Options the tool takes: `duration` (the provider clamps it), `aspect_ratio`, `resolution`,
`model`, `image` (animate a still: an image Nerva generated, by its id, or the provider's
own media URL), `reference_images` (xAI), `negative_prompt`, `seed` and `audio` (FAL
families that take them), and for xAI `operation: "edit" | "extend"` with
`source_task_id`, the task of an xAI video Nerva made.

Without a chat, a program orders one with `POST /api/media/generate`: `kind: "video"`, `cloud: true`, `prompt` and,
if you like, `model` and `duration` (1 to 30 seconds). It makes the same card. `python scripts/media_acceptance.py
--no-local --video` does that for 5 seconds, waits for your yes and writes down what came back.

### Which service does what

The most a clip of 5 seconds at 720p can cost, from the prices Nerva has checked. "No" is refused before a card.

| Service | From words | From a still image | Following reference images |
|---|---|---|---|
| FAL, Pixverse v6 (its default) | $0.30 | $0.31 | no |
| FAL, other models | $0.30 to $2.10 | $0.51 (Wan 3.0), $0.64 (Kling 3.0); Veo 3.1 makes 4 seconds for $1.61 | no |
| xAI | $0.35 | $0.71 | $0.36 |
| DeepInfra (name the model) | $0.50 to $1.00 | $0.51 to $1.01 | no |
| Your own backend | nothing | no | no |

## A storyboard becomes one video

HUD → Build → **Creative** → **Render a storyboard**. Each scene has a length, and shows either a picture or clip that Nerva
keeps (by the id in the media gallery or under a picture on the Images page) or a new clip made from your words. For a new clip you can name a picture to animate or, with xAI, pictures
to follow. Press **ask for the video**.

- **Checked first.** Nerva names what cannot be made before you are asked for anything: a missing picture, a clip shorter
  than its scene, a price it does not know, ffmpeg that is not installed.
- **One yes for each new clip**, on the same card as in a chat, with the most it can cost. A service makes certain lengths
  only; Nerva orders the shortest one that fills the scene and uses its first seconds.
- **One yes for the render.** Its card comes when every clip is there and names each file. ffmpeg on this computer makes the
  video: nothing is sent, and nothing is published.
- **Transitions:** `cut`, `dissolve` (0.5 s) and `fade` (1 s) blend one picture into the next, `fadeblack` (1 s) goes through
  black, `wipe` and `slide` (0.5 s) come from the right. Both scenes run during a transition, so the video is that much
  shorter. A transition longer than one of its two scenes is refused.
- **The clips keep their sound.** Captions are not written into the picture; the page shows them as subtitles.
- The video is 1280×720, 720×1280 or 720×720, lasts at most 180 seconds and has at most 16 MB. The page plays it, the media
  gallery lists it with `NERVA_MEDIA_CATALOG=1`, and the export files on the same page can be made from it.
- When you decline a clip, or one fails, the render stops and says why. **Continue** asks again for that one only. What was
  paid for is kept and is not ordered twice, also after a restart.

### Which plan a video came from

A plan on the same page has a name (`plan-…`) and one record for each of its five stages, each linked to the one before. The
name changes when any stage changes. **make a video of these scenes** under a plan fills the form with its scenes; you only
give each its picture or clip. You can still change them.

The video is kept with the name and the records of its plan. Its row on the page says **each stage matches the plan**, or
names the stages that were changed after it. **check its files** reads the video and the file of each scene and names each
that is gone or is another file. A storyboard that you typed yourself names the plan of its own scenes. A video from before
plans were kept names none.

### From a program

`POST /api/creative/render` takes `title`, `aspect`, and `scenes` with `seconds`, `transition`, `caption` and either `source`
or `prompt`, `image`, `references`, `model`. Add `brief`, what you sent to `POST /api/creative/plan`, to name that plan.
`GET /api/creative/render/{id}` answers the state and, under `provenance`, what still matches.
`POST /api/creative/render/{id}/continue` asks again.

## Where the video goes

The file is kept only if it is an MP4, QuickTime or WebM of at most 16 MiB. It lands in the media
store and the media gallery (kind `video`); open it from the gallery or
`/api/artifacts/<id>/blob`. The task result names its catalog id and size.

## What can go wrong

- `video_provider_not_chosen` / `credential_not_configured` — step 1 or 2 above.
- `video_too_large` — the file was over 16 MiB; ask for fewer seconds or a lower
  resolution.
- `video_host_not_admitted` — the provider tried to hand the file out from a host Nerva
  does not allow for it; nothing was fetched.
- `video_timeout` — the job did not finish in 15 minutes.
- `unknown` — the request reached the provider and then something broke. Nerva never sends
  it again (it may have been billed); ask again for a new video.
- `video_backend_unreachable` — your own backend does not answer. Start it and ask again.

## Limits

- Tested against stand-ins only; no live video was generated. A live test of all three ways is a storyboard with xAI of three
  new clips of 2 seconds: one from words, one that animates a picture, one that follows pictures. It costs at most $0.58.
- No OpenRouter video provider (its Hermes plugin needs Hermes's own credential resolver).
- DeepInfra has no live model list in Nerva: name the model (and the duration).
- The provider manifests ship disabled; choosing a provider is what lets its requests out.
- FAL's 2× upscale pass and Hermes's managed (Nous subscription) FAL gateway are not used.
- A local file the model names is never read or sent; only images Nerva generated are.
