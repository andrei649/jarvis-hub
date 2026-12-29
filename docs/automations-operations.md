# Inspect and maintain scheduled jobs

## Verify an approved goal

With Company mode enabled, open **Company Room** at `/v2/console/company-room` in the desktop app. Choose **propose a goal**, enter the goal, list each planned step and say how anyone would know it is done. The same text works after `/goal` in Chat and with `nerva goal propose`:

```
Prepare the quarterly brief
step: research: gather the Q3 figures
step: draft: write the brief to brief.md
verify: file contains: brief.md :: Total
verify: gate: check_brief.py
attempts: 3
```

Nothing runs until you accept the card in the decision inbox, and each step asks again on its own. Word every step differently: two steps that read the same refuse the goal.

### Checks the hub looks at itself

| `verify:` line | Holds when |
|---|---|
| `file exists: <path>` | the file is there |
| `file contains: <path> :: <text>` | the text is in the file |
| `file sha256: <path> = <64 hex>` | the file has exactly these bytes |
| `json value: <path> :: <key.subkey.0> = <value>` | the JSON file has this value there |
| `gate: <script.py>` or `gate: <script.py> :: <folder>` | your script exits with 0 |
| `plan tasks completed` | every planned queue task finished successfully |

- Paths are read inside the folders in `JARVIS_FILE_ROOTS`. The card shows the full path, and later changes to that setting do not move the check. A link that appears later or a file that cannot be read does not hold. A file over 8 MB can only be checked with `file exists`.
- A line that starts like one of these forms but is not complete refuses the goal and says why. Any other line stays words. Nothing can establish words, so they prevent automatic success. Keep them when you want to review the result yourself.
- The card you get back also says which file checks already hold before any work. Such a check could pass on an old result.
- `plan tasks completed` says nothing about the quality of a result. A task marked done with an error, a refusal, a simulated result or no work does not count.
- `/subgoal file contains: brief.md :: Total` adds a check to a running goal. A gate cannot be added that way.

### Gates: your own script decides

A gate is a Python file in the hub's `scripts` folder (`<data>/scripts`), the same place and limits as a scheduled script: at most 2,000 bytes, and no reference to another script file. It needs the governed local terminal (`JARVIS_TERMINAL_TARGETS`, `JARVIS_TERMINAL_LOCAL_HOST` and `JARVIS_ACTION_KERNEL`) and runs in the first folder of `JARVIS_TERMINAL_LOCAL_ROOTS` unless you name another one inside those folders. It has 60 seconds.

- The script is read once, when you propose the goal. Its whole source is on the card, and exactly that source runs. Editing, weakening or deleting the file afterwards changes nothing. To use a new version, propose the goal again.
- Only the script is frozen. Files it reads or programs it starts are taken as they are at that moment.
- Every run of a gate asks for your approval like any other terminal command. It is asked for only after the steps have finished and the cheaper checks hold. If you decline it, or three requests for it expire without an answer, the goal fails.
- All gates must pass before the goal can be judged. Only your own words can add one: a goal text from a model or another program is refused if it contains a gate.

### Start a program and wait for it

A `run:` line is a step that starts a program on this computer, such as a build or a long download:

```
Build the site
run: npm run build :: /srv/site :: 90 min
verify: file exists: /srv/site/dist/index.html
verify: plan tasks completed
```

- The folder and the minutes may be left out: it then starts in the terminal's first folder and has an hour, and at most a day. The card shows the exact command, folder and limit, and the start asks for your approval once more when it is due.
- While the program runs, the goal waits. It spends no step and asks no model, and Company Room says which program it waits for.
- The step is done when the program ends by itself with exit code 0. Any other end is a failed step, which another attempt may start again.
- Stopping the goal ends the program with everything it started. So does the end of the goal, the program's own time limit, the emergency stop and a hub that stops.
- One plain program per line: pipes, `&&` and redirections need a shell, which the terminal never runs. Put them in a script.
- What it prints is under [Background programs](SESSION_COMMANDS.md#processes--programs-that-run-in-the-background-h302).

It needs the governed local terminal, like a gate.

### A goal that comes back

An `every:` line makes the goal a standing one:

```
Send the weekly figures
every: monday at 9
step: draft: write the figures of the week to figures.md
verify: plan tasks completed
```

- You approve it once. The card says when it repeats, on your clock, and approving it opens no run yet. Any time that a [scheduled job](#inspect-and-maintain-scheduled-jobs) understands will do, such as `every: weekdays at 8`, `every: 2 hours` or `every: 0 9 1 * *`, at most 24 times a day.
- Each time, a new run opens with the steps, checks and budget of the card. Its steps ask for your approval like those of any goal.
- A run works for the hours of its budget (8h, as the card says) and is over 24 hours after it opened. Waiting for your answer uses those hours too, apart from the first few minutes of each request. If you answer after the budget's hours and before the 24 are over, that one step is still done and the run then ends without its check.
- A request you did not answer by the end of its run costs that run and not the goal. The run stops, its request leaves the decision inbox, and the next time opens a new run. `/goal status` says that the time ran out.
- A time that comes while the run before it still works, or still waits for your answer, is left out, and the job's history says so. An hourly goal therefore waits up to 24 hours for one answer.
- `/goal status` shows when it is next due and how the last run went. `/goal pause <id>`, `/goal resume <id>` and `/goal stop <id>` hold, release and end it; stopping also ends the run that works now. **Company Room** lists it under **Goals that repeat**, and the Jobs page shows its history and can run it now.
- To change its steps or its time, stop it and propose it again.
- Every run looks at the same files, so a file check can hold because of what an earlier run left.

### Attempts: working again while a check fails

`attempts:` is a number from 1 to 5. Without it, the hub allows 3 when it can look at every check and at least one is about a result, and 1 otherwise. The card says which.

When the steps are finished and a check does not hold, the attempt is closed on the run's record and the steps that failed are asked for again, or the last step when none failed. The new request says which checks failed, and quotes what a failing gate printed. The checks, the budget and the deadline stay as you approved them. `/goal status` and Company Room show the attempt and what was unmet.

A goal ends as:

- **succeeded**: every check held. The judge looks again before it settles.
- **failed**: a check does not hold and there is no further attempt. It was the last one, you declined a step or a gate, a check is only words, or too few steps are left in the budget.
- **stopped**: you stopped it, or a time or step budget ran out. The reason is on the run.

A stop or a pause always comes before another attempt, also after a restart. Stopping a goal cannot undo work already done. When a run ends, for whatever reason, the next sweep takes the requests it still had open out of the decision inbox. A step you had already accepted is not taken back: inspect it in the queue.

### What is pinned

Nerva pins a fingerprint of the approved goal when the run opens. Every sweep, the verifier and the judge read the approval again. Changing it, even with a replacement fingerprint, prevents success. Keep the approval and task records available. Older approvals keep their original meaning, and runs already settled keep their verdicts. The hub does not judge the quality of a text or invent new steps.

## Run one task in the background

In a saved desktop Chat, open **Background work** (**Activitate în fundal**) beside the message box. Choose a local agent, enter a plain instruction and select **Start background task**. Try “List the decisions in this conversation.” Leave the hub running. You can work in a different conversation while you wait.

* In Chat, `/bg List the decisions in this conversation` queues one turn with Jarvis. `/bg status` and `/bg cancel` answer at once, even while a reply or the task itself is running. A new `/bg` instruction waits for the running reply. If you cancel while it waits, it does not start, and says so.
* Each saved conversation can have one queued or running task alongside its recurring instruction. The turn waits for an idle conversation and uses its history. The model runs locally. Tools can use the network and change files or external services.
* The owner sees active tasks and notices beside the composer. Visible Chat windows check about every 15 seconds. The list shows up to 50 recent conversations plus the selected one. Refresh the list if a request was interrupted.
* Choose **Refresh saved messages** to read the result in the current chat, or **Open conversation** to read another chat in a separate window. Your draft stays in the original window. Several results can share a notice. **Dismiss notice** clears that notice without deleting messages. A review stays visible even if a later reply succeeds.
* **Cancel background task** targets the selected run. An in-flight tool can still finish. Check the conversation and any external effects before repeating work. Archiving cancels queued work. A turn already underway can finish.

Queued tasks survive a restart. If the hub stopped during a turn, Nerva avoids replaying it automatically. Check what happened, cancel any stranded running task and decide whether to start again. Dismiss the review when done. A turn that has shown no sign of life for two minutes after its hub stopped is marked **interrupted** once a hub runs again. Notices appear inside desktop Chat. Native mobile has no equivalent panel.

### From Telegram

The owner can send the same commands in a direct Telegram conversation. `/bg List the decisions in this conversation` queues the task. The local model's reply is sent to that chat, under the line “Background task finished.”, and saved in the conversation. The reply leaves this machine through Telegram, like any other answer there.

* The task uses that conversation, so your next ordinary message waits for it, and is answered “still working” after three minutes. `/bg status`, `/bg cancel`, `/btw` and `/agents` do not wait.
* If the task fails, or the hub stopped during it, the chat gets one short notice with the reason. It contains no conversation text. If you started a new conversation first, the task does not run and the notice says so.
* Nerva checks the owner, the direct conversation and the cancellation again just before sending. A send that Telegram did not confirm is not repeated. Review it in **Background work** on the desktop.
* This needs separate channel sessions (**memory.cross_channel_sessions** off). Groups, guests and other channels cannot use it. Queued work waits if the Telegram connection is not up yet after a restart.

### See what is running

`/agents` in desktop Chat or in the owner's direct Telegram conversation lists running background tasks, chat turns, sub-agents, scheduled jobs, approved tasks, goals and open code sessions, each with its age. A job is listed whether its schedule or you started it, and as **waiting** while its script waits for approval. The list leaves out instructions, goal texts and conversation titles. It does show the names of your scheduled jobs. A reminder, or a job whose name repeats its own instruction, appears by its id and type; `/jobs` shows the names. Generation started from other screens, such as Workshop, is not listed. `/agents stop bg-1a2b3c4d` cancels a background task from any conversation, and `/agents stop <sub-agent id>` stops a sub-agent. Manage a job from **Scheduled jobs**, a goal with `/goal`.

When background sub-agents have ended (a delegation, or `/review`), their results are written into the conversation that started them, as one message for the group: in the chat on Telegram too, and marked in **Background work** on the desktop. It waits for the conversation to be idle, and up to a minute for others of the same conversation that still run. Each result is given once: one that you or the agent asked for first (`/delegations collect`) is not written again, and a stop or a crash of the hub in between neither loses nor repeats it. A result longer than 8,000 characters (less when several arrive together) is cut, and the message says so; **Sub-agents → retained child jobs → result** shows all of it. One made from your private notes or bank figures is only named, because a conversation does not keep those.

A sub-agent that was at work when the hub stopped is reported as cut off, about a minute and a half after its last sign of life at the earliest. It is not started again by itself, because nobody knows what it had done. `/delegations resume <id>`, or **resume once** in the retained child jobs, continues it one time: with the task, the tools, the answer format and the model it had, and told which tools the first run had called. Its result arrives like any other. One that was stopped at its time limit, or because it did nothing for too long (**When a stalled sub-agent stays that way** set to stop), can go on once in the same way.

Work started outside a conversation, by a guest or by another sub-agent has no notice. `/delegations` still lists it.

## Repeat an instruction in the same conversation

Open a saved desktop Chat and choose **Options → Scheduled jobs → This conversation: recurring instruction**.
In Romanian, open **Opțiuni → Sarcini programate** and find **Această conversație: instrucțiune recurentă**.

1. Try a short conversation about a project. Enter “Summarize what changed in this conversation since the last update.” Choose a local agent, one minute and one run for the first trial. Review and confirm.
2. Keep the hub running. The first turn becomes due one interval after confirmation. A busy chat waits. Other work can delay dispatch. Missed intervals produce at most one catch-up turn.
3. Use **Refresh recurring instruction** to check the next run, remaining attempts and any reason for a pause. Watch **Background work** for a saved reply or a review notice. Choose **Refresh saved messages** in Chat to read the reply. Your unsent draft stays in the composer.
4. Pause or clear the instruction to prevent future runs. A claimed turn can still finish. Resume starts a fresh interval and keeps the count. To replace the prompt, clear it and review a new one.

The owner can also type `/hb every 30m Rezumă deciziile noi din această conversație. --times 3` in a saved Chat or a private Telegram conversation. The command starts the instruction immediately with Jarvis selected. The first reply waits for the interval. Use `/heartbeat status`, `/hb pause`, `/hb resume` or `/hb clear` there. A Telegram instruction requires the original active direct conversation with separate channel sessions. The reply goes to the same chat, and to the same topic when the chat has topics. It rechecks the owner and destination before sending text. A reset, expiry or unavailable adapter can pause delivery.

Each saved conversation can have one plain instruction of up to 2,000 characters, every minute to every 24 hours, for 1–100 attempts (default 10). These are ordinary owner turns. They use local model routing and the conversation's history. Tools can have side effects and use the network. Telegram sends the result to that conversation. Use a calendar job below for a specific clock time or separate delivery destinations.

The instruction survives a normal restart. Archiving pauses it. Reopening requires an explicit resume. A fork starts without it. Safe mode leaves it dormant. A due turn that encounters emergency stop, a policy refusal, or an unconfirmed save pauses for review. A long delay can exhaust the time allowance (the planned intervals plus one day from start or resume).

**After an interruption**, inspect the conversation and any external effects before resuming. Nerva counts an attempt before dispatch. If the hub stopped mid-turn, the instruction can still show **running**. Pause it, inspect what happened, then resume only if another attempt is appropriate. A failed or uncertain send can leave a local reply. Check the destination before repeating it.

## Manage a reminder from Chat

In desktop Chat, open **Options → Scheduled jobs** (Romanian **Opțiuni → Sarcini programate**). This opens the active profile’s jobs. Your draft stays in the composer. Opening the panel does not submit the message or schedule anything.

1. Choose **Habit reminder**, fill in the habit, the time and the days before pressing **arm**. This creates a recurring reminder. Every [ready-made automation](automation-blueprints.md) also has a chat line and a link that fill in the same form. Use **custom job** for a different action.
2. Pause it before changing the time. Select **edit**, save, check the next run and resume when ready. Check the scheduler status and time zone before relying on delivery.
3. To remove it, select the delete button and check the name and ID in the confirmation. Close the panel to return to the draft.

## Accept or dismiss a suggested automation

A new profile is offered four [ready-made automations](automation-blueprints.md): a morning brief,
an important mail watch, a weekly review and a habit reminder. Each works as it is.

- **In the app:** open **Scheduled jobs**. **Suggested automations** shows the schedule, the time zone, the
  full instruction and where the result goes. **Accept** schedules exactly that, with one tap.
  **Change … first** opens it in the form instead. **Dismiss** removes it for good.
- **In a chat, Telegram included:** `/suggestions` lists them. Answer with `/suggestions accept morning_brief`
  or `/suggestions dismiss morning_brief`.
- **In a terminal:** `nerva jobs suggestions`, then `nerva jobs suggestions accept NAME` or `dismiss NAME`.

A suggestion never schedules itself, and accepting one does not start a run at once: the first run is the
next time on its schedule. One suggestion makes one job, however many windows accept it. A suggestion you
accepted or dismissed is not offered again, even after you delete its job, and scheduling the same ready-made
automation yourself answers its suggestion. If the content or time zone changed since you read it in the app,
accepting is refused and you review it again. You can still set up a dismissed automation from its form or
with `/blueprint`. Results go to your owner channel. If Telegram is not set up yet, the suggestion says so.

The suggestions come from this fixed list. Nerva does not add suggestions of its own from what you do.
`/suggestions` also lists what an agent proposed and what you filled in from a chat, under
**Proposed automations**.

## Fill one in from a chat

In your direct Telegram conversation or in desktop Chat, `/blueprint price_watch` shows the line that schedules a
price watch, and also asks for each value it still needs:

1. Answer with `/blueprint set product Desk lamp`. The answer lists every value as it stands. Change any of
   them the same way, for example `/blueprint set time 7:30`. A wrong value is refused with the reason and the others stay.
2. `/blueprint done` shows the finished automation: its schedule and time zone, the full instruction and where
   the result goes. Nothing is scheduled yet.
3. `/suggestions accept <id>` schedules exactly that; `/suggestions dismiss <id>` drops it. Both lines are in the
   answer, ready to send. It also waits in **Scheduled jobs** in the app. `/blueprint cancel` drops the answers before that.

An ordinary message is never taken as an answer. The answers belong to that conversation and are kept for an
hour after the last one, also when the hub restarts. A one-line `/blueprint` that lacks only a required value
keeps the others and asks for it.

## What the weekly review reads

When a **Weekly review** runs, the hub first sorts your tasks and hands the agent the result. It reads your
approval queue and every task board that is not archived, for the seven days before the run:

| Group | What is in it |
| --- | --- |
| completed | finished in those seven days, also when you archived it since |
| carried over | still open and opened before those seven days, oldest first |
| blocked | with the recorded reason, or that it waits for your decision |
| next actions | ready on a board, or approved and not started |
| other open | opened in those seven days, and neither blocked nor ready |

A task from before the week that is blocked or ready is in both groups. A finished task is only under completed.
Each group lists at most 25 tasks and says how many were left out. With `llm.kanban` off only the approval queue
is read, and the agent is told so, as it is when a board cannot be read.

Making the list changes no task. The agent is asked to recommend only, and because a task can quote text from
anywhere, that turn is treated as having read untrusted text. The model you use for the agent reads the titles
and reasons, so choose a local one if they must stay on your computer. Work of the strictly local agents (Frigga,
Ultron and Howard) is listed in its group without its title and reason, because that model may be in the cloud.
They are shown when one of those three agents writes the review, or when `JARVIS_STRICT_LOCAL` is on.

A weekly review scheduled before this existed keeps its old instruction. Delete it and schedule it again, or add
`"snapshot": "week"` to its **Action JSON**, which works for any job that asks an agent.

## Review a suggestion from Chat

Use an owner desktop Chat with tools enabled and a model that can call them.
Try “Propose a reminder to take a break every day at 15:00” or
„Propune-mi un memento pentru o pauză în fiecare zi la ora 15.”
The agent can call `propose_job` with a template and its fields. A reply
in Chat alone does not schedule anything.

1. Open **Options → Scheduled jobs → Refresh proposals** (Romanian **Opțiuni → Sarcini programate → Actualizează propunerile**). Check the active profile. If the list is empty, check tool availability or create the task manually.
2. Check who proposed it, the full message or prompt, the executing agent, time and zone. For a one-time reminder check the exact UTC instant. A relative delay starts when proposed. Dismiss an incorrect or expired suggestion and request a replacement.
   In a chat, `/suggestions` shows the same, whole and unformatted, with the lines that accept and dismiss it by its id. An edit shows each value before and after. A request to resume, run or remove a job shows what the job does now, its schedule, settings and where its result goes. Your direct Telegram conversation can decide this way too; a group cannot.
3. **Dismiss** removes the suggestion. **Accept** asks for confirmation, then schedules the reviewed action. There is no immediate test run. Check the scheduler and next run in the job list.

Results start with external delivery off. An agent task can still use its
configured models and tools, including network services. Review those settings
before accepting. A missing named agent stops that task from running as a
different agent. Use the job editor to change delivery. A delivery can be a channel
(`telegram`) or a chat you named (`#dev`); see
[/sethome and /channels](SESSION_COMMANDS.md#sethome-and-channels--where-nervas-own-messages-go).

The profile keeps up to 32 pending suggestions across restarts. Two windows
accepting the same suggestion share one creation receipt. If a reply is lost,
refresh and inspect the job list. A retry of that suggestion cannot recreate
a deleted job. A fresh request such as “in two hours” can propose a different
instant. Compare pending times before accepting.

A proposal that holds something that looks secret is not shown whole in a chat, so it can be dismissed there but
accepted only in the app. A `/loop` wakeup or a scheduled instruction cannot decide on a proposal: only a message you
send yourself can.

## Change or pause a job from Chat

Ask for a change by exact job name or ID. For example, try “Move Lunch to
13:00 every weekday and change its reminder to Take a walk” or
„Propune să pui în pauză sarcina Pauză de prânz.” You can also ask for a
paused job to be resumed, for one run now, or for a job to be removed. If names
repeat, copy the ID shown beside the job in **Scheduled jobs**. The agent
cannot list your jobs: the names and IDs stay on that screen until you type one.

Open **Options → Scheduled jobs** and refresh the proposals. Compare the
current and proposed instructions, time, time zone and result destination.
Choose **Apply changes**, **Pause**, **Resume**, **Run now** or **Remove** and
confirm. In a chat, `/suggestions` lists the same requests, each with the line that accepts it.
**Dismiss** leaves the job as it was. A model reply alone cannot approve a suggestion. The change tool
returns a reference to the model. The saved configuration stays in owner review.

- An edit can change the name, schedule, reminder text or agent prompt. It keeps
  the executing agent, delivery and other options. A paused job stays paused.
  Use the job editor for attachment changes or a new destination.
  A reminder's attachments arrive as what they are: a photo, a video, a voice note or a document.
- Check **Result delivery** even if you never selected a destination. Existing
  text jobs can default to Telegram. Expand the details to inspect other
  settings. Models, tools and scripts may use the network independently.
- Pausing removes automatic starts. Work already running and queued manual
  requests can still finish and deliver. Editing can also affect queued work.
- **Resume** restarts automatic starts on the saved schedule and sets the failure
  count to zero. It is refused for a job that has no attempts left.
- **Run now** starts one run and sends its result where the job says. The schedule
  does not change. Confirming the same suggestion again never starts a second run.
  Nothing is queued in safe mode. It is refused for a job that has no attempts left.
- **Remove** deletes the job with its saved results and notes. This cannot be undone.
- If the reviewed settings changed, dismiss the stale suggestion and request
  another. If confirmation was lost, refresh first. Repeating the same decision
  cannot overwrite a later edit or pause a resumed job. Deleting a job removes
  outstanding reviews of its configuration.
- If the change was saved but scheduler setup is unconfirmed, check the job
  and next run before relying on it. Reconcile the schedule in the editor.
  A repeated confirmation does not rerun setup.

### What the scheduling trial covered

For H319, a simulated local model used the real Chat tool to propose creation,
an edit and a pause. The browser trial exercised duplicate confirmation,
dismissal and refusal of a stale pause. Separate runner tests checked a changed
trigger, one delivery through a fake Telegram adapter and removal of the trigger
on pause. The [action tests](../tests/test_h319_chat_schedule_actions.py) ask for a
run, a resume and a removal through the same tool, restart the hub between the
request and the decision, and check one Telegram delivery for one approved run.
A named test agent received the revised prompt and its local result
appeared unread. These tests use disposable profiles. Verify a real model's
tool selection and your own delivery destination before moving recurring work.

## Recover a missing creation reply

If **arm** or **create job** loses its reply, check the list first. In the **same tab and profile**, submit the **same details** again. This also works after reloading the page. A successful retry identifies the existing job and reports its current schedule. It does not enqueue another first run.

If the job was deleted or setup stopped halfway, inspect the reported job ID. Use **start a new creation** only if you really want another job. This clears the old attempt. Review the form and submit separately. A new submission after a confirmed success also creates a fresh job.

The desktop keeps a hash of the submitted fields and a random retry key in tab storage. The retry record contains no copy of the message. Keep the tab open. Changing fields, clearing storage, opening another tab, switching profiles or using an older server can lose this protection. On a browser without secure hashing, the tab keeps one pending key shared across forms. The hub checks the fields and refuses a different request until you explicitly start a new creation. If tab storage is unavailable, the desktop stops before sending.

API clients can send an `Idempotency-Key` on `POST /api/jobs`. Keep the same key until the outcome is known. A new creation returns 201. A confirmed retry returns 200 with `replayed: true`. A conflicting payload, deleted job or unconfirmed setup returns 409. The profile database keeps a small receipt even after deletion so a late retry cannot recreate the job. Callers without a key, including separate chat reminder commands, can still create duplicates.

The isolated browser test in `frontend/e2e/routing-consent.spec.ts` creates a future reminder, pauses it, changes its name and schedule, resumes it and confirms deletion. It checks that the draft survives and no chat turn is sent. Two further trials discard a real creation reply and retry after reload or deletion. Actual delivery and automatic suggestions need separate checks.

## Choose a time when clocks change

For a one-time reminder Nerva checks the clock in the scheduler’s time zone.
In Bucharest, `2026-03-29 03:30` never occurs. Choose another time.
On October 25 the clock shows 03:30 twice. For `mâine la 03:30` the day before,
the editor asks you to choose `2026-10-25T03:30+03:00` (first) or
`2026-10-25T03:30+02:00` (second). A delay such as `peste 45 minute`
always counts elapsed time.

A recurring schedule needs no choice:

- A time that comes twice counts once, the first time. `în fiecare zi la 03:30` runs at the first 03:30 on October 25, sends one message to each destination, and runs next at 03:30 the following day.
- A time that is skipped still runs once, as many minutes later as the clock jumped: on March 29 the same job runs at 04:30.
- A schedule for every hour, such as `0 * * * *`, follows real time. It runs in both of the repeated hours, and nothing is missing in spring.

A restart, a pause or a retry of one destination during that night changes nothing in this. If Nerva was off at the first 03:30, the usual [missed-run rules](#recover-after-downtime) apply to that one time.

## Check the scheduler and missed runs

Open **Chat → Options → Scheduled jobs** or the Jobs page. In Romanian choose **Opțiuni → Sarcini programate → Actualizează starea planificatorului**. Refresh twice, at least 15 seconds apart, to see whether the last callback advances. This reads the current state without firing a job.

* **Fresh** means a scheduled callback actually ran in the hub process shown by the PID within the last 45 seconds. The time and age describe the displayed reading. Refresh after leaving the panel open. A failed refresh can leave an older reading visible.
* **Waiting** means the first callback has yet to arrive. **Stale** means the scheduler went at least 45 seconds without one. Check whether the machine slept or the hub is busy. **Unavailable** means the hub cannot confirm the callback. A paused scheduler can still own its timers. Avoid running another copy against the same profile.
* A recent callback confirms progress in the serving process. It cannot establish that a particular task ran. Check the job history and delivery destination separately.

**Scheduler owner** names the process that owns this profile's scheduler. That process holds a system lock on the profile for as long as it lives, and the system frees the lock when it ends for any reason. The PID is checked together with the time the process started, so a later process with the same PID is never taken for the owner.

| What you see | What it means |
| --- | --- |
| This hub | The hub you are asking owns the scheduler. |
| The runtime coordinator | The headless service that the full Docker stack and the `jarvis-runtime` system service run beside the hub. This is normal. |
| Another process | A process that is neither this hub nor the runtime coordinator schedules jobs on this profile. Stop it if you did not start it. A second hub is not the cause, because it refuses to start on a profile in use. |
| None | No process owns the scheduler now. The last owner is shown when it left a record. |
| Not verified | The lock cannot be used on this disk, so ownership is unknown. |

**Identity not verified** means the system gave no start time for that PID, or the process runs in another container. Nerva then says so instead of calling the process ended.

The hub and the coordinator each keep a timer for a job. The first one to reach a scheduled time runs it. The other does nothing and adds nothing to the history, so each time runs once. A time that a starting hub catches up counts too. **Run now** is a separate request. If the owner ends, the other process becomes the owner within about 15 seconds.

The coordinator has none of the hub's channels. It leaves a job that it cannot run itself, such as a reminder to Telegram, to the hub: it does not claim the time, record a failure or pause the job. A **Run now** request for such a job waits until the hub takes it. While the hub is stopped, the job waits for the hub's [missed-run check](#recover-after-downtime).

Each process loads the list of jobs when it starts. A job created later runs only in the process that created it until the other one restarts. When you move a job, the process you used changes its timer at once. The other one keeps its old timer until that time comes, then takes the new schedule without running the job, unless the new schedule includes that time as well. Until then it does not know the new times.

If a process ends while it runs a reminder, prompt, brief or task job, the run becomes **unknown** and is not repeated. The owner checks for this about every 15 seconds, whichever process ended. The history entry names the PID that claimed the run, when that process started and whether it has ended. A run whose process still holds the job stays pending.

Jobs with a script or a page monitor keep their own progress and do not name a process. Their run stays pending while the script waits for approval or runs, and a running hub continues it from the saved step. If the process ended while it submitted the script, worked on the output or delivered the result, the run is closed as **failed** with an unknown outcome after about five minutes and is not repeated.

The recovery scan describes this hub's latest startup check. The list below it can include older starts. It shows the 20 most recent retained slots across jobs, ordered by scheduled UTC time. Expand the list after the first three. Nerva retains up to 32 claims per job and removes them when you delete the job.

| What you see | What to check |
| --- | --- |
| Queued | Nerva created a request for a missed slot. Follow the request ID to see its current state. |
| Merged | An existing request took the slot. Check that request before running the job manually. |
| Missed | The slot was too old or startup reached its recovery limit. The skipped run has a history entry. |
| Legacy or unavailable | The old record lacks a decision or the linked history has expired. Inspect available history and the destination before retrying. |

A completed request can point to a failed run. Check the run number and outcome, then [review the delivery](#recover-one-text-delivery). An incomplete or failed scan can already have queued some work. A complete scan covers eligible slots under the [downtime rules](#recover-after-downtime).

Use `nerva jobs list` for the same summary. The owner endpoints `GET /api/jobs` and `GET /api/jobs/doctor` expose `scheduler.pulse`, `scheduler.owner` and `scheduler.recovery`. The older `alive` flag still includes a paused engine so a manual tick cannot compete with it.

## Recover after downtime

On startup Nerva considers the newest missed slot for each eligible job. It measures
lateness in elapsed seconds, even when the local clock repeats an hour. It queues
eligible recent work or records a skipped run when the window or startup limit
has passed. Frequent jobs wait for their next slot. A paused job stays paused.

The slot and its queue entry or skipped-run record now commit together. If that
write is interrupted, the next startup can reconsider the slot. This does not
repair claims left by older versions or guarantee an external recipient received
a message. For uncertain sends, [review delivery](#recover-one-text-delivery).
The local scheduler still needs a running hub to fire on time. Something outside
it can [start the hub for the next job](#have-the-hub-started-for-its-jobs).

## Have the hub started for its jobs

A hub that is not running fires nothing. With the setting `jobs.wake` (**Settings → jobs**, or `nerva config set jobs.wake computer`) something outside it starts it a minute and a half before its next job:

| Choice | What starts the hub |
| --- | --- |
| `off` | Nothing. What came due is [caught up](#recover-after-downtime) when you start it. This is the default. |
| `computer` | The timer of the operating system. It is set again each time the next job changes, and it survives a crash of the hub and a restart of the computer. |
| `file` | Another scheduler of yours, such as a cron or a home automation. The hub writes `jobs/wake.json` in its data folder, with the time (`at`, UTC), the `command` and the `folder` to run it in. |
| another name | A trigger that a plugin added ([Extending Nerva](EXTENDING.md)). Choose it on the Settings page: `nerva config` does not know it. When that plugin is missing, the Jobs page and `nerva jobs doctor` say so, and nothing starts the hub. |

- **Linux** uses a systemd user timer. Your units run while you are logged in, or always after `loginctl enable-linger`. A time that passed while the computer was off is made up for at its next start.
- **macOS** uses a launch agent. A Mac that slept runs it when it wakes, one that was off when you log in.
- **Windows** uses a task of the Task Scheduler, while you are logged in. The task wakes the computer from sleep.

The hub that is started this way is a whole one. Its own scheduler fires the job on time with every check it always has, so approvals, the emergency stop, pauses, repeat limits and quiet hours apply. It ends by itself about twenty seconds after its last work, and says first when the next job is due. If you open it meanwhile, it stays until you stop it. An approval that you give on Telegram while no hub runs is taken at the next start.

Two hubs never run on one data folder: a timer that finds one running does nothing. `nerva jobs wake --now` starts such a hub by hand. The Jobs page and `nerva jobs doctor` say when it is due, or why the timer could not be set.

## Find an older run

Open **Chat → Options → Scheduled jobs** or the Jobs page. Choose **runs** beside one job to see its five newest retained attempts. Choose **recent runs** to see twenty across jobs, including jobs you deleted. Match the run number to the one in [scheduler diagnostics](#check-the-scheduler-and-missed-runs). Expand a long entry for its full summary and any separate error.

* **Older attempts** or **Older recent runs** appends the next page. In Romanian choose **Rulări mai vechi**. If loading fails, keep the current page open and retry.
* **Refresh attempts** or **Refresh recent runs** returns to the newest page. A new run can arrive while you browse. Older pages continue below the last run number already shown.
* History is bounded. An expired record cannot be reconstructed from its number. Pending work and protected results can outlive the usual retention limit.

From the terminal, use `nerva jobs runs --limit 20`, optionally adding the job ID after `runs`. Copy the suggested `--before` value to continue with the same filters. Add `--json` for the full recorded fields. Both owner run-list endpoints accept `before` and return `next_before`. A null value means there are no older retained matches at the time of the read. Older hubs without this field can show only the first page.

## Inspect jobs from the terminal

Use `nerva jobs list` for saved jobs and scheduler status, and `nerva jobs doctor`
for a health check. Doctor is read-only and exits nonzero when it finds a problem.
`nerva jobs status JOB_ID` shows one job and its recent runs.

## Choose where results go

In the job editor, **Delivery** keeps three separate choices.

- **Default owner channel** sends to Telegram: the home chat you set with `/sethome`, else the owner chat. A reminder whose action names a channel goes to that channel instead.
- **Run history only** sends nothing.
- **Chosen channels** lists the channels this hub has and the chats you named (`#dev`). Tick up to eight. If nothing is ticked, the result stays in run history.
  Two more rows are decided when the job runs, not when you save it:
  - **Chat that asked** (`origin`) is the chat you scheduled the job from: a Telegram chat, and topic, or a chat in Nerva.
  - **Every connected channel** (`all`) is each channel that can receive at that moment, so it includes one you connect
    later and leaves out one that is stopped. **Web** counts only while a browser window is open. The chats you named are
    not channels; tick them as well if you want them. A job of a strictly local agent cannot use this row.

A channel that cannot receive results now is marked unavailable, with the reason. It can't be ticked for a new job.
A saved channel that has since been disconnected stays on the list and ticked until you untick it.
**Web** reaches only the browser windows that are open when the job runs. The list shows local state and sends no test message.

```bash
nerva jobs create --blueprint reminder --param message=Water --deliver telegram,web
nerva jobs edit JOB_ID --deliver web
nerva jobs edit JOB_ID --deliver '#dev'
nerva jobs edit JOB_ID --deliver origin
nerva jobs edit JOB_ID --deliver all
nerva jobs edit JOB_ID --deliver none
nerva jobs edit JOB_ID --deliver default
```

`--deliver` on an edit keeps the job's other options. The terminal warns about a channel that is not ready
and still saves the job, because the channel may be connected by the time it runs.
`nerva jobs doctor --json` lists the same channels as `delivery_targets`, and `origin` and `all` as `delivery_routes`.

### Get the result in the chat that asked

`/remind` sent in Telegram answers in that chat and topic. The reply names the place. `/remind` typed in the app or
in `nerva chat` goes to your usual owner channel; where Telegram is not set up, the reminder comes back to the chat you
typed it in. A job made with `/blueprint`
or `/suggestions` keeps the usual owner channel, like the same job made in the app, and remembers the chat. For each
of these you can tick **Chat that asked**, or run `nerva jobs edit JOB_ID --deliver origin`.

In a chat in Nerva the result is added as a message of that conversation, which is marked unread. It waits until an
answer being written there is finished. After `/new`, `/undo` or `/compress` it still goes to the conversation the job
was set in, which stays in your list. Two things are never put there: text from outside (the output of a script, a
watched page, the brief), which goes to the home channel, and the answer of an agent that stays on this computer,
which is not sent to the home channel either: such a job pauses and says why.

The home channel (the one you set with `/sethome`, else the owner chat) gets the result instead when:

- the job was not created from a chat;
- it was a chat in Nerva that you deleted or archived;
- the chat is no longer confirmed as yours, for example after you changed the owner in Settings;
- it is a group that is not one of your named channels. Everyone in a group reads what arrives there, so send
  `/channels name NAME` in the group first;
- Telegram refuses the chat or topic because it was deleted, closed or blocked. Nothing arrived there, so the
  result is sent home once. If it is unclear whether the message arrived, it is not sent again.

Two choices that mean the same chat send one message.

Each profile keeps its own jobs, pauses, missed-run records and deliveries. A retry in one profile cannot reach
a message saved in another.

### Send the brief and the retro elsewhere

The morning brief (7:00) and the evening retro (20:00) go to the home channel. The setting `autonomy.brief_channels`
is the list of places for both: `telegram`, `web`, `voice` or a chat you named. An empty list sends neither.

```bash
nerva config set autonomy.brief_channels '["telegram", "#family"]'
```

Everyone in a named group reads the titles of your tasks. A place that cannot be reached does not stop the others.

### Get what a heartbeat found

A heartbeat is the round an agent makes at the hours of its `HEARTBEAT.md`. The hours are on your clock (Settings,
`general.timezone`; a change counts after a restart). **Work → Heartbeats** shows when each agent's round runs next
and what the last one said since Nerva started, and runs one now: a check that did not run says why. What the rounds
find at their own hours is sent only to the places you name, and only for an agent whose file says
`silent_by_default: false`:

```bash
nerva config set autonomy.heartbeat_channels '["telegram"]'
nerva config set autonomy.heartbeat_weather_news true
```

The second line lets the checks about weather, news and the brief ask wttr.in and a news site. The message can hold
your agenda and the subjects of your mails.

Nothing is sent in your quiet hours (22 to 7 as shipped) or under the emergency stop, and it is not sent later: what the
round found stays on **Work → Heartbeats**, which says why it was not sent. Set a round that you want to receive outside
your quiet hours. Under the emergency stop no round runs. A round that found nothing, for example because your Google
account is not connected, sends nothing.

### See what sent a message

Each attempt to deliver the text of a job, the brief, the retro or a heartbeat is a `channel.send` row of the audit log.
For a job it names the job, the run, the delivery, the place, why that place was chosen, and whether the message was
sent. It holds neither the text nor a chat's number.

To see it in the message, turn on `jobs.name_in_messages`. Each message then ends with a line such as
`Scheduled: Stand-up, run 12`. It is off as shipped, because everyone in the chat reads the job's name. The voice
channel leaves the line out, and so does a reminder with files.

## Recover one text delivery

In **Work → Scheduled jobs → Deliveries**, find the job, run number and destination.
Each entry names the place the message was sent to and why it was chosen, such as the topic that asked, or the
home channel with the reason the chat that asked was not used. A retry goes to that recorded place or nowhere.
Entries from older versions say that the route was not recorded.
The list opens on unresolved and held messages. Include closed deliveries to
see successful sends or decisions you already made. A run can produce useful
text and still fail during delivery. **Run now** repeats the work and can
repeat its effects. Use the delivery controls when only the message needs attention.

| State | What to do |
| --- | --- |
| Unsent | Inspect the saved output. Retry sends those bytes to this one destination if the current job and destination still match. A refusal can leave the entry open again. |
| Held | Wait for quiet hours to end. A paused or changed job can keep the message on hold. Acknowledging cancels that queued delivery. |
| Unknown | Check the destination against the saved text. A send may still be running, partly accepted or interrupted before confirmation. Nerva will not retry it. |
| Sent | The adapter confirmed acceptance. The recipient may still be unread. |
| Acknowledged | The owner closed the entry without a send. This says nothing about arrival. |

**Acknowledging discards the saved delivery copy.** Keep a copy first if needed.
A live send can temporarily prevent review. Refresh if an action fails or the
revision changes. If you see a legacy hold after upgrading, check the destination
yourself. Older holds lack enough information to establish whether a send occurred.
They move to Unknown and no longer flush automatically.

The same controls are available to an administrator from the CLI.

```bash
nerva jobs deliveries list
nerva jobs deliveries list --all --job-id JOB_ID
nerva jobs deliveries show DELIVERY_ID --json
nerva jobs deliveries retry DELIVERY_ID --revision REVISION
nerva jobs deliveries acknowledge DELIVERY_ID --revision REVISION
```

`nerva jobs status JOB_ID` also gives `last_delivery_status`, one word for the job's newest run. It reads
`unknown` while a message is being sent. If the hub is killed during that send, the word stays `unknown` until
you acknowledge the entry or a later run has a message to deliver. When every message of the run was sent or
acknowledged, and at least one was acknowledged, the word is `settled`: nothing is left to do, and it is not `ok`,
because what you acknowledged was never confirmed. The doctor then no longer reports `last_delivery_failed`. That the
run itself ended as failed stays in its history, and the doctor names it (`last_run_failed`) until a later run succeeds.

Choose one action for the revision you reviewed. Neither action runs the model,
script or job again, changes a pause, consumes a repeat, rewrites run history or
acknowledges an incident. A retry can deliver a spent one-shot result. Safe mode,
emergency stop, quiet hours, pause, a disabled job or a changed configuration can
prevent retry. Telegram checks the configured owner, bot and endpoint. Local
adapters are identified by their channel name. A receipt cannot prove which
person saw a broadcast or heard audio.

The jobs database retains the original pending text locally, including untrusted
output. Open it deliberately. The list omits the body. The desktop displays
plain text and the CLI JSON form includes the exact text. Successful delivery
or acknowledgement clears that copy. Removing the job deletes its delivery
records. History, sources and existing backups can still contain the text.

The store accepts up to 1 MiB per output, 64 MiB in pending payloads, 2,048 open
destinations per job and 8,192 overall. Each destination counts separately.
A full store can fail a run and repeated failures can pause a job. Resolve older
entries before resuming. Closed records roll off after 200 per job or 10,000
overall. A failed transfer can leave a run marked failed even after later recovery.
Media retains its separate delivery review. Native mobile is unchanged.

Before moving a real schedule, try a disposable job. Interrupt a send, restart
and compare the saved output to the destination. Verify that only a confirmed
unsent target can be retried and that reviewing an uncertain result sends nothing.
Resolve pending deliveries before downgrading. Older versions do not understand
these decisions. A restored backup also reflects the delivery state at backup time,
so check the destination before allowing restored work to send.

## Check a job before it starts

Open **Chat → Options → Scheduled jobs → Recheck job readiness**. In Romanian, choose **Verifică din nou pregătirea**. The terminal equivalent is `nerva jobs doctor`. Refresh after changing a model, channel or owner destination. This snapshot checks local configuration without sending a test message, running a script or asking a model to respond.

| Finding | What happens | How to recover |
| --- | --- | --- |
| Model unavailable | A missing scheduled agent, one turned off for scheduled jobs, unusable model path, known provider conflict, a model set for the agent that cannot be used here, or a reasoning effort on a job that can only use a local model pauses the job before the turn. A reached daily cloud limit does not pause a job, because it ends by itself. | Restore the intended provider, turn the agent on or correct the model selection. Keep private work on a permitted local model. |
| Toolsets unavailable | A tool group the job or the scheduled tool policy names is not installed. The job pauses before the turn. | Install the tools or choose other groups. |
| Script unavailable, script required, workdir unavailable | The script is missing, larger than 2000 bytes, not valid Python, reached through a link or refused by the script guard, or its folder is gone. The job pauses before it asks for an approval. | Restore the file or folder, or edit the job. |
| Intake unavailable | The approval queue cannot take the work: scheduled scripts need `JARVIS_TERMINAL_TARGETS=1`, `JARVIS_TERMINAL_LOCAL_HOST=1` and `JARVIS_ACTION_KERNEL=1`, a URL monitor needs `JARVIS_ACTION_KERNEL=1` and `JARVIS_TASK_MEDIATION=enforce`, a task or brief needs the queue. The job pauses before it asks for an approval. | Turn on what the reason names and restart the hub. |
| Config invalid | The saved action or options are no longer accepted, for example after an update. The job pauses. | Edit the job. |
| Delivery unavailable | Outside quiet hours, a reminder, ask or brief needs every requested destination, because a direct delivery sends to nobody unless all are there. A script can still deliver to working targets and pauses only if all targets are unavailable. During quiet hours only an urgent job is stopped by this, because any other message is held until they end. A media reminder also pauses during quiet hours, and when its recipient, bot or action changed or an earlier delivery is unresolved. | Connect the channel, configure the owner chat or edit the delivery list. An empty list keeps results local. Preserve other options when replacing the list. For media, save the action again. |
| Channel unavailable | Advice only. A script can still reach a working destination. Quiet hours can hold delivery. | Repair the destination before quiet hours end. |

Creating a model job for an agent the hub does not have is refused, and so is an edit that moves a job to one. The answer lists the agents the hub has. A job whose agent goes away later is kept and paused by this check.

A failed configuration check records a failure and an incident together with the pause. It spends no one-time or repeat allowance, asks for no approval and prepares no message. The same check applies to scheduled, first and manual runs of every kind of job. An approval already waiting stays attached to its original attempt. If the scheduled tool policy cannot be read, the run is recorded as failed without spending the allowance and three in a row pause the job.

For a local-only result, open **edit → Delivery**, select **Run history only** and save. Use **Recheck job readiness** to refresh both the diagnosis and the job controls. A previous failure can remain in the report after repair. Check the current blockers, inspect the schedule and **resume** deliberately. Acknowledging an incident leaves the job paused. An expired one-time schedule may need a new time or a deliberate manual run. Inspect history before doing either. A changed job cannot be paused by an obsolete check.

A clean snapshot cannot prove a future route, quota, network response, permission or delivery. Prompt-dependent choices and live sends are checked during execution. Runtime failures still use the consecutive-failure policy. A job that fails before starting has no prepared text to retry.

## Acknowledge a scheduled incident

1. Open **Chat → Options → Scheduled jobs → incidents**. Match the job name and ID. Repeated matching failures share one incident. The list shows up to 100 records by newest ID. An older incident may be absent even if it recurred recently.
2. Check attempts and deliveries before acting. Acknowledge the incident once. If the reply is lost, check the saved state again. A missing record cannot confirm closure.
3. Leave the job paused until you repair the cause. Closing the incident sends nothing, approves nothing and leaves the schedule unchanged. Coordinate with anyone else managing the same job. Acknowledgement addresses an incident ID that can be reused after resume.
4. Resume deliberately. Previously alerted or closed signatures return to `detected`. Use the state to check whether an incident is closed. The timestamp records its most recent acknowledgement, including one from a prior episode. Repeating acknowledgement while closed preserves that time.

Use the [readiness check](#check-a-job-before-it-starts) and try a disposable job before relying on unattended work.

## Runs and incidents

```bash
nerva jobs runs --limit 20
nerva jobs runs JOB_ID --limit 20
nerva jobs incidents --state detected
nerva jobs incidents ack INCIDENT_ID
```

Runs remain inspectable after `jobs remove JOB_ID`. Removing a job removes its
configuration and future follow-up, not its recorded history. History retains
200 recent rows per job and 10,000 terminal rows globally; active referenced
attempts are protected and can exceed those limits. Deleting a job cannot undo
an external action already dispatched under its own approval.

Direct actions record a pending attempt before execution. Success and failure
finish that same record. Interrupted attempts can remain unknown; they are not
automatically replayed. Recovery uses the job's execution lock to avoid declaring
a live attempt interrupted.

Model calls that explicitly report a failed or refused answer produce a failed
attempt and incident, even when they include explanatory text. A request queued
for approval remains a pending approval; incident acknowledgement cannot approve it.

Each failed attempt contributes to a durable incident with a stable ID and
redacted diagnostic. Repeated matching errors share the incident. Acknowledging
it closes that signature; a different error creates a new incident. The existing
three-consecutive-failure pause remains for runtime failures. Known configuration blockers pause immediately. Acknowledgement does not resume a job or
approve an action. Use `jobs resume JOB_ID` to resume after addressing the cause.

Each incident carries a `failure_type` — `rate_limit`, `timeout`, `auth`,
`delivery`, `config`, `script`, `agent` or `unknown` — and moves
`detected → alerted → closed`. The owner is alerted (an `E_JOB_PAUSED` problem)
the first time a signature pauses its job; the incident then reads `alerted`, and
the same failure recurring while it stays paused records the reason without another
alert. Acknowledging closes it. Resuming the job (`jobs resume`) rearms its alerted and
closed incidents to `detected`, so the next pause episode can alert again; a different
error always opens a new incident. An alert that could not be written is released back
to `detected`.

A job refused by an unattended-lane guard when it fires (a prompt or script the guards
now refuse, or a record written outside the API) is not a failure: it is paused with
the guard's reason, the owner gets one `E_JOB_BLOCKED` notice, and no incident opens.
Edit the job and resume it. A scheduled script may not run other script files; put what
it needs in the one file.

To rearm a completed one-shot, edit its schedule to a different future time.
Then `jobs run JOB_ID` can execute that newly armed slot immediately. The manual
and scheduled paths share the reservation, so a racing timer cannot execute it
twice.

## Tool limits and reasoning

Model-bearing `ask` jobs can select installed tool groups and a reasoning effort.
In the web Jobs form, use Advanced → Toolsets and Reasoning effort. In the CLI,
flags are folded into the complete options object you explicitly supply:

```bash
nerva jobs edit JOB_ID --options '{"deliver":[],"continuity":false}' --toolsets web,recall --reasoning-effort low
nerva jobs edit JOB_ID --options '{"deliver":[],"enabled_toolsets":["web"]}' --reasoning-effort default
```

`--options` replaces the whole object: include the other options you want to keep.
`default` removes the reasoning pin. Exact effort names are `none`, `minimal`,
`low`, `medium`, `high`, `xhigh`, `max` and `ultra`; `none` is an explicit choice,
not the same as leaving it unset. Reasoning and toolset choices are unavailable
for actions that do not call a model or scripts with Skip model enabled.

Tool selection uses the job's list first, then Settings → LLM → platform toolsets
(`{"cron":["web","recall"]}`), then the registered default tools. An explicit
empty list means no tools at either level. The operator's disabled tool groups
under Settings → Agents are always removed, even if the job selects them.
`clarify` and `messaging` are always removed from scheduled model work. The
Autonomy setting allowing agent scheduling only lifts the `cronjob` loop guard;
it grants no effect approval. Unavailable selected groups or an unreadable policy
fail the model phase. `nerva jobs doctor` shows the chosen source, exclusions and
tool upper bound; later posture, agent configuration and approvals can narrow it.

Groups cover basic tools, files, terminal, video, web, recall, isolated code,
skills, planning, desktop, OSINT, image, voice, notes, checklist, canvas and the
optional scheduling tool. Doctor reports the exact members and availability.
Selecting a group neither installs tools nor enables their optional runtime.

A reasoning pin overrides the configured preference for that job. Cloud adapters
fit it to the selected model's supported levels; models with undeclared or absent
controls omit the parameter under the existing provider rules. This is not a
guaranteed cost ceiling for every model. LM Studio and Ollama currently refuse an
explicit job pin before generation because their adapters do not apply it. Clear
the pin to use their normal behavior. The requested value never changes shared
model settings or another job's preference.

## Independent notes and previous output

```bash
nerva jobs notepad JOB_ID set cursor "page-42"
nerva jobs notepad JOB_ID get cursor
nerva jobs notepad JOB_ID list
nerva jobs notepad JOB_ID delete cursor
nerva jobs edit JOB_ID --no-continuity
```

Named notes persist independently of model replies. Keys allow 128 printable
characters; each value allows 16 KiB of UTF-8 text. A job allows 256 keys and
64 KiB total key/value bytes. A write that exceeds a bound fails without changing
the notes. `get` returns the full value with terminal controls removed; list
shows previews. Add `--json` for the complete structured representation.

Continuity is on by default for compatibility. `--no-continuity` omits the
previous model output from the next prompt; named notes remain. The latest output
is still saved so `--continuity` can re-enable it. Standalone continuity edits
merge on the server without replacing other options. Explicit `--options` keeps
its documented whole-object replacement behavior. The two opposite continuity
flags cannot be supplied together.

The old `jobs notepad JOB_ID --text TEXT` command still replaces the legacy
previous-output note. It does not replace named notes or a verified latest-output
record. When both exist, a distinct legacy note remains available as unverified
context alongside the latest output. Both notes and previous
output enter model prompts as untrusted data and confer no execution permission.
Delayed script/monitor attempts use the notes frozen when they were reserved;
later edits apply to a later attempt. An unchanged monitor and a no-agent script
do not invoke a model.

## Use another job's output as context

```bash
nerva jobs edit DESTINATION_ID --context-from SOURCE_ID --no-continuity
nerva jobs edit DESTINATION_ID --context-from FIRST_ID --context-from SECOND_ID
nerva jobs edit DESTINATION_ID --clear-context-from
```

Use the actual 12-character lowercase hexadecimal IDs returned by `jobs list`.
The repeatable flag accepts up to eight distinct sources in order; `self` refers
to the destination's own previous output. These references replace the configured
source list. `--clear-context-from` removes it. Standalone edits merge atomically
with the current options. Explicit `--options` still replaces that object, with
any supplied flags folded into it. The API accepts `context_from` as a string or
list; null leaves it unchanged and an empty list clears it.

The next model prompt can use each live source's latest substantive successful
output. Missing, deleted or empty sources are skipped. A reference does not run
the source or wait for it: schedule or run the producer first. Sources belong to
the same profile. Turning off continuity omits the destination's own output,
including `self`, while preserving external sources and named notes. Previous
output carries guidance to continue without repeating it; all source content
remains fenced untrusted data.

A run whose prompt includes another job's output is also authorized as untrusted,
like a conversation that read untrusted text, because that output may repeat a page
or a script's output written by someone else. The same holds for the job's own previous
output when the run that wrote it had read a page, a file, a message or another untrusted
source: what a page said yesterday does not become your instruction today. A result saved
by an older version, or a legacy note, counts as untrusted too, since nothing says where it
came from. While its model works, a tool that
would send or publish something without asking (an email, a message, an HTTP post)
waits for your approval instead, and with the Action Kernel on, any action the
kernel would have run at once waits for approval too. Web access is limited: the
run can open only pages that a web search returned, and it can start one web search,
before it reads anything else, made only of words from your own instruction and of
today's date, each once. So a daily digest that compares with yesterday's keeps
searching; write the words it should search for into its instruction. (A script or
monitor job's model turn, already handled like an inbound message, keeps that rule's
search allowance.) The job's own clean previous output and its named notes do not limit
it this way. If a chained job needs a freer search, let the source job search and have
the destination analyse what it publishes.

An `ask` job also sees the last messages of the conversation that is open in Nerva when
it runs. If that conversation is known to hold outside text (it read a page or an attached
file, was imported, comes from a channel, or continues a job result that had read such a
source), the job leaves the whole conversation out and works from its own instruction, notes
and sources. While the open conversation holds an answer about an image, the job is
authorized as untrusted.

Approval requests, queued-task receipts, suppressed replies, failures and unknown
attempts do not replace a source's latest useful result. Older legacy summaries
are not fabricated into cross-job output. Each saved result holds at most 8,000
characters and 32 KiB; external prompt context has a combined 64 KiB bound.
An abbreviated result is marked as such. Run-history summaries keep their own
smaller bound and are not the source of this context.

Delayed script/monitor attempts freeze source output when reserved. Later source
runs affect the next attempt. Deleting a source revokes its frozen contribution;
deleting the destination suppresses its later delivery. Removing a job deletes
its latest context output while retaining the historical run metadata.

Scheduled task actions use the governed intake and request approval for each
attempt. They retain their action kind, risk floor and job provenance. Missing
intake refuses the run; there is no direct-queue fallback or standing approval.

The CLI and admin API expose incident acknowledgement, named notes and global
historical runs. The current web Jobs panel retains its diagnostic view and
legacy note editor; dedicated controls for these operations and cross-job source
selection remain open.

## Drop or rewrite a webhook's deliveries with your own script

Rules (**filter** on the hook) can turn deliveries away by the value of a field. When that is
not enough, give the hook a small Python script. It reads each delivery and prints the text
that the agent, the workflow or the channel gets. With **deliver only** no model runs at all.

```python
import json, sys

delivery = json.load(sys.stdin)          # {"event": ..., "payload": ..., "text": ...}
build = delivery["payload"]
if build["status"] == "ok":
    sys.exit(0)                          # printed nothing: this delivery is dropped
print(f"Build {build['id']} failed on {build['branch']}")
```

Paste it under **transform** on the hook in **WEBHOOKS**, or save it with the hook:
`nerva webhook subscribe jarvis --name builds --transform builds.py`. Then try it without
running anything: `nerva webhook test ID --payload '{"id": 8, "status": "failed", "branch": "main"}'`.

| The script | What happens |
| --- | --- |
| prints text | The text goes on, once, marked as text from outside. |
| prints nothing or only `[SILENT]`, or ends with an exit code other than 0 | The delivery is dropped. The sender gets 202 and does not try again. The hook counts it as filtered and shows why, with the last line of an error. |
| takes more than 5 seconds, prints more than 32 KB or something that is not UTF-8, runs out of memory, or cannot start | Nothing is passed on and nothing is dropped. The sender gets 503, and its retry runs the script again. The reason is under the hook's last delivery. |

An error in the script ends it with exit code 1, so it drops the delivery. Catch what you do not
want to lose. `text` is what the hook would have passed on without the script: the filled prompt
template, or the payload's text. The event list and the rules come first.

The payload is written by whoever sends it, so the script runs in a Docker container of its own:
no network, none of your files, and gone when it ends. It cannot run any other way. You need
Docker and the image `python:3.12-slim` (`docker pull python:3.12-slim`), and Nerva saves a
script only after its container started. Two scripts run at once; a delivery that waits longer
than 10 seconds for its turn gets 503. The emergency stop holds them. A script is at most 8 KB,
uses the standard library only, and cannot be put on a `github_review` hook.

## Review GitHub pull requests from a webhook

A webhook can start one of your agents when a pull request is opened or updated. The
agent writes a review. The review waits in your approvals, and nothing is posted to
GitHub until you approve it. The feature is off until you create such a hook.

1. Store a GitHub token in Nerva under the name `github_token` (`POST /api/secrets/broker`
   with the admin token). Use a fine-grained token limited to the repository, with
   *Pull requests: read and write* and *Contents: read*. A public repository can be read
   without a token, but nothing can be posted without one.
2. Create the hook. In the desktop, open **WEBHOOKS**, tick **HMAC-signed**, choose
   **deliver to: github_review** and enter the repository. Or in a terminal:
   `nerva webhook subscribe friday --signed --deliver github_review --repo OWNER/NAME`.
   The signing secret is shown once.
3. In the repository on GitHub open **Settings, Webhooks, Add webhook**. Paste the hook's
   address and secret, choose content type `application/json`, and select only the
   **Pull requests** event. GitHub must be able to reach the address, so use your tunnel
   or VPN address, not `127.0.0.1`.
4. Press **test** on the hook (or `nerva webhook test ID`). It says whether a pull request
   would be reviewed. It fetches nothing and drafts nothing.

What happens to each delivery:

| Step | Rule |
| --- | --- |
| Signature | The body must be signed with the hook's secret, in `X-Hub-Signature-256` (GitHub) or `X-Signature-256`. GitHub's older SHA-1 header is not accepted. A wrong signature gets 401 and starts nothing. |
| Which changes | Only *opened*, *reopened*, *synchronize* (new commits) and *ready for review*, only for the hook's own repository. Draft pull requests are skipped. |
| Duplicates | GitHub's delivery id runs once: **Redeliver** on a delivery that finished returns its outcome. Each commit of a pull request is reviewed once by a hook, whatever the delivery id and after a restart. A hook remembers its last 500 reviewed commits. An older one can be reviewed again if its delivery is sent again. A delivery that failed, or that the event list or filter turned away, is read again when you redeliver it. |
| Review | The agent runs as a read-only sub-agent with no tools and its own session. It gets the title, the description and at most 40,000 characters of the diff, marked as untrusted data, and none of your memory, message archive, files, connected accounts or chats. The agent keeps its own persona file (`SOUL.md`, or your `SOUL.local.md`) and the names of its skills, so do not choose an agent whose persona holds something a reviewer should not know. The hook's prompt is what it should look at, sent as written. |
| Draft | One card in the Decision Inbox, on Telegram and in the terminal, with the whole text, the pull request and the commit. No autonomy mode approves it. A key found in the text is masked. A review longer than one card is cut, and says so. |
| Posting | After you approve, the card's text is posted as a review that only comments. It cannot approve the pull request or request changes. The text is checked for keys once more; if the check fails or would change it, nothing is posted. |

**On a public repository anyone can open a pull request**, and each push to it starts a
review, which costs a model call and leaves a card. All review hooks together can start at
most half of the sub-agents one hub start allows (25 of 50 by default), so strangers cannot
use up the ones you need. After that no pull request is reviewed until the hub restarts. At one
time reviews can take all places but one (2 of the 3 that `autonomy.max_subagents` allows by
default), so reviews alone never keep you from starting a sub-agent. With that setting at 1 there
is no place to keep: a review that runs has it until it ends. A pull request that finds no place is
answered with 503 and is reviewed when you press **Redeliver**. To
review only people who work on the repository, give the hook this payload filter:
`[{"path": "pull_request.author_association", "op": "in", "value": ["OWNER", "MEMBER", "COLLABORATOR"]}]`.

The diff of a private repository is read by the model the agent uses. For a model on this
machine, choose an agent that runs locally. GitHub waits 10 seconds for an answer. Nerva
answers within 8, with `"review": "running"` when the review is still being written. How it
ended is on the hook, under last delivery.

If no draft appears, check in this order:

1. **GitHub, Webhooks, Recent Deliveries.** No delivery: the event is not selected. A
   connection error: GitHub cannot reach the address. 401: the secret differs. 403: the
   hook is switched off. 503: the receiver is off, sub-agents are paused or no place is free
   for a review; the answer says which.
2. **The answer to the delivery.** `skipped` names the reason, such as another repository,
   a draft or a commit that was already reviewed.
3. **The hook's last delivery.** 401, 403 or 404 for the diff means the stored token cannot
   read the repository. "The reviewer did not answer" means the model failed.
   One hub start allows 50 sub-agents (`autonomy.max_subagent_spawns_per_boot`). Reviews
   count towards it and may use at most half, and the last delivery says when that half is
   used up. Restart the hub, or raise the setting and restart.
4. Fix the cause and press **Redeliver**. If the hub stopped in the middle of a review, the
   same delivery answers 409 for up to ten minutes and then runs.
5. **An approved draft that is not on GitHub.** The task counts as done, and its result
   carries the reason. `credential_not_configured`: there is no `github_token`.
   `invalid_fields`: the text could not be posted as approved. Nothing was sent to GitHub in
   these two cases. `sign_in_expired`: GitHub no longer accepts the token. `scope_missing`:
   the token lacks a permission. `action_denied`: GitHub does not allow this account to
   review there. `temporary_fault`: GitHub was busy or could not be reached. `client_error`:
   anything else. `failure.next_step` in the result says what to do. When it says that the
   write may have been carried out, look at the pull request before you post it yourself.

## When nobody is there to approve

A job runs at its scheduled time whether or not you are there to answer. Nerva
decides in advance what a request from each scheduled door becomes. The
definition lives in one place in the Action Kernel,
`agents/core/kernel/unattended.py`, and applies with the kernel switch off.

| Request from | Becomes |
| --- | --- |
| A job's task action | A card in the Decision Inbox |
| A scheduled script's run | A card in the Decision Inbox |
| A URL monitor's request | A card in the Decision Inbox |
| Anything else that claims to come from the scheduler | A refusal. Nothing is queued, and the audit log records `autonomy.unattended.refused` |

The risk policy, the autonomy mode and the level a job asks for cannot approve a
card from these doors, and no worker pass runs it unapproved. The card waits for
your decision, with one exception you control: if you switch on Smart approvals
(`JARVIS_SMART_APPROVALS`), the approval judge can approve a scheduled script's run
while nobody is there. It never approves a card from the other two doors.
A card with a deadline expires as a denial. An approval you gave for that exact
task still lets it run. A request that claims a scheduler label naming no door
is refused even when it arrives during a webhook or chat turn.

A scheduled job's own model turn is offered no approval-bound tool by default.
If you switch on `llm.internal_actuation`, each such call becomes a card as well.
A webhook delivery's model turn is never offered one.

You cannot yet change a door from a card to a refusal. Webhook, API and room
requests carry the same inbound label as your own Telegram chats, so this table
cannot name them.
