---
summary: Let Nerva open pages, fill in forms and press buttons on sites you name, in a fresh browser or in one that you lend it.
pages: /v2/chat, /v2/console/operator, /v2/console/browser-broker, /v2/console/decision-inbox
commands: nerva browser attach, nerva browser list, nerva browser take-over, nerva browser hand-back, nerva browser stop, nerva browser detach
settings: llm.tool_loop_enabled, system.autonomy_tick
variables: NERVA_PLAYWRIGHT_HOST, NERVA_UNIFIED_ACTION_API, NERVA_ACTION_KERNEL, NERVA_TASK_MEDIATION, NERVA_BROWSER_ALLOWED_DOMAINS
tests: tests/test_h246_attached_browser.py, tests/test_h246_attached_browser_chromium.py, tests/test_h246_plan_after_outside_text.py, tests/test_browser_runtime.py, tests/test_browser_session.py, tests/test_browser_chromium_runtime.py, tests/test_h308_page_preview.py, tests/test_h308_page_preview_chromium.py
---
# The browser

For a page that has to be used and not only read, Nerva can drive Chrome. It writes down the steps, you accept them, and it carries them out in order.

## What it does

- **Plans up to twenty steps under one yes.** Open a page, read a part of it, type into a field, press a button, send a form. The request lists every step, also what would be typed, unless it looks like a password.
- **Works in a fresh browser** without any of your accounts. Its profile is deleted when the plan is done.
- **Works in a browser that you lend it**, where you signed in yourself. The request names that browser and says that every step acts as you. A guest who signs in with the user token cannot ask for it, unless guests share your conversations.
- **Lets you take over.** While you have the lent browser, Nerva does nothing in it and the plan waits. Enter a password or prove that you are a person, then hand it back with a note.
- **Keeps to the sites you named.** When a click leads elsewhere, the plan ends, and nothing of that page goes to the model. A lent browser does load that page; a fresh one does not.
- **Can keep a fresh page open** between two requests, when the next step depends on what the page shows. It closes after five minutes without a step, and after ten in all.
- **Shows you the page.** In a chat, press **Preview** at the top: a picture of the page in the fresh browser after the last step, and its words. From there you can ask to open a page, press a button on it or type into a field, and each is a request that you accept as usual.
- **Can film a run** in a fresh browser, if you tick **Record this run as a video** under **Build → Operator**.

## Example

Install the browser part in Nerva's folder. It uses the Chrome or Chromium that you have. On Windows, write `.venv\Scripts\python` at the start:

```bash
.venv/bin/python -m pip install -r requirements-browser.txt
```

Put this in the file `.env` there, with your own sites after the last `=`, separated by commas, and start Nerva again:

```
NERVA_PLAYWRIGHT_HOST=1
NERVA_UNIFIED_ACTION_API=1
NERVA_ACTION_KERNEL=1
NERVA_TASK_MEDIATION=enforce
NERVA_BROWSER_ALLOWED_DOMAINS=example.com
```

Lend it a browser, and sign in once in the window that opens. Leave the command running:

```bash
nerva browser attach --name work
```

Ask in a chat for something on that site. The request is called "Run approved browser plan in your browser "work"" and shows its steps:

```
step 1:
  │ navigate {"url": "https://example.com/"}
step 2:
  │ extract {"selector": "h1"}
```

To do something by hand first, take the browser before you accept the request, or in the middle of the plan. Then see what waits, and give it back:

```bash
nerva browser take-over work
nerva browser list
nerva browser hand-back work --note "signed in"
```

`list` answers "plan #45, step 0 of 2: waits for you, for 10 more minutes". After the last command, "work is handed back; the plan goes on". The same buttons are under **Build → Browser broker**: **Take over work**, **Hand back work**, **Stop the plan in work**.

Without a model you can put a plan together under **Build → Operator**: **add browser step** for each step, then **Run with approval**. It runs in a fresh browser.

## Limits

- As shipped the browser is off. It needs all five lines above, and `llm.tool_loop_enabled` for the model to ask for it. `NERVA_ACTION_KERNEL` also lets other steps that can be undone run without a request. The [approval mode](tasks-and-approvals.md) has to be **Auto**, or an approved plan fails.
- There is no step that saves a download or attaches a file to a form. A browser that `attach` started refuses downloads, also yours.
- It works with Chrome and Chromium only, and not with sites in your home network.
- A plan ends after two minutes, not counting the time that you have the browser. You have ten minutes to hand it back, or up to 60 with `--minutes`, but a plan waits 20 in all. When a step finds no such field or button, the plan ends there and says at which step. What was done before stays done.
- The preview shows the page after the last accepted step, not live, and only for a fresh browser. A restart of Nerva closes the page; the preview says so and offers to open it again. The picture is kept in memory until ten minutes after the page closed.
- One plan at a time runs in a lent browser, and it cannot be filmed. Filming a fresh one needs a small program more: `.venv/bin/python -m playwright install ffmpeg`.
- The folder of a lent browser holds your sign-ins. Whoever can read it has them. Backups leave it out.
- Some sites refuse a sign-in in a browser that a program started. Start Chrome yourself and use `--cdp` for those.
- The tests drive a real Chrome on pages made for them. No test uses a real site or a real account.

## More

- [The browser, in detail](../PLAYWRIGHT_OPERATOR.md): every option, and the reason a plan ended
- [Tasks and approvals](tasks-and-approvals.md)
- [Search and read the web without a browser](web.md)
- [Programs on your computer](desktop.md)
