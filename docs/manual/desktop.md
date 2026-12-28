---
summary: Let Nerva look at a window on your computer, press a button and type in it, step by step after your yes.
pages: /v2/console/operator, /v2/console/host-readiness, /v2/console/desktop-allowlist, /v2/console/kill-switch, /v2/console/decision-inbox
commands: nerva desktop, nerva desktop status, nerva desktop setup, nerva desktop verify, nerva desktop grant, nerva approvals list, nerva approvals accept
settings: desktop.app_launchers, llm.tool_loop_enabled
variables: NERVA_DESKTOP_HOST, NERVA_DESKTOP_ISOLATED, NERVA_UNIFIED_ACTION_API, NERVA_ACTION_KERNEL
tests: tests/test_desktop_operator_h15_3.py, tests/test_h28_desktop_routes.py, tests/test_h28_desktop_host.py, tests/test_desktop_setup.py, tests/test_h044_desktop_grant_verification.py, tests/test_desktop_driver_factory.py, tests/test_desktop_control.py, tests/test_h287_desktop_caller_identity.py
---
# Programs on your computer

When a program has no other way in, Nerva can use its window as you do: read what is there, press a button, fill in a field. This part is young. It does few things and is off as shipped.

## What it does

- **Reads the screen as a screen reader does.** It gets the names of buttons, fields and texts from the system, not from a picture. A screenshot is a step of its own.
- **Presses and types by name.** A step says "click Save", never a place on the screen. Nerva looks for that name again right before it acts. When there is none, or two of them, it does nothing.
- **Asks first.** You see the list of steps and accept it as a whole. If the plan changes after that, it does not run. Only a plan that you send from the app yourself, and that does nothing but read, runs at once.
- **Opens a program on Windows**, out of a list that you fill in. The model can say "editor", but no path and no command.
- **Looks before it starts.** When the text on the screen reads like an order to an AI, no step runs.
- **Stops between two steps.** **Stop all agents**, at the top of every page, refuses each step that has not begun. `/pause` in a chat only keeps the next plan from starting.
- **Says what is missing** on this computer, in order, with the first thing to do, and tries at the end whether it works.

## Example

Ask what this computer still needs. The command changes nothing:

```bash
nerva desktop status
```

On a Linux computer without the libraries it says:

```
desktop operator on linux-x11: not ready

   ok   A graphical session     detected: linux-x11
  STOP  The driver libraries    missing: gi_atspi
   --   An OS permission grant  this platform has no grant for the owner to award
   ok   No elevation mismatch   running unelevated
```

The next one goes through all of it with you. It shows the lines to type for a missing library. On a Mac it opens the page of System Settings where you give a permission, and waits until the Mac reports it. Nerva cannot give it to itself:

```bash
nerva desktop setup
```

At the end Nerva looks once at the buttons and fields in sight and takes one picture, to see that it really can. Nothing of it is kept. To do only that again, for example after an update of the system, use `nerva desktop verify`, or **Look at the screen once** under **Build → Host readiness**.

On a Mac a permission belongs to one program. With the hub running, both commands ask the hub, because the hub is what will use the screen. Without it they speak of your terminal, and say so. A hub looks only while the four lines under Limits are set.

To open a program on Windows, first switch the part on as described under Limits. Then write the program's full path into the setting `desktop.app_launchers`, with doubled backslashes:

```
{"editor": ["C:\\Program Files\\Editor\\editor.exe"]}
```

Then, under **Build → Operator**, choose **launch** as **Desktop action**, write `editor` as **Desktop app id**, and press **add desktop step**, **preview desktop plan** and **submit governed plan**. The request waits under **Work → Decisions**. After your yes, exactly that program starts. Without a path in the setting, Nerva refuses before it asks you.

## Limits

- It needs four lines in the file `.env` in Nerva's folder, and a restart: `NERVA_DESKTOP_HOST=1`, `NERVA_DESKTOP_ISOLATED=1`, `NERVA_UNIFIED_ACTION_API=1` and `NERVA_ACTION_KERNEL=1`. The last one also lets steps that can be undone run without a request. For the model to ask, `llm.tool_loop_enabled` has to be on too.
- With the second line you say that this desktop is one where a mistake costs little, such as a separate session. Nerva believes you and does not check.
- It needs a library for the system in Nerva's own Python environment: `pywinauto` on Windows (and `Pillow` for screenshots), `pyobjc` on a Mac, `PyGObject` with AT-SPI on Linux. With Wayland, the desktop also has to offer a portal for remote control. On a Mac a screenshot also needs `mss`. Nerva installs none of them; `nerva desktop setup` shows the lines.
- It cannot press a key or a shortcut, scroll, or drag. A program that gives its buttons no names cannot be used, and with more than 200 buttons, fields and texts in sight, as on many web pages, Nerva does not click.
- Only Windows opens programs, and only under nine names: `browser`, `calendar`, `editor`, `files`, `mail`, `music`, `notes`, `settings` and `terminal`. Volume, brightness and the screen lock are listed, but nothing carries them out.
- When one step fails, the ones after it are still tried: a text can land in the wrong window. Keep a plan short and read the result.
- What was pressed stays pressed: there is no undo, and a stop does not call back a step that has begun.
- Reading a window and taking a picture were tried on Linux with X11, on a virtual screen. Pressing and typing there, and everything on Windows, a Mac and Wayland, were tried with stand-ins only.

## The desktop app

`nerva desktop` with nothing behind it is something else: it starts the desktop app, a window for Nerva without a browser, and says whether it came up. No installer is published yet; [its page](../../desktop/README.md#start-it-from-a-terminal-h043) says how to build one.

## More

- [Setting it up on Windows](../PLAYWRIGHT_OPERATOR.md#windows-desktop-host-h284)
- [Tasks and approvals](tasks-and-approvals.md)
- [The browser](browser.md), for everything that runs on a page
- [Files, terminal and code](files-and-code.md)
