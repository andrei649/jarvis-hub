# Your own media backends

A program that Nerva does not know can make pictures or videos, search, speak, listen, browse or run
commands for it. You tell Nerva where the program is. Nerva installs nothing of it, and runs no code
of it inside itself.

**Connect → Integrations → Your own media backends** lists all seven kinds: what is registered, whether
it can be used now, and how one is added. **Who does what** below it lists the backends that come with Nerva as well
([all families](PROVIDER_FAMILIES.md)).

| Kind | What it is | Where you register it |
|---|---|---|
| Pictures | a server on this computer that takes `POST /v1/images/generations` | on that page |
| Videos | a server on this computer that takes `POST /v1/videos` | on that page |
| Web search | an address that answers `GET` with JSON | on that page |
| Speech out, speech in | a program on this computer | Settings → Voice → Command providers. It runs after you approve it, with `NERVA_VOICE_COMMANDS=1` |
| Browser | a Chrome, Edge or other Chromium with a debugging port, or a program that speaks the [browser broker](../agents/core/routers/browser_broker.py) routes | `nerva browser attach --name NAME --cdp http://127.0.0.1:9222` |
| Terminal | another machine with an SSH server | `NERVA_TERMINAL_SSH_HOSTS` in `.env`, with `NERVA_TERMINAL_SSH_KNOWN_HOSTS`, `NERVA_TERMINAL_SSH_HOST=1` and `NERVA_TERMINAL_TARGETS=1` |

## Pictures, videos and searches

Choose the kind, give a name and the address, and for pictures and videos the models it serves.
Registering sends nothing to it.

- **A picture** is asked of it by its name, under Build → Images. When ComfyUI is not set up, a picture for which
  nobody names a program goes to the first one you registered. Pictures need `NERVA_LOCAL_IMAGE_GENERATION=1` and
  `NERVA_ACTION_KERNEL=1`. You approve each one.
- **Searches and videos** go to it after **use for searches** or **use for videos**. The page first says
  what it will receive and at which address. Your yes is written to the audit log.
- **Each video** waits for your yes like any other. The card says that it is your own backend, its address,
  the model, the seconds and the size. It has no price. Videos need `NERVA_ACTION_KERNEL=1` and
  `NERVA_TASK_MEDIATION=enforce`.
- **When it fails**, no other service is asked instead, unless you set `NERVA_WEB_RESCUE=1` for searches.
- **Remove** stops its use at once. A card that you approved before does not run while it is gone. If you
  register the same name with another address, an old yes does not count for it. For a video, an old yes also
  ends when you change the models. A picture that you approved is still made when its address and its model
  are the same.

What is refused:

- An address with a user name, a key or a question mark. There is no field for a key: a service that needs
  one needs a small program of yours in between.
- Pictures and videos from anywhere but `http://127.0.0.1:PORT` or `http://[::1]:PORT`.
- For a search, `http` to anything but `localhost` or an address such as `192.168.1.20` or `10.0.0.5`. A name needs
  `https`, and Nerva reaches it only when it leads to a public address.
- The name of a backend that comes with Nerva, and a name that you used already. There is room for eight
  of each kind.

The list is `media/backends.json` in Nerva's data folder. If it cannot be read, none of them is used, and
a search that you gave to one is refused. It does not go to another service.

## Write one

**Search.** The program below is whole. It needs Python and nothing else. Nerva sends `q` and `count`. It takes the first `count` results with a web address, and at most
1 MB within 30 seconds. `published` may be left out. A redirect is not followed.

```python
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

NOTES = {"tide": ("Tide tables", "https://example.org/tides", "High water at 06:12.")}


class Search(BaseHTTPRequestHandler):
    def do_GET(self):
        asked = parse_qs(urlsplit(self.path).query)
        words, count = asked["q"][0].lower().split(), int(asked["count"][0])
        rows = [dict(zip(("title", "url", "snippet"), NOTES[w])) for w in words if w in NOTES]
        body = json.dumps({"results": rows[:count]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


HTTPServer(("127.0.0.1", 8030), Search).serve_forever()
```

Its address is `http://127.0.0.1:8030/search`.

**Videos.** The protocol is the one of OpenAI's videos.

1. `POST /v1/videos` with `{"model": "...", "prompt": "...", "seconds": "5", "size": "1280x720"}`. Answer
   `{"id": "job-1", "status": "queued"}`. Nerva sends this once.
2. `GET /v1/videos/job-1`, every two seconds. Answer with `status`: `queued`, `pending`, `in_progress`,
   `processing` or `running` while it works, `completed` or `succeeded` at the end. Anything else means that
   there is no video.
3. `GET /v1/videos/job-1/content`. Answer the file: MP4, QuickTime or WebM, at most 16 MB.

The whole job has 15 minutes. A still, a seed, a negative prompt and sound are not sent; asking for one is refused.

**Pictures.** `POST /v1/images/generations` with `{"model": "...", "prompt": "...", "size": "512x512", "n": 1,
"response_format": "b64_json"}`. Answer `{"data": [{"b64_json": "..."}]}` with one PNG of exactly that size, as
`application/json`, within two minutes.

**Speech.** Any program with arguments: `{text_file}` and `{output}` to speak into a WAV, or `{audio}` to print
what was said. Settings → Voice shows an example.

The tests keep a program for each of these outside Nerva's own code: `tests/fixtures/third_party/`.

## Limits

- Tested with small stand-in programs, not with a real renderer or search service.
- A search backend sees every query that goes to it. Nerva cannot know what it does with them.
- Nerva stops asking when you stop a video or it runs out of time. It cannot make the other program stop.
- An extension cannot register a backend: extensions have no network ([Extensions](EXTENSIONS.md)).
