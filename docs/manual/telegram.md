---
summary: Write to Nerva from your phone through a Telegram bot of your own, and answer its requests there.
pages: /v2/console/channels-config, /v2/console/pairing, /v2/console/decision-inbox
commands: nerva channels setup, nerva channels status, nerva channels test, nerva channels trial, nerva pairing approve, nerva send
settings: ambient.quiet_hours_start, ambient.quiet_hours_end, autonomy.interrupt_budget, autonomy.approval_expiry_minutes, autonomy.telegram_tool_cards, channels.unknown_dm, channels.max_inbound_media_bytes, channels.turn_reactions, voice.spoken_reply_max_chars, commands.user_allowed_commands, llm.channel_overrides, llm.inbound_actuation, llm.tool_loop_enabled, sessions.reset_triggers
variables: TELEGRAM_ALLOWED_USER_IDS, TELEGRAM_ALLOWED_CHAT_IDS, TELEGRAM_GROUP_ALLOWED_USER_IDS, TELEGRAM_GROUP_REQUIRE_MENTION, NERVA_CHANNEL_PAIRING
tests: tests/test_h017_channel_setup.py, tests/test_h111_policy_precedence.py, tests/test_h113_thread_isolation.py, tests/test_h065_chat_approvals.py, tests/test_h108_real_attachment.py, tests/test_h107_media_every_channel.py, tests/test_job_quiet_hours.py, tests/test_tool_profiles.py, tests/test_h116_missed_while_offline.py, tests/test_h683_telegram_turn_lifecycle.py, tests/test_h114_channel_profiles.py, tests/test_h528_long_voice_reply.py
---
# Telegram

You write to a Telegram bot of your own, and Nerva answers there. Nerva fetches the messages itself, so nothing on your computer has to be open to the internet.

## What it does

- **Answers the people you let in.** With your own Telegram number in the list of owners, the bot answers you and nobody else. With no list, a stranger's message is held until you approve that person or give them a link that works once.
- **Takes part in a group** when somebody names it or replies to it. Each topic of a group has a conversation of its own. For every chat and topic you can set who is answered, which words call the bot and at what hours. Everyone in a group reads the answer, so there Nerva writes without your memory, mail, calendar and files, also when you ask.
- **Lets you decide from the phone.** What needs your yes arrives as a card. You see the whole request first and approve exactly that. You can also refuse it with a reason, or put it off.
- **Asks you with buttons** when your message can be read in two ways and the model may use tools (`llm.tool_loop_enabled`). **Other** takes your own words.
- **Changes the model with a tap.** `/model` in your own chat shows the models, and one tap sets the one that answers that conversation. A model of a provider asks once more, with its price.
- **Reads what you send**: photos, videos, voice notes, PDF, Office, OpenDocument, EPUB, RTF, notebook and text files. They are read on your computer. What was read goes to the model that answers, as if you had typed it.
- **Sends files and voice notes.** In your own chat a reply can carry up to four files that Nerva made. After `/voice voice` it answers a voice note with one, and reads a long answer to its end.
- **Stays quiet at night.** Reminders and results of scheduled jobs from 22 to 7 wait and come in the morning.
- **Shows how a longer message goes**, with a reaction on it: eyes while Nerva works or the message waits behind another answer, then a thumb up, folded hands when something waits for you, or a thumb down when it failed.
- **Answers each chat in its own way.** Give a channel, a chat or a topic its own personality, up to three skills that go with every message, and a level of detail: with `quiet` the answer comes alone and whole.
- **Stops an answer, or takes it back.** `/cancel` ends the answer being written and nothing else. Reply to an answer with `/delete` and it goes from the chat, up to 48 hours later. The conversation saved in Nerva keeps it.

## Example

In Telegram, open @BotFather, send it /newbot and answer its two questions. It replies with a token and a link to your new bot. Open the link and press **Start**, because a bot cannot write to you first. Then, in a terminal, while Nerva runs:

```bash
nerva channels setup telegram
nerva send --channel telegram "hello"
```

The first command asks for the token without showing it, for a proxy (Enter for none) and for your numeric Telegram id. It checks the token with Telegram and starts the bot. The second sends a message to your own chat with the bot.

If you do not know your number, press Enter there, open the printed link on your phone and send the bot `/whoami`: the answer names it as Sender ID. Then run this, with Enter to keep the token:

```bash
nerva channels setup telegram --owner-id NUMBER
```

In the app the same is under **Connect**, **Channels**: press **configure** beside Telegram and follow the five steps. **who is answered, and when** opens the rules for groups, topics and hours. **voice, skills and detail** says how each chat is answered and where that comes from, and changes it.

Later, a request waits for you. In your own chat with the bot, with `4` as the number of the request and `f50055` as the code that the second line shows:

```
/approve
/approve 4
/approve 4 f50055
/deny 4 not today
```

The first line lists what waits. The second shows request 4 whole, and the third approves exactly that, once. The last refuses it and passes your reason on.

## Limits

- The messages go through Telegram, which can read what you and a bot write to each other.
- Whoever opens the link first is let in, as a guest. A guest can talk to Nerva, but gets no files, no commands besides `/help` and `/whoami`, and no say in your requests. Nerva knows you by your number, so save it.
- In Telegram the model is offered no tool that needs your yes, such as writing a file. The setting `llm.inbound_actuation` lets it ask for those too. Tasks that wait for your yes reach your phone either way. The question of a connected tool server is announced there only with `autonomy.telegram_tool_cards` on.
- The card is written in the language you chose in the app. In English, **Show the request** shows the request, **Refuse** refuses it and **Later** puts it off; in Romanian the buttons are **Arată cererea**, **Resping** and **Amân**. At most four cards a day are sent, also at night; the others wait in **Work**, **Decisions**.
- Photos and videos need a model that sees, on this computer, and videos need `ffmpeg` too. Voice notes need `faster-whisper`. A file over 8 MB is refused; the setting goes up to 20 MB.
- A voice note reads at most 6,000 characters of an answer, about seven minutes; `voice.spoken_reply_max_chars` changes that. It is one note when `ffmpeg` is installed, else several. The text above it is always whole.
- The bot answers only while Nerva runs. When Nerva starts again, it answers the last 20 messages of the past six hours. It does not run a command from that time, nor a text of yours that starts a new conversation (`sessions.reset_triggers`): the bot asks you to send it again.
- The tests use a stand-in for Telegram, not a real bot. `nerva channels trial telegram` sends a few messages and two files to your own chat and says what arrived.

## More

- [Files and voice notes in Telegram](../INBOUND_MEDIA.md): what is read, and which folders files may leave from
- [Where Nerva's own messages go, and what a long turn shows](../SESSION_COMMANDS.md#sethome-and-channels--where-nervas-own-messages-go)
- [Stop an answer or take it back](../SESSION_COMMANDS.md#stop-an-answer-or-take-it-back-on-telegram): who may, and what stays
- [Personality, skills and detail of a chat](../FLAGS.md#llmchannel_overrides-default-)
- [Who is answered, by chat, topic and hour](../FLAGS.md#channelsinbound_rules-default-)
- [Voice](voice.md) and [Tasks and approvals](tasks-and-approvals.md)
- [When the bot stops answering](../TROUBLESHOOTING.md)
