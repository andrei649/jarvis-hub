---
summary: Ask about a Word, Excel, PowerPoint or PDF file, take an answer away as an Office file, and change one passage or cell in a copy.
pages: /v2/chat, /v2/artifacts, /v2/workshop, /v2/console/local-docs
commands: nerva config env-path, nerva config set
settings: llm.tool_loop_enabled, channels.max_inbound_media_bytes, local_docs.folders, memory.recall_enabled
variables: NERVA_FILE_TOOLS, NERVA_FILE_ROOTS, NERVA_BINARY_ARTIFACTS, NERVA_WORKSPACE_KILLABLE_EXTRACTION, NERVA_WORKSPACE_OCR, NERVA_WORKSPACE_OCR_LANG
tests: frontend/src/test/composer-attachments.test.tsx, frontend/src/test/local-docs-panel.test.tsx, tests/test_settings_without_a_row.py, frontend/src/test/composer-office.test.tsx, frontend/src/test/office-export.test.tsx, frontend/src/test/artifacts-paging.test.tsx, tests/test_h198_artifact_types_and_previews.py, frontend/src/workshop-studio/OfficeFileEditor.test.tsx, tests/test_canvas_office_edit.py, tests/test_office_edit.py, tests/test_pptx_document_reader.py, tests/test_file_read_h444_documents.py, tests/test_workspace_ocr.py, tests/test_h444_same_document_everywhere.py, tests/test_h536_visual_gaps.py, tests/test_h576_tool_and_app_agree.py, frontend/src/test/composer-documents.test.tsx
---
# Documents

Nerva reads the text of your files and answers questions about them. It saves an answer as a Word, Excel or PowerPoint file, and changes a file of yours in a copy, so the original stays as it was.

## What it does

- **Takes a whole file into a chat.** **Attach → Whole file** takes a PDF, an Office or OpenDocument file, an EPUB, RTF or text file. The agent gets its text. Up to eight files fit in one message. They stay with that chat for 30 days at most, under **Files kept in this chat**, where you can send one again or delete it.
- **Or only a passage.** Choose a document or a text file under **Attach → Files**. You see its text by page, sheet, slide or cell, with what the text leaves out, pick the part you want to ask about, and only that part goes to the agent. Nothing is kept.
- **Keeps a folder of documents ready.** Under **Memory → Local documents** you name a folder on the computer Nerva runs on and press **index**. Nerva reads its files into the search in its memory, on this computer.
- **Reads whole files in the folders you allow**, when you switch that on (see the example). An agent opens PDF, Word, Excel, PowerPoint, OpenDocument, EPUB, RTF and notebook files there, part by part or only the pages you ask for, with tables and the notes under slides. You can also name one in a message: `@file:"/data/papers/contract.pdf"`.
- **Says what it could not read**, to you and to the agent: pages without text, garbled pages, pages or slides that are a picture, comments and formulas without a result, and where a long text was cut.
- **Writes an answer as a file.** Under a reply, **More** has **Download Word** and **Download PowerPoint**. A table has **Download Excel**. If the table holds formulas, **Download Excel with formulas** keeps the ones Nerva can calculate.
- **Changes one place in a copy.** You name the exact text, or the cell. The styles and the rest of the file stay, and formulas that use a changed cell get their new result.
- **Shows the change before it is made.** In the [Workshop](workshop.md), **Office files** on a board keeps one file, as the original and as the changed copy. You press **Review edit**, look, then **Apply to copy**. Both stay in the browser you use.
- **Keeps what you saved on the Artifacts page.** Saved replies, links, tables and pictures stand there, newest first, in pages of 24; press a type, such as **images** or **notes**, to see that one alone. With `NERVA_BINARY_ARTIFACTS=1` in `.env` you can attach pictures, PDFs, sounds and videos there too: a picture shows itself, **Show text** shows what a PDF says, and **Save attachment as…** puts the file where you choose.
- **Reads files sent on [Telegram](telegram.md)**: the same kinds.

## Example

A small budget in Excel: B2 holds 40, B3 holds 12, and B4 holds `=SUM(B2:B3)`, which shows 52.

1. In a chat, press **Attach**, then **Files**, and choose the file.
2. You see the sheet as a table. Press **Edit a copy**, write `B2` under **Cell (A1)** and `55` under **New value**, and press **Download edited copy**.
3. To ask about the same sheet, press **Attach shown text**, then **Done reviewing**. Write "Which item costs the most?" and press **Send**.

In the copy B2 is 55 and the total is 67. Nerva says "Edited copy downloaded. Original file and selected passage are unchanged."

To let an agent read the files in a folder by itself, put these two lines in the file `.env` (`nerva config env-path` says where it is), switch on `llm.tool_loop_enabled` (`nerva config set llm.tool_loop_enabled true`), and restart Nerva:

```bash
NERVA_FILE_TOOLS=1
NERVA_FILE_ROOTS=/data/papers
```

Then ask "Read contract.pdf in /data/papers and list the dates in it."

## Limits

- A document may have up to 8 MB under **Files**, a text file 1 MB, a whole file 10 MB, and a file in a folder that an agent reads 50 MB.
- Of one whole file the agent gets the first 64,000 bytes of text, and 128,000 from all files of a message. The app says so before you send. A file without text, such as a scan, is refused with the reason.
- A chat finds what is in a folder of **Local documents** only with `memory.recall_enabled` on. A file that changed later is read again when you press **index** again.
- One look shows 12,000 characters of one part, and 32 pages, sheets or slides. **Next page** reads on, and **Show other parts** takes a range such as `33-64`. Word, RTF and OpenDocument texts have no numbered pages. From a file sent on Telegram, the model gets the first 8,000 characters.
- A chat does not read scanned pages, but says which they are. You can send [a picture](pictures.md) of one page to a model that can see. Only [Nerva Workspace](workspace.md) recognises the text of scans, on this computer, when `NERVA_WORKSPACE_KILLABLE_EXTRACTION` and `NERVA_WORKSPACE_OCR` are on and Tesseract is installed (on Windows, its own text recognition can stand in). Check amounts and codes against the page.
- An edit replaces one passage inside a paragraph, one cell that already holds something, or text on one slide. It does not move paragraphs, add pictures or change a design. Merged cells and files with macros are refused. To put a formula in a cell, or to change one, use the box **Safe formula** in the Workshop.
- Changes are not kept as a list of versions. There is the original, the last copy, and what you download.
- A Word file from an answer has headings, lists, tables and bold text. Other formatting stays as plain characters. An Excel file takes up to 1,001 rows. There is no download as PDF, and an agent cannot put an Office file in a folder by itself.
- Files with a password or macros, Apple files, and the old formats `.doc`, `.xls` and `.ppt` are not read. The refusal says which format to save the file in.
- The passage you send goes to the model that answers. If that is a cloud model, it leaves this computer.

## More

- [Files, terminal and code](files-and-code.md): the folders an agent may use, and changing text files
- [Pictures and files you send](../INBOUND_MEDIA.md)
- [What leaves this computer](local-and-cloud.md)
