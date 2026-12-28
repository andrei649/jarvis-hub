# Nerva in a container

One container holds the whole of Nerva, and one volume holds what is yours. You need Docker with
Compose 2.24 or newer and a checkout of this repository.

| You have | Compose file |
|---|---|
| Linux, or Docker Desktop 4.34+ with *Enable host networking* on | `docker-compose.quickstart.yml` |
| Docker Desktop for Windows or macOS without host networking | `docker-compose.windows.yml` |
| Linux, and you want Qdrant, Neo4j, n8n and the coordinator as services of their own | `docker-compose.yml` (its hub is the service `jarvis`, not `nerva`) |

Write the file you chose into `.env`, in the folder of the compose files, so that you need not repeat it. Without
this line `docker compose` takes `docker-compose.yml`:

```bash
echo "COMPOSE_FILE=docker-compose.quickstart.yml" >> .env
```

`docker-compose.yml` does not start without a `.env`. `docker-compose.windows.yml` needs `NERVA_USER_TOKEN` and
`NERVA_ADMIN_TOKEN` in it: two long random texts that you make up. Without them the hub refuses to start.

## The dashboard

```bash
docker compose up --build -d          # build and start; it comes back with Docker after a restart of the computer
docker compose ps                     # "healthy" when it answers
```

Open <http://127.0.0.1:8080/v2>. Only this computer reaches it. For a phone or a second device read
[PHONE_ACCESS](PHONE_ACCESS.md); do not open the port to the network yourself.

## The terminal

The `nerva` command is in the container. It runs there as the account that owns your data, never as root:

```bash
docker compose exec nerva nerva chat -i                    # an interactive chat
docker compose exec -T nerva nerva chat -z "What is due today?"   # one question, one answer, for scripts
docker compose exec nerva nerva status
docker compose exec nerva nerva doctor
docker compose exec nerva nerva approvals list
```

With Nerva stopped, `docker compose run --rm nerva nerva …` runs a command in a container of its own. Do not run
`python scripts/…` through `docker compose exec`: that runs as root and leaves files that Nerva cannot open.

## What stays

Everything that is yours is in the volume, which the container sees as `/data`: settings, chats, memory, stored keys,
skills you added, your own texts for the agents, and in `/data/.config/jarvis` the key that opens the backups. All the
rest belongs to the image and is replaced at each update. `docker compose down` keeps the volume.
**`docker compose down -v` deletes it, with the backups and their key.**

To keep the data in a folder that you see, write a file `docker-compose.mine.yml` and name both files in `.env`
(`COMPOSE_FILE=docker-compose.quickstart.yml:docker-compose.mine.yml`; on Windows with `;` between them):

```yaml
services:
  nerva:
    volumes:
      - ./data:/data
```

Then set `PUID` and `PGID` in `.env` to your own numbers (`id -u` and `id -g`), so that the files are yours. Root (0) is
refused. An existing volume is not copied into the folder: move with a backup, as below.

## Settings

- The lines of `.env` beside the compose file are the environment of the hub. After a change run `docker compose up -d`.
  They are not copied into the image, and neither is anything else that git does not keep.
- `JARVIS_HOST`, `JARVIS_PORT` and `JARVIS_HOME` are set in the compose file, and a line in `.env` does not change them.
  Another port, with host networking:

  ```yaml
  services:
    nerva:
      environment:
        JARVIS_PORT: "9000"
  ```

- What you set in the app or with `nerva config set` is in the volume.
- A second, separate Nerva is a second project with a port of its own (`docker compose -p work …`), not a named profile:
  a profile lies beside the data folder, which is outside the volume.

## The log

```bash
docker compose logs -f nerva                # live
docker compose logs --since 1h nerva
```

Docker keeps the last 50 MB, in five files. The log goes with the container. For a log file in the volume, which
`nerva logs` then reads, switch on `system.log_to_file` and restart.

## Backup and restore

Nerva makes a backup each night at 3:20, and by hand:

```bash
docker compose exec nerva nerva backup create --label "before the update"
docker compose exec nerva nerva backup list
```

The backups and their key lie in the same volume as your data. Copy both to another disk; one is of no use without the
other. Here into a folder beside the checkout:

```bash
mkdir ../nerva-saved
docker compose cp nerva:/data/backups/. ../nerva-saved
docker compose cp nerva:/data/.config/jarvis/backup.cipher.key ../nerva-saved/
```

The keys that sign the logs are not in a backup either. If you use the [Workspace](business/PILOT_GUIDE.md), copy
`workspace_audit.key` from the same folder as well, and put it back with the other two: without it a restored Workspace
accepts no changes on another computer.

**Restore while Nerva runs.** The first command makes a card and says its number, the second accepts it: put that number
in place of the 1, or accept it in the app. Within about a minute Nerva restarts itself in the same container, with the
state of the backup:

```bash
docker compose exec nerva nerva backup restore ARCHIVE
docker compose exec nerva nerva approvals accept 1
```

**Restore while it is stopped**, for example because it does not start any more:

```bash
docker compose stop
docker compose run --rm nerva nerva backup restore ARCHIVE --confirm RESTORE
docker compose up -d
```

Both save the present state first, and `nerva backup list` shows it as `prerestore`. Stored keys and sign-ins are not
brought over by these commands; the box "Check to replace them" on **Settings → Backup** does that.

**On another computer**, or after the volume was lost: start Nerva there, put the two files back, then restore as
above. The first line makes the two folders, the last gives the files to Nerva's account:

```bash
docker compose exec nerva nerva backup create
docker compose cp ../nerva-saved/ARCHIVE nerva:/data/backups/
docker compose cp ../nerva-saved/backup.cipher.key nerva:/data/.config/jarvis/
docker compose exec nerva chown -R nerva:nerva /data/backups /data/.config
```

## Update

An image is replaced, not changed, so Nerva's own updater refuses in a container and says this:

```bash
docker compose exec nerva nerva backup create --label "before the update"
git pull --ff-only
docker compose up --build -d
```

To go back, check out the earlier version, build it the same way and restore that backup. A release also pushes an image
to `ghcr.io/andrei649/nerva`; as long as `docker pull` answers `denied`, it is not public and you build it yourself.

## Stop and remove

```bash
docker compose stop                   # Nerva finishes what it is saying, 20 seconds at most
docker compose start
docker compose down                   # remove the container; the data stays
```

## A model on this computer

With host networking, Ollama and LM Studio on this computer are where Nerva looks for them: `127.0.0.1:11434` and
`127.0.0.1:1234`. With `docker-compose.windows.yml` the computer has another name inside the container; write in `.env`:

```bash
NERVA_OLLAMA_URL=http://host.docker.internal:11434
NERVA_LM_STUDIO_URL=http://host.docker.internal:1234
```

## Limits for the container

In `docker-compose.mine.yml`. The model runs outside, so this is only Nerva itself: about 250 MB when it is idle, and more
while it reads long documents. Docker ends the hub when it goes over `mem_limit`:

```yaml
services:
  nerva:
    mem_limit: 2g
    cpus: 2
    pids_limit: 512
```

## More programs in the image

Do not install into a running container: the next update takes it away. Build an image on top. `Dockerfile.mine`:

```dockerfile
FROM nerva
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*
```

```bash
docker build -t nerva . && docker build -t nerva-mine -f Dockerfile.mine .
docker compose up -d --no-build
```

```yaml
services:
  nerva:
    image: nerva-mine
    build: !reset null
```

Leave out a `USER` line: the image starts as root only to hand your folder to the right account, and gives root up
before Nerva starts.

## What a container cannot do

- It has no microphone and no loudspeaker of this computer. Voice in the browser page works.
- It does not see your screen, your programs or your files. A folder it may read has to be named under `volumes:`.
- **forget me…** also erases the skills you added and your own texts for the agents, because they are in the volume.
  Settings and keys stay.
- The one copy that **forget me…** makes in case it was a mistake lies in the container, not in the volume: it is gone
  after the next `docker compose down` or update.
- It has no Docker of its own, so scripts, catalogue skills and extensions that run in a sealed container do not run.

## When something is wrong

| What you see | Why, and what to do |
|---|---|
| The container starts again and again, and `docker compose logs nerva` has a line that begins with `Refusing to` | the configuration is refused. Docker cannot know that trying again is useless; it waits up to a minute between two tries. Correct what the message names and run `docker compose up -d` |
| `Staying stopped: restart the container to try again.` | five starts in a row ended in a crash. The five causes stand above it. Afterwards `docker compose restart nerva` |
| A backup or a file `cannot be read (Permission denied)` | a command ran as root. `docker compose exec nerva chown -R nerva:nerva /data` |
| `another hub … is running on /data` | two containers on one volume. Stop one |
| `unhealthy` | the hub does not answer. `docker compose logs --tail 50 nerva` |

`python scripts/container_acceptance.py` goes through this page against your own Docker, with a project of its own that
it removes afterwards. Starting, stopping and restoring of every other way to run Nerva: [SERVICE_LIFECYCLE](SERVICE_LIFECYCLE.md).
