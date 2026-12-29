---
summary: Boards with diagrams, tables, calculators and drafts that you open, change, compare and export, and simple 3D models for Blender.
pages: /v2/workshop, /v2/artifacts, /v2/chat
variables: NERVA_BLENDER_EXECUTABLE, NERVA_WORKSPACE, NERVA_BINARY_ARTIFACTS
tests: tests/test_workshop_studio.py, tests/test_workshop_preview.py, tests/test_workshop_handoff.py, tests/test_f55_workshop_diagram_families.py, frontend/src/workshop-studio/WorkshopCalculator.test.tsx, frontend/src/test/blender-export.test.tsx, tests/test_blender_export.py, tests/test_workspace_workshop_publications.py
---
# The Workshop

A chat scrolls away. A board in **Build → Visual Workshop** stays: it holds the things that you and Nerva work on, with the versions of each.

## What it does

- **Keeps your work as cards on a board.** A card is a flowchart, a table with charts, a text, code, a checklist or a note. You can write one yourself with **Add card**. You can pin cards and link one to another.
- **Makes a card from a description.** Say what you want under **Visual AI Co-Creator**, and a model on this computer writes it. A longer text, or one from a cloud model, comes from a chat: under a reply choose **More → Open reply in Workshop**.
- **Changes the part you point at.** Choose the whole card, some lines, a row of a table or a box of a diagram. Nerva shows its proposal, you tick the changes you want, and the rest of the card stays.
- **Compares and restores.** **History & review** puts two versions beside each other, holds your comments in the margin, and brings an old version back as the newest one.
- **Makes small calculators that work.** You describe the inputs and the results, type numbers, and see totals and a chart. **Download offline calculator** saves it as one web page that opens without Nerva.
- **Works from your sources.** Attach a text file, a note or a passage to a board, and the model gets it with your request.
- **Makes simple 3D models** in a chat, shows them, and saves them as a Blender project.
- **Changes two ready-made 3D scenes**, a robot and a house, under **Memory → Saved replies → Open 3D workshop**. You change colours and sizes, and download a file that Blender opens.

**Memory → Saved replies** is the shelf beside it: answers that you saved with **⬒ save**, and what agents put there. **Open in Workshop** turns one into a card.

## Example

A budget that you can use, and give to somebody else:

1. Open **Build → Visual Workshop**, press **New board**, write a title and press **Create board**.
2. Load a model in LM Studio or Ollama. Under **Visual AI Co-Creator** choose **Interactive preview** and write "Build a budget calculator with income, rent, what is left, and a chart." Press **Co-create with AI**.
3. A card with number fields appears. Type 6000 for the income and 1500 for the rent, and the result for what is left shows 4500.
4. Press **Save inputs as new version**. **History & review** compares it with the first one.
5. Press **Download offline calculator** and send the file.

A 3D model, in a chat: open **Options**, press **Make editable Blender model**, write "a garden lamp with a square foot", and send. Under the reply choose **More → Review Blender model**. You see the shape with its number of faces. **Download Blender project** gives you `Nerva model.blend`.

## Limits

- Nothing gets a public address. A board goes to others as a file (**Import or export a board**), as text (**Copy board Markdown**), or to named people inside [Nerva Workspace](workspace.md), after an administrator approves it. You can end their access, but not take back a copy they downloaded.
- The Workshop builds no websites and runs no program code. A code card shows code. An interactive card has number fields, sums, counters and buttons that show or hide text; it reaches no network and no files. For real programs see [Files, terminal and code](files-and-code.md).
- **Co-create with AI** does not use a cloud model, and one answer has room for about 700 words. A small model may write a card that does not pass the check. Nerva then refuses it and says so.
- A source is a `.txt`, `.md` or `.csv` file of at most 8,000 characters, with 24,000 on one board. For Word and Excel see [Documents](documents.md).
- **Deep research** asks no model and does not search the web. It picks the lines of your sources that share words with your question, and says where each one stands.
- The download needs Blender on the computer that runs Nerva. On a Mac, or when Blender came from an app store, write the full path of the program into `NERVA_BLENDER_EXECUTABLE`. The model describes plain shapes without colours, textures or movement. An existing `.blend` file can be inspected but not changed.
- There is room for 50 boards, 60 cards on a board and the last 50 versions of a card. An answer saved on the shelf keeps its first 4,000 characters.
- Files of other kinds on the shelf, such as a picture or a recording, need `NERVA_BINARY_ARTIFACTS=1`.

## More

- [Documents](documents.md): change a Word or Excel file on a board
- [Pictures and videos](pictures.md)
- [Your notes in Obsidian](obsidian.md): save a card as a note
- [The web](web.md): sources from the internet
