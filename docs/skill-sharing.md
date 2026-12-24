# Share a skill with your other hubs or with an organisation

[Skill versions](skill-versions.md) · Desktop Connect → **Device sync** · `nerva sync`

A skill you share is offered to the other hub. It is installed there only after the owner of
that hub has read it and approved it. Off by default: it needs `JARVIS_E2E_SYNC=1`.

## Between your own hubs

Set the same `JARVIS_E2E_SYNC_KEY` on each hub, and either one shared folder
(`JARVIS_E2E_SYNC_DIR`) or the other hub's address:

```sh
nerva sync peer-add laptop https://hub.example.com --token   # asks for that hub's user token
nerva sync skill team-brief --enable                        # an installed skill is sent when you name it
nerva sync push
```

Plain `http` is accepted with a token only for `localhost` or an address of your own network
(for example `http://192.168.1.20:8080`). A LAN host is reached by its address, not by a name.

### Send the skills you use, without naming each one

```sh
nerva sync used on        # off by default; the answer lists what the next push takes
nerva sync status         # `skill_decisions`: each installed skill, goes or stays, why, and its counts
```

With it on, the counts of this hub decide about a skill you did not name. One that was used here
goes. One that was only read, never touched, is stale or archived, or comes with Nerva stays.
Your word about one skill (`--enable`, `--disable`) always comes first. When the counts cannot be
read, nothing goes that you did not name. A skill that still waits for your review, or that runs
only in the sandbox, stays even when you named it. The counts themselves are never sent, and an
organisation's mirror gets only what you propose to it.

On the receiving hub:

```sh
nerva sync pull
nerva sync offers
nerva sync review ID      # every file whole, what it asks for, its licence, what it replaces
nerva sync approve ID     # shows the review again and asks; --replace when one is installed
nerva sync reject ID      # not offered again; `reconsider ID` undoes that
```

### Take a skill back

A [skill made from a document](SKILL_AUTHORING.md#make-one-from-a-document) can be withdrawn. The next push here tells your other hubs, and the next pull there takes the copy they got from this hub out of use, also one that was edited there. Its files stay and wait under Pending Skills; an offer nobody decided yet is dropped. The owner of that hub can approve it again, and that decision stays until you withdraw the skill once more.

Until a hub pulls, it knows nothing of this. Nerva does not push or pull on its own.

## With an organisation

The mirror is a folder every member can reach, or a hub that holds it. It has a key of its
own, which is not your device key.

```sh
nerva sync org-join "Example Team" --author "Ops Desk" --folder /mnt/team-skills
nerva sync skill team-brief --org --enable
nerva sync push
```

Proposing a skill puts it in the mirror. Each member approves it on their own hub; there is no
central approver, and an approval on one hub decides nothing for another. The skill then shows
`[org-shared: by Ops Desk]` in front of its description. The author is the name the proposing
member gave: anyone who holds the organisation's key can write any name.

## What to know

- A skill is named by its content (`sha256:…`). Each file travels once, encrypted, and the
  receiver recomputes the address. You approve that address and nothing else.
- An approval passes the `skill.install` and `skill.generation` checks of the action kernel, and
  the same package check every install gets. A package it finds dangerous cannot be approved; the
  review names the file and line.
- A skill whose name belongs to another folder here is refused until you rename or remove one.
  A replaced skill is copied to `skill-update-backups` first. The change is in the skill ledger
  too, where it can be undone; what comes back may wait for your review again.
- Not sent: a skill that waits for your own review, one over 1 MB or 200 files, and one where a
  file, a file name or the recorded source holds something that looks like a key, or an address with a
  password in it (`https://name:password@host` as an example is fine). The push names each and the reason.
- A decision is about the skill's content in that folder: the same skill is not offered again when it
  comes over the other way, your devices or the organisation.
- Turning a share off stops further sending. It does not remove the skill from a hub that
  already installed it. To stop it on your own hubs too, [take it back](#take-a-skill-back). For an
  organisation, withdrawing it here takes your proposal out of the mirror with the next push; a
  member who installed it keeps it until they withdraw it on their hub.
- `nerva sync org-leave`, or joining another organisation, takes back what you proposed. When the
  mirror cannot be reached, or sync is off, the reply says that it may still be there.
- A received skill you edited stays as you left it: only another version is offered again.
- `nerva skills snapshot export` is something else: it writes a list of your catalog and tap
  skills and your taps to a file. It does not carry a skill you wrote yourself; sharing does.
- To offer a skill to people outside your own hubs, publish it to a GitHub repository by pull request:
  [Publish a skill to a GitHub repository](skill-versions.md#publish-a-skill-to-a-github-repository).
