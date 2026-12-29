# Local image generation (Hermes HA-4i)

Nerva can propose one image through the existing `image_generate` ToolRPC and
Decision Inbox. An owner must approve the exact request before the worker submits
it to a local ComfyUI instance. The feature is disabled by default. This delivery
does not install ComfyUI, start a service, download weights, enable the feature or
prove generation on the owner's GPU.

## Owner configuration

Use an already installed ComfyUI instance and a compatible checkpoint present in
its `models/checkpoints` directory. The fixed workflow uses the standard
CheckpointLoaderSimple, CLIPTextEncode, EmptyLatentImage, KSampler, VAEDecode and
SaveImage nodes. Models requiring a different workflow (for example separate
text encoders or diffusion loaders) are outside this slice. Configuration:

```dotenv
JARVIS_LOCAL_IMAGE_GENERATION=1
JARVIS_COMFYUI_URL=http://127.0.0.1:8188
JARVIS_COMFYUI_CHECKPOINT=your-checkpoint.safetensors
JARVIS_ACTION_KERNEL=1
```

The endpoint must use HTTP, a literal `127.0.0.1` or `[::1]` host and an explicit
port. DNS names, remote/LAN endpoints, credentials, paths, query strings,
fragments, proxies and redirects are refused. Checkpoint names are bounded
basenames ending in `.safetensors`; neither a request nor a model can select a
backend URL, checkpoint, workflow or output path. A loopback listener itself is
owner-managed trusted infrastructure; ComfyUI must not be configured to proxy
this fixed workflow to a remote provider.

The Action Kernel must be enabled and bound, and the active system profile must
permit heavy features. A missing/incompatible model or insufficient GPU memory is
a generation failure, never a success placeholder.

## The graphics card: the chat model steps aside

LM Studio or Ollama keeps the chat model in the memory of the graphics card, and a
picture needs that memory. Around one approved picture Nerva does this:

1. It waits until no local model is answering, up to two minutes, and as long for a
   model that Nerva is loading just then. When the time is over, the picture is not
   started, and the page says so.
2. It unloads what LM Studio and Ollama on this computer list as loaded, and checks
   that each is gone. Embedding models are small and stay.
3. It sends the picture to ComfyUI. A chat question asked meanwhile waits, and the
   answer says how long it waited. It goes ahead after half of its own time limit;
   the server then loads the model beside the picture, which can fail for lack of
   memory. Models in the cloud do not wait; one that Ollama passes on is known by its
   tag (`cloud` or `-cloud`).
4. It has ComfyUI free its memory (`POST /free`) and loads the same models again, with
   the context size they had. An Ollama model keeps the time it had left; an idle limit
   (TTL) in LM Studio is not kept. A model that used some of the tenth of the ordinary
   memory that Nerva leaves to the system at any other load gets it again. When another
   program took that memory meanwhile, the model is not loaded and the page says so.
   The picture shows once this is done.

This also happens when the picture fails or is stopped, and at the next start when
the hub was ended in between. When ComfyUI's answer was lost or the hub was ended, the
reload waits up to two minutes for ComfyUI's queue to be empty.

A model that does not unload stops the picture before anything is sent, and so does a
ComfyUI that does not answer. When Nerva may not control the server (`llm.control_enabled`
off, or LM Studio without its `lms` program), or the server does not say what is loaded,
the picture is made with the chat model still loaded, and the page says that too.

The switch is **Settings → Unload the chat model for a picture made on this computer**
(`llm.gpu_handoff`, on as shipped). Turn it off when your card holds both: pictures then
start at once. Another program, or a second hub, that uses the same LM Studio or Ollama is
not seen; its answer can be cut off.

**Queue mediation:** image proposals authorize and enqueue the identical
canonical `tool.rpc` tuple: title `Tool 'image_generate' via RPC`, payload
`tool=target=image_generate`, full normalized arguments and server binding,
with the active origin and any taint retained. Only the image executor accepts
that tuple; ordinary `toolrpc.*` tools retain their existing contract. No
registry aliases or protected kernel changes are required.

Both `off` and `enforce` use the production kernel bridge and require durable
human approval. Under `enforce`, the existing queue issues its signed receipt
and private dispatch permit, and the image guard revalidates the current
receipt, exact task fingerprint, policy and expiry before submission. Missing,
revoked or changed evidence refuses execution. `hold` continues to refuse
image intake and execution. Mediation modes are never reduced to make a task run.

## Propose, approve, retrieve

The existing generic model tool loop offers `image_generate` to the operator
owner under its normal profile. The loop itself remains subject to its existing
enable setting. Inbound and unattended tool profiles do not gain actuation by
default. HUD V2 also offers **Build → Images** for the instance owner:
write the exact prompt, choose **Propose image**, then approve that task in the existing
Decision Inbox. Images uses 512 × 512, 20 steps and a seed chosen at proposal time, unless you
type other values ([all settings](IMAGE_CONTROLS.md)).
The Inbox displays the prompt and settings; changing a bound image proposal requires
rejecting it and making a fresh proposal. Other task editing is unchanged.

The panel distinguishes configured/unprobed, waiting for approval, queued, generating,
refused and uncertain states. Its admin-only `GET /api/media/generation-tasks/{task_id}`
returns only validated state and artifact metadata. A successful task is fetched through
header-authenticated PNG transport, then previewed/downloaded from a revocable browser
blob URL; credentials, host paths and backend URLs are not put into links. Reads are
bounded and abortable. **Stop watching** stops observation; the server job may continue.
**Cancel this picture** stops the picture itself (below).
A lost proposal response is uncertain and is never automatically resubmitted.

Closing the Console or refreshing clears its prompt/task state and preview. Use
**Existing image task ID** to resume a known task without creating another. This is an
instance-owner view, with no new conversation isolation or persistent image gallery.
Native image presentation remains open as H18.27.

An authenticated API client can also propose the same task:

```http
POST /api/media/generate
Content-Type: application/json

{"kind":"image","prompt":"O barcă albastră pe lac","seed":7,"width":512,"height":512,"steps":20}
```

The response is HTTP 202 with `ok:false`, `reason:"approval_required"` and the
durable `task_id`; it does not mean an image exists. Approve that task in the
existing Decision Inbox. Omitting seed chooses one at proposal time. Width and
height must be 64–1024, multiples of 64; steps 1–40; seed 0–2^63−1. Batch size is
one, sampler Euler, scheduler normal, CFG 7 and denoise 1. Prompt length is
1–4000 characters. Thumbnail, video and cloud generation are not implemented by
this backend; the pre-existing cloud queue behavior is unchanged.

The completed task result contains an opaque artifact ID and a relative URL
`/api/media/generated/{artifact_id}`. That endpoint uses the existing user guard,
serves validated PNG bytes with `no-store` and `nosniff`, and accepts no host
path. Artifacts live in `media/generated` under the configured Nerva data root
(`JARVIS_HOME` and the existing data-path resolution). The optional media catalog
still requires `JARVIS_MEDIA_CATALOG`; without it no catalog prompt history is
added. The approval queue itself necessarily stores the proposed prompt.

`GET /api/media` reports `local_image.configured` and `reachable:null`. It reads
configuration only; it does not probe ComfyUI or claim model/GPU readiness.

## Check your own setup

With the hub running, `python scripts/media_acceptance.py --receipt receipt.json` asks for one picture and for a change of
it in one rectangle. You approve both cards. It then checks that the change is a new picture, that every point outside the
rectangle is as before and that the first picture is untouched, and writes down what became of the chat model. It cannot
approve anything itself. If the hub asks for a token, set `NERVA_ADMIN_TOKEN` first.

## Approval and failure behavior

The server records the proposal's task ID, title, complete payload, origin, risk tier,
agent and backend/runtime fingerprint before returning the task ID. Execution
requires the exact human-approved running row and a second Action Kernel check.
DENY, an absent/invalid verdict, missing proof or an exception refuses execution.
As with FileTools, QUEUE can proceed only because that exact durable human
approval already exists; the verdict is not rewritten and risk, taint and
inbound origin are retained. Editing request bytes or changing backend settings
requires a new proposal and approval. Changes to the image runtime or ComfyUI
adapter source require a restart and invalidate old image bindings. This
fingerprint covers those two modules and backend configuration, not the whole
Git revision or every coordinator helper.
Previously queued `toolrpc.image_generate` proposals require a new request and
approval; their kind, receipt or binding is never relabeled or migrated.

Before the single POST, an exclusively created, flushed attempt record in
`media/image_approvals` consumes the approval. It doubles as durable pre-effect
audit and prevents concurrent calls or a process restart from resubmitting.
Missing/unwritable records fail closed. Do not delete these records to retry a
task: create and approve a new proposal after reconciling ComfyUI's job history.

The runtime allows 120 seconds total, with bounded individual requests and
response sizes. It never retries submission. After a timeout, a lost response or a
crash, ComfyUI may still finish its job; Nerva preserves the consumed marker and
reports uncertainty. Finished artifacts that were not retrieved by Nerva need owner
reconciliation in ComfyUI. When no connection to ComfyUI could be made, or ComfyUI
refused the job (a model file that is not there), nothing is running, and the page says so.

## Cancel, ask again, and where a picture comes from

**Cancel this picture** (`POST /api/media/generation-tasks/{task_id}/cancel`, owner only) takes
back a request that waits or is approved. It does not count as your refusal of what was asked.
For a picture being made, Nerva writes a marker beside the approval first; every check of the
picture reads it, also after a restart and in another process. Then it looks in ComfyUI's
queue for the job it sent. A waiting job is taken out (`POST /queue`). A running one is ended with
`POST /interrupt`, which names the job; an older ComfyUI ignores the name and ends what runs at
that moment. Nerva sends it only after the queue listed this job as the running one, and looks up to
ten seconds whether the job is gone. When it is not, or the job's number was never known, the page
says that ComfyUI did not confirm it. The picture is not kept in any case, but a file that
ComfyUI had already saved stays in ComfyUI's own output folder. A configured local images API has no
way to end a job: Nerva closes the connection. The chat model is loaded again after that, as
after any picture. A picture that was made before you pressed is kept, and the answer says so.

**Ask again with the same settings** (`…/again`) copies the request of a task that ended without a
picture into a new one, with an approval of its own. Nothing is sent by pressing it.

**How this was made** (`…/provenance`, or `GET /api/media/generated/{artifact_id}/provenance`) tells
the words, service, model, settings, sources with their SHA-256, who asked, and who approved when.
`media/image_origin` keeps one record for each picture, with ids, names and digests; the words stay in
the task. A record that is missing, damaged or for other bytes is not used: the answer then says
that the origin was not recorded.

History/JSON is bounded to 1 MiB, image bytes to 16 MiB. HTTP compression is
refused. PNG framing, CRC, bounded pixel decompression, dimensions and scanlines
are checked. This first backend accepts standard noninterlaced 8-bit grayscale,
RGB and alpha variants, including uncompressed metadata for Romanian prompts;
palette/interlaced/animated PNG and compressed metadata are refused. Output is
staged, flushed and published without replacement through an atomic hard link;
filesystems without hard-link support fail closed. Existing artifacts are never
overwritten on an ID collision.

## Verification and rollback

Focused tests use a mocked HTTP transport with the real ComfyUI protocol, queue,
worker, bound Action Kernel bridge, authenticated approval and artifact routes
in both `off` and `enforce`; `hold` is explicitly refused. They exercise negative
authority changes, concurrent/restarted execution, timeout/cancellation, hostile
response paths, current receipt/policy/expiry changes after worker dispatch,
final-guard revocation, redirects, compression, invalid/oversized PNG and write errors.
`tests/test_h515_gpu_handoff.py` and `tests/test_h312_media_acceptance.py` run over real loopback sockets, with a
stand-in that answers as ComfyUI's server does. No real image was generated by these tests.

Unset `JARVIS_LOCAL_IMAGE_GENERATION` to stop new proposals/execution, or revert
the single delivery PR. Existing generated files remain readable through the
guarded endpoint while it is installed. Preserve approval/attempt records when
restoring or migrating the queue; they are part of its replay protection.
