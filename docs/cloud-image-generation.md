# Make a picture with a service

**Build → Images** can ask a picture service for one picture at a time, each after your own yes. A picture made on
this computer with ComfyUI stays the default ([LOCAL_IMAGE_SETUP.md](LOCAL_IMAGE_SETUP.md)). Choose a service and a
model, write the exact prompt, and open the request in **Work → Decisions** to approve, reject or defer it. The card
shows the paid operation with its prompt and options. A change needs a new request. **Watch image task** on the card
leads back to the picture without asking the service again.

| Service | What it needs | Can change a picture of yours |
| --- | --- | --- |
| OpenAI | `OPENAI_API_KEY` | with the `gpt-image-2-…` models, from up to 16 pictures |
| Codex sign-in | the ChatGPT sign-in of the Codex program | as above |
| FAL | `FAL_KEY` | with the models that have an editing form |
| OpenRouter | `OPENROUTER_API_KEY` | yes |
| Krea | `KREA_API_KEY` | no; up to ten pictures as examples of a style |
| xAI | `XAI_API_KEY` | yes |
| DeepInfra | `DEEPINFRA_API_KEY`, and the list of its models, which you fetch once with a yes | no |

[Settings for pictures](IMAGE_CONTROLS.md) lists what each service and model takes, and the page has a field for each.

A service answers only when three more things hold: the Action Kernel is on, task mediation is enforced
(`JARVIS_ACTION_KERNEL=1`, `JARVIS_TASK_MEDIATION=enforce`), and the system profile allows heavy features. When
something is missing, nothing is sent and the page says what. Nerva stores no key for you here and makes no trial
request.

A program sends an authenticated request to `POST /api/media/generate` with `kind: "image"`, `cloud: true` and
`prompt`. `backend` names the service (`openai` when it is left out, `openai-codex`, `fal`, `openrouter`, `krea`,
`xai`, `deepinfra`) and `model` one of the models that `GET /api/media` lists for it, each with its settings under
`controls`. Options that a service does not know are refused, and so is an address of your own.

Known secrets in the exact prompt are screened through the existing broker before queue persistence and again before dispatch. A changed result or failed screening refuses the request; it never silently rewrites the approved prompt.

HTTP 202 contains `reason: "approval_required"` and a task ID; it is not an artifact success. Approve that exact task through the existing owner approval flow. The queued payload binds the prompt/options and a random configuration generation, never the API key. Changing the credential or adapter invalidates pending approval. The worker uses the existing signed one-use execution permit, rechecks authority immediately before dial, and sends a single POST without redirects or retries. This is a potentially billed operation only after approval.

The admin-guarded `GET /api/media/generation-tasks/{id}` returns the existing image task projection. A ready artifact can be read through the user-guarded generated-image route. Validated pixel data is stored under the canonical generated-media root; provider metadata is discarded. A transfer is limited to 24 MiB and 180 seconds; the validated output is limited to 16 MiB and the approved dimensions.

With `JARVIS_MEDIA_CATALOG=1`, completion adds one stable cloud catalog record, readable and exportable through the existing gallery. Catalog finalization may recover locally after interruption; it never repeats a provider call. A finalized record intentionally removed from the catalog is not recreated by polling. With catalog opt-in off at completion, no catalog prompt record is created.

**Cancel this picture** takes back a request that waits or is approved, and then nothing is sent or charged. A request that the provider already has is not taken back there: Nerva closes the connection and does not fetch or keep the picture, and the page says that it may still be charged. A cancelled Krea job is not offered for **Resume saved job**. When a picture did not come, **Ask again with the same settings** makes a new request with an approval of its own. **How this was made** tells the provider, model, words, settings, sources and approval of a picture. The same three are `POST …/cancel`, `POST …/again` and `GET …/provenance` under `/api/media/generation-tasks/{id}`, for the owner only.

A refusal by the provider is shown as failed, and so is a provider that could not be reached at all, where nothing was sent. A crash, timeout or uncertain provider response after dispatch is not automatically replayed: the durable attempt marker preserves uncertainty. Queue completion alone is not proof of a usable image. A new generation requires a new explicit request and approval; do not delete attempt records to retry an ambiguous submission. Error responses omit provider exception text and response bodies.

Verification used an injected HTTP transport and isolated test storage, including actual guarded routes, signed worker approval, generated-artifact retrieval and ZIP export. No live or billed provider call was made. `python scripts/media_acceptance.py --no-local --provider openai` is the live test: it asks for one paid picture, waits for your yes under **Work → Decisions**, and checks the file that comes back. The cloud HUD uses the same guarded API and artifact reader; **Stop watching** stops observation only. Gallery recording remains opt-in.
