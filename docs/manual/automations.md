---
summary: Reminders, regular questions to the model, scripts and goals that run at the hour you set.
pages: /v2/jobs, /v2/console/jobs, /v2/console/company-room
commands: nerva jobs create, nerva jobs list, nerva jobs run, nerva jobs pause, nerva jobs doctor, nerva goal propose
settings: jobs.run_timeout_seconds, jobs.wake, jobs.name_in_messages, autonomy.brief_channels
variables: JARVIS_COMPANY_MODE
tests: tests/test_h450_schedule_words.py, tests/test_jobs_routes.py, tests/test_job_scripts.py, tests/test_jobs_doctor.py, tests/test_h462_goal_entry_e2e.py, tests/test_h115_proactive_delivery.py
---
# Automations

Nerva can do something later or again and again, and keeps a record of each run.

## What it does

- **Reminds you**, once or on a schedule, in words: "tomorrow at 9", "every weekday at 7", "in 30m".
- **Asks the model** on a schedule and gives you the answer, for example a short look at your day each morning.
- **Runs a script** of yours, or watches a file or a page and speaks up only when something changed.
- **Works towards a goal**: you write the steps and how anyone would know that it is done. Nothing starts before you accept the card, and Nerva checks the result by itself where the check can be checked.
- **Keeps every run**, with its time, result and error. A run that was missed while the computer was off is named, not hidden.
- **Sends the result where you say**: the chat it came from (also one in Nerva, without Telegram), your home channel, a chat you named, or only the list of runs. `autonomy.brief_channels` does the same for the morning brief, and `jobs.name_in_messages` adds the job's name to each message.

## Example

In a chat, one reminder and one that comes back:

```
/remind tomorrow at 9 | call the bank
/remind every weekday at 7 | stand-up in 15 minutes
```

The same from a terminal, then a look at what is planned and one run right now. `JOB` is the name that `list` shows:

```bash
nerva jobs create --name "Stand-up" --when "every weekday at 7" --action '{"type": "remind", "message": "stand-up in 15 minutes"}'
nerva jobs list
nerva jobs run JOB
```

A goal, in a chat. The last line is a check that Nerva does by itself:

```
/goal Prepare the quarterly brief
step: gather the Q3 figures
step: write the brief to brief.md
verify: file contains: brief.md :: Total
```

## Limits

- Nerva has to be running. When it starts again it runs the newest slot that it missed, if that was not long ago, and records the others as skipped. The setting `jobs.wake` lets your computer start it for the next job.
- A job has no more rights than a chat. A step that sends, buys, deletes or runs a program still waits for your yes.
- When the clocks change, Nerva asks which of two hours you mean for a single reminder. A schedule runs once that night.
- Goals need Company mode, which is off as shipped.

## More

- [Scheduled work and goals](../automations-operations.md): every form of a schedule, delivery and recovery
- [Ready-made automations](../automation-blueprints.md)
- [A job that runs a script](../automations-scripts.md)
