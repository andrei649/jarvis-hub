---
summary: Ask about a picture or about your screen, make and change pictures on this computer or with a service, and order a short video.
pages: /v2/chat, /v2/console/images, /v2/console/screen-reflex, /v2/console/media-gallery, /v2/console/integrations, /v2/console/decision-inbox, /v2/console/creative
commands: nerva config env-path
settings: llm.tool_loop_enabled, llm.gpu_handoff
variables: NERVA_VLM_BACKEND, NERVA_VLM_MODEL, NERVA_LOCAL_IMAGE_GENERATION, NERVA_COMFYUI_CHECKPOINT, NERVA_MEDIA_CATALOG, NERVA_VIDEO_PROVIDER
tests: frontend/src/test/composer-images.test.tsx, frontend/src/test/screen-reflex-panel.test.tsx, frontend/src/test/images-panel.test.tsx, tests/test_h520_image_ingest.py, tests/test_image_generation_api_flow.py, tests/test_image_edit.py, tests/test_h598_image_control.py, frontend/src/test/images-control.test.tsx, tests/test_h515_gpu_handoff.py, tests/test_h312_media_acceptance.py, tests/test_cloud_image.py, tests/test_hermes_video_generation.py, tests/test_h516_creative_render.py, frontend/src/panels/storyboard-render.test.tsx, tests/test_h517_third_party_backends.py
---
# Pictures and videos

Nerva can look at a picture or at your screen and answer questions about it, when you give it a model that can see. With a program on your computer, or with a service, it also makes pictures. Short videos need one of the two as well.

## What it does

- **Answers questions about pictures.** A message in a chat takes up to eight. Before you send, Nerva names the place that will see them. If that is not this computer, you tick a box first.
- **Removes what a camera wrote into a photo**, such as the place, before the photo is kept or sent, and turns it the right way up.
- **Looks at your screen once, when you ask.** Ctrl+Shift+X (⌘⇧X on a Mac) works on every page of Nerva. The answer appears over the page, and the picture is not kept.
- **Makes pictures on this computer** with ComfyUI, or with a service: OpenAI, FAL, OpenRouter, Krea, xAI or DeepInfra.
- **Makes room on the graphics card.** For a picture made on this computer, Nerva unloads the chat model of LM Studio or Ollama and loads it again after. A chat question asked meanwhile waits, and the answer says how long. With a card that holds both, switch off `llm.gpu_handoff`.
- **Changes a picture that it made.** You say what should be different and how much, or draw a rectangle so that only that part changes.
- **Stops when you say so.** **Cancel this picture** works while a request waits, is approved or is being made. ComfyUI ends the job. A provider that already has the request may still charge for it, and the page says so.
- **Says how a picture was made.** Under each one, **How this was made** shows your words, the service and model, the settings, the pictures it started from, and when you approved it.
- **Lets you ask again.** When a picture did not come, one button makes the same request once more. It waits for your yes like the first.
- **Orders a short video** from FAL, xAI or DeepInfra, when you ask for one in a chat. The card that waits for your yes names the seconds and the most it can cost.
- **Joins pictures and clips into one video.** Under **Build → Creative**, **Render a storyboard** takes scenes from your media gallery, or new clips that a service makes from your words, with transitions between them. The video is made on this computer. Each new clip needs a yes of its own, and so does the video. It names the plan it came from, and what was changed since.
- **Works with a picture or video program that Nerva does not know.** Give its address and its models under **Connect → Integrations → Your own media backends**.
- **Asks before each one.** You approve the exact text and size, and one yes makes one picture or video.

## Example

First, a model that can see. Load one in LM Studio and put two lines in the file `.env` (`nerva config env-path` says where it is). `MODEL` is its name in LM Studio. Restart Nerva.

```bash
NERVA_VLM_BACKEND=lmstudio
NERVA_VLM_MODEL=MODEL
```

A question about a picture: in a chat, press **Attach**, then **Images…**, and choose the picture. Write "What does the sign say?", wait until Nerva names the model that will see it, and press **Send**. The question and the answer stay in the chat. Nerva keeps the picture on this computer for up to 7 days. **Use previous image** shows it again, with **Clear saved images** beside it.

A question about your screen: press Ctrl+Shift+X, and choose a window in the list that the browser shows. You read what is on it, under "Read by the vision model on the Nerva server".

A picture made on this computer: start ComfyUI, add these lines and restart Nerva. `CHECKPOINT` is the file name of a model that ComfyUI has.

```bash
NERVA_LOCAL_IMAGE_GENERATION=1
NERVA_COMFYUI_URL=http://127.0.0.1:8188
NERVA_COMFYUI_CHECKPOINT=CHECKPOINT.safetensors
NERVA_ACTION_KERNEL=1
```

Under **Build → Images**, write "a blue boat on a lake" and press **Propose image**. Approve the card under **Open Decision Inbox**. Stay on the page or come back to it: it shows the picture, with **Download PNG** and **Edit this image**.

To check the whole way at once, run `python scripts/media_acceptance.py`. It asks for one picture and one change of it, waits for your two yeses and says which checks held.

## Limits

- Without a model that can see, Nerva says "Vision model unavailable" and does not send the picture. As shipped none is set.
- Making pictures and videos is off as shipped. Nerva installs neither ComfyUI nor a model, and a graphics card with too little memory gives an error, not a picture. The model has to be a single `.safetensors` file; those that come in several parts do not work.
- A picture made on this computer has 512 by 512 points unless you type a width and a height, up to 1024. The box **2× bicubic upscale** doubles that, without adding detail.
- A picture may have up to 4 MB in a chat. Damaged and moving pictures and HEIC photos from a phone are refused, with the reason.
- The screen is read only by a model on this computer. The key works while a page of Nerva is in front, not in other programs, and the browser asks each time what to show.
- Only pictures that Nerva made can be changed, not your own photos. Changing one part needs ComfyUI.
- A cancelled picture stays cancelled: one that still comes from the service is not fetched. An older ComfyUI can only end the job that it runs at that moment.
- For a picture from before this was kept, **How this was made** says what was not recorded.
- A service needs a key, signed approvals (`NERVA_TASK_MEDIATION=enforce`) and usually money. It gets your text, and for a change also the picture. The making of pictures and videos with services was tested with stand-ins, never with a real account.
- A video from a storyboard lasts at most 180 seconds and needs `ffmpeg` on this computer, which Nerva does not install. Captions stay beside it as subtitles.
- A video may have up to 16 MB. Nerva brings no program that makes videos: you choose a service under **Connect → Integrations** with **use for videos**, or register a program of your own there. Then switch on `llm.tool_loop_enabled` to order one in a chat, or order it as a scene of a storyboard.
- The gallery lists new pictures only with `NERVA_MEDIA_CATALOG=1`. Without it, download each picture while the page shows it.
- A model can misread a picture. Check numbers, names and small print yourself.

## More

- [Make pictures on this computer](../LOCAL_IMAGE_SETUP.md)
- [Make pictures with a service](../cloud-image-generation.md)
- [Settings for pictures](../IMAGE_CONTROLS.md): what each service and model takes
- [Your own media backends](../MEDIA_BACKENDS.md): programs on this computer for pictures and videos
- [Make a video](../video-generation.md): keys, prices, storyboards, what can go wrong
- [Pictures and files you send](../INBOUND_MEDIA.md): photos and videos from Telegram
