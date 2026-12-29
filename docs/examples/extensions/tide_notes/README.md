# Tide notes: an extension to start from

Copy this folder, give it another `id`, and change it. It uses nothing of Nerva's code. It adds a tool
(`tide_notes.turns`), a command of yours (`/tide_note`) and an observer of finished tool calls.

| file | what it is |
|---|---|
| `extension.json` | what the extension declares: nothing else of it can ever be used |
| `main.py` | `register()` and one function for each kind of thing it declares |
| `test_extension.py` | your tests; Nerva runs them before it asks for the install |

```console
python -m unittest test_extension                 # in this folder, without Nerva
nerva extensions doctor extension.json            # is the descriptor well formed
nerva extensions api                              # what your code can count on
nerva extensions install .                        # tests it in the sealed container and queues a card
nerva approvals accept 42                         # the number that install printed
nerva extensions consent tide_notes               # what it asks for, and your agreement
nerva extensions activate tide_notes
nerva extensions remove tide_notes                # all of it goes
```

To give it to somebody else, put it in a pack and sign that:

```console
nerva extensions pack keygen publisher.key
nerva extensions pack export tide-pack.json ./tide_notes --sign-key publisher.key
```

They install it with `nerva extensions pack install tide-pack.json --publisher KEY`, where `KEY` is the public
key that `keygen` printed and that you gave them some other way than with the pack.

[Extensions](../../../EXTENSIONS.md) has the whole story: consent, limits, updates, going back, packs.
