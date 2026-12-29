---
summary: A separate web page where the people of a company ask questions about its documents, each in their own department, with a model on the company's computer.
settings: llm.lm_studio_url, llm.ollama_url
variables: NERVA_WORKSPACE, NERVA_WORKSPACE_MAX_UPLOAD_MB, NERVA_WORKSPACE_MAX_CONCURRENT_LLM, NERVA_WORKSPACE_OCR, NERVA_WORKSPACE_KILLABLE_EXTRACTION, NERVA_WORKSPACE_SSO_HEADER
tests: tests/test_workspace_integration.py, tests/test_workspace_foundation_setup.py, tests/test_workspace_documents_isolation.py, tests/test_workspace_assistant_api.py, tests/test_workspace_approvals_engine.py, tests/test_workspace_foundation_audit.py, tests/test_workspace_llm.py, tests/test_workspace_reports_runs.py
---
# Nerva Workspace for a company

Nerva Workspace is a page of its own at `/workspace/`, with accounts for the people of a company. It is a pilot, and it is off as shipped.

## What it does

- **Gives each person an account.** An administrator invites them with a personal link that works once, within 72 hours. They choose a password and see only their own departments.
- **Knows three roles.** A **Member** asks questions, adds documents and runs reports. An **Approver** also decides the requests of their departments. An **Administrator** manages people, departments and settings, and sees every department.
- **Answers from the company's documents.** The **Assistant** looks in the documents of the department and in those for the whole company. Each number in an answer opens the passage it came from.
- **Reads what you upload**: PDF, Word, Excel, PowerPoint, CSV, text and Markdown.
- **Writes reports** when you ask, every day or every week, and keeps each one.
- **Asks a second person.** To send an e-mail or show something to the whole company needs the yes of somebody else; only an administrator shows something to everybody at once. A request that nobody decides ends after seven days.
- **Keeps the model on your own computer.** The policy **Local model only** is on as shipped. The label at the top of every page says **Local** or **Cloud**.
- **Keeps a log.** An administrator sees who signed in, uploaded, asked and approved, and **Verify chain** shows whether anybody changed the log later. It names the conversation and the length of a question, not its words. **Usage** counts people, questions, documents and rated answers.

## Example

Start a model in LM Studio or Ollama. Put this line in the `.env` file of Nerva (`nerva config env-path` says where it is) and start Nerva again:

```bash
NERVA_WORKSPACE=1
```

Open `http://127.0.0.1:8080/workspace/` on the same computer. The page opens in Romanian or English, whichever your browser asks for. You can change it at the top.

1. The page asks for a setup code. It is in the file `setup-code.txt`, in the folder `business` of Nerva's data folder. The file is there once the page has been opened. Type the code, the name of the company, your name, e-mail and a password of at least 12 characters. **Default language** is for the people you invite. Press **Create the workspace**. The list **Getting started** then has **Test the model**.
2. Under **Documents**, press **Choose files** and take a file `leave.md` with the line "Every employee has 25 days of paid leave a year." It becomes **Ready**.
3. Under **Assistant**, ask "How many days of paid leave do I have a year?" The answer says 25 days and ends with a small 1. Press it and you read the line in the document.
4. Under **Administration → Users**, press **Invite user** for the first colleague. Without an e-mail server you copy the link and send it yourself.
5. **Administration → Audit** now shows the setup, the upload and the question. Press **Verify chain**: "The audit chain is intact".

## Limits

- It is a pilot for one company on one computer. How many people it carries was never measured. The tests and this example used a stand-in for the model; how good real answers are depends on your model.
- The search looks for words, not for meaning. A question in other words than the document finds less. An answer can still be wrong, so open its source.
- A scanned PDF has no text to find. To read scans you install Tesseract and its two helpers, and set `NERVA_WORKSPACE_OCR=1` and `NERVA_WORKSPACE_KILLABLE_EXTRACTION=1`. Check numbers from a scan on the page itself.
- People on other computers can sign in only over `https`. You set up the name, the certificate and the proxy yourself. Let the proxy publish only the pages of Workspace, not your own Nerva. It has no connection to accounting, stock or customer programs.
- Nobody reads another person's conversations on the page, not even an administrator. But an administrator reads every document, and whoever runs the computer can reach all the files.
- A cloud model answers only if an administrator chooses **Allow approved no-training cloud**, and only at a provider that is recorded as not training on your text.
- Workspace knows nothing of your own chats, memory or agents. **forget me…** in your own Nerva does not delete its data; the nightly backup includes it.

## More

- [Backup, update and recovery](backup.md)
- [What it runs on](../COMPATIBILITY.md)
- [Models on this computer](../local-models.md)
- [What leaves this computer](local-and-cloud.md)
- [The switches of Workspace](../FLAGS.md#nerva_workspace)
