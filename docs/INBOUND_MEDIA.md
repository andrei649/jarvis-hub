# Files and voice notes in Telegram

## Incoming attachment size

The existing admin settings surface exposes
`channels.max_inbound_media_bytes`: a whole number from 1 through 20,971,520
bytes, default 8,388,608 (8 MiB). Changes apply to subsequent reads without
restarting the adapters. Zero does not disable the bound; invalid writes are
rejected. An unreadable or malformed stored value uses the 8 MiB default.

A Telegram file whose message, or Telegram itself, already says it is over the limit is not
downloaded. Every other download stops when its actual received bytes cross the limit, regardless of
the sender's declared size. Either way the sender is told the limit, and nothing is read. The local
vision and speech readers check again before inference or extraction. A PDF, DOCX or XLSX sent on
Telegram first goes through the Workspace's bounded parser; its text is then the one that the file
tool and the app read in the same file. CSV, plain text and Markdown come from the Workspace's parser.
The file extension selects a parser only after the file's bytes match that type.
Extracted text is capped at 8,000 characters and fenced as untrusted sender data. The chat is told, before
the answer, when only the beginning is being answered, up to which page, and which pages, pictures or
parts could not be read. Documents that Nerva does not read (`.doc`, `.xls`, `.ppt`, Apple files, files with
macros or a password) and unreadable ones receive a refusal that says what to do, without pretending
the file was read. The adapter checks sender pairing before fetching any readable
photo, voice note, or document. An unpaired sender's file is held exactly like a text
message: in a direct chat it opens a pairing request, in a group it gets no reply. Existing local-provider requirements remain in
force. Email attachment extraction applies the same per-file limit; oversized
attachments retain descriptive metadata but supply no bytes to the reader. The
independent limit on downloading an entire email still applies.

A command written under a photo, a video, a voice note or any other file, such as `/status`, runs as it is:
the file is not fetched and nothing it says is added to the command.

Static Telegram WebP stickers use the same local vision policy as photos, with
a sticker-specific prompt and untrusted-text fence. The adapter checks the
actual WebP format, one frame, and decoded dimensions before inference.
Animated and video stickers remain unsupported. Successful captions are kept
only in a bounded in-memory cache keyed by Telegram's stable file identity and
the current local reader configuration. Each reuse rechecks sender admission,
vision policy, and the current byte limit; failed captions are never cached.

A photo is decoded whole before the model is asked: one that is damaged, animated or no picture is
refused with that reason, and what a camera wrote beside the picture is removed.

## What is read, and how

| Sent on Telegram | Read by | What the model gets |
|---|---|---|
| Photo, static sticker | the local vision model | a fenced description |
| Video, video note, GIF | the local vision model on up to three still frames taken across its length (from its first seconds when the file does not state one), and the local speech engine on the first three minutes of its sound; needs ffmpeg | a fenced description, with how many frames it rests on and whether the sound was heard |
| Voice note | the local speech engine | the sender's words, as if typed |
| Audio file | the local speech engine, within the length limit below | a fenced transcript, because a file is not the sender speaking |
| PDF, DOCX, XLSX, PPTX, ODT, ODS, EPUB, RTF, Jupyter notebook, CSV, text, Markdown | the document parser | fenced text, and what of the document is not in it |
| Location or venue, only from the owner in the private chat | nothing to download | the position rounded to three decimals (about 100 m), with the venue's name and address, fenced |

A command written under a document, sticker, audio file or GIF runs on its own, and the file is not
fetched.

The files are read on this machine, and only by a vision model on a loopback address. What is read
from them is part of the message, so it goes to the model that answers the chat, a cloud one
included, exactly like typed words, and it stays in the conversation. That holds for the rounded
position too. A live location is one message: Nerva reads where it started and does not follow it.
Contacts are acknowledged, not read.

## Incoming voice notes

A voice note from a paired sender is transcribed on this machine and answered like a typed
message. `channels.max_inbound_voice_seconds` (1 through 14,400, default 1,800) limits how long
one, or an audio file, may play. A note whose message already states a longer time is refused before it is
downloaded. The length in the file itself is checked too, before the speech engine runs, so a
wrong statement does not help. The refusal names both lengths. Some files do not state their
length; those are transcribed, and only the byte limit applies. With `voice.stt_echo_transcripts`
on, the echo line shows the length: `I heard (0:04): …`. A transcript is cut at 4,000 characters,
and the chat is then told that only the beginning is being answered.

## Voice replies

`/voice voice` answers a voice note with a voice note after the text, `/voice always` speaks every
reply, `/voice off` stops it. The clip carries its length, read from the file that is sent.

**A long reply is read aloud whole**, up to `voice.spoken_reply_max_chars` (200 through 20,000 characters,
default 6,000, about seven minutes). It is spoken in parts of at most 1,500 characters that end at a
sentence. ffmpeg joins them into one voice note, or into several when one would play longer than ten
minutes or be larger than Telegram takes from a bot (50 MB); each then says which one it is, "2 of 3".
Without ffmpeg every part arrives by itself. Where the voice note holds less than the message, because
of the limit, because a part could not be made or because speaking took longer than three minutes, its
last clip says that the rest is in the text. When a clip does not arrive, no later one is sent and the
chat is told. With a cloud voice the whole of what is read aloud goes to that service. Other messages
in the chat wait until the reading is sent; `/cancel` ends it, and the words stay.

If a clip cannot go as a voice note, these are tried in order:

1. Without ffmpeg, or when the conversion fails, a WAV, FLAC or Ogg/Vorbis clip goes as an audio
   file with a line that says why.
2. When Telegram refuses the voice note (the recipient can forbid them), the clip goes as an audio
   file, and as a plain file if that is refused too.
3. Without a speech engine, only the text is sent.

## Pictures and files you give Nerva in the app

In the desktop chat, **Attach** takes pictures and whole files; both can also be dropped on the message, and
pasted. Only the owner can attach anything.

**A picture** is read on your click. When your message names one, as a path or as an http(s) address that
ends in a picture's file type, the app offers **Attach** beside it. The page finds the name by itself:
nothing is opened, downloaded or told to the hub before the click. A path is a file on the computer Nerva
runs on, inside `JARVIS_FILE_ROOTS`; an address is downloaded by the hub, which refuses private addresses.
Then the picture goes through the same review as a chosen one, with its destination and your consent.

**How the agent gets it** is the setting **Images attached in the app** (`llm.image_input_mode`), and the
app says it before you send:

- `auto` (the default): the agent's own model gets the picture when it reads images and either runs in Ollama
  or the vision role is set to `auto`. Otherwise the vision model answers in the agent's place.
- `native`: only the agent's own model. When it does not read images the question is not sent, and the app
  says so.
- `described`: the vision model gets the picture and your question, and writes a description. The agent then
  answers from that text, and never sees the picture. The description goes to whatever model the agent
  uses, also one in a cloud, which is why this is not the default.

A question answered by the agent's own model keeps its pictures for seven days, over a restart too:
**Use previous image** sends one again, and **Delete** removes it. A picture that a vision model read is not
kept.
`nerva chat --image` always asks the vision model alone.

**A whole file** is a PDF, a Word, Excel, PowerPoint, OpenDocument, EPUB, RTF or notebook file, or text in
UTF-8, up to 10 MiB. A file whose text cannot be read (a scan, an archive, a program) is refused with the
reason and not kept. The agent gets the file's text, marked as content and not as your words. One message
carries up to eight files, 64,000 bytes of text from each and 128,000 together; when a file is cut, or holds
pictures the text leaves out, the app says so before you send and the model is told too.

The copy belongs to one chat and one agent. It is there after a restart under **Files kept in this chat**,
where you can send it again or delete it. It goes with the chat, and after 30 days at the latest; it shares
the folder and the limits of the files Nerva sends, described below. A file you want to discuss passage by
passage goes through **Files** instead, which keeps nothing.

## Pictures the agent looks at by itself

An agent can look at a picture during a turn, with the tool `vision_analyze`: it names the picture and asks a
question about it. The picture is one of these:

- a file inside `JARVIS_FILE_ROOTS`, where the agent may also use `file_read`;
- an http(s) address, where it may also use `web_extract`. The hub downloads it and refuses private addresses;
- a `data:` address;
- `artifact:` and the id of an image this hub made.

To read small text the agent looks at the whole picture first and then asks about a **region**: `x`, `y`,
`width` and `height` in pixels of the original, the way up the picture is shown. The region is cut out before
anything is made smaller. Every answer says how large the original is and how large the copy was that the
model got.

Who looks at it:

- the model of the chat, when it sees images in the results of its tools. Today that is Claude through its own
  API. No other model is asked;
- otherwise the image model of this computer (`NERVA_VLM_BACKEND` and `NERVA_VLM_MODEL`, or the
  [vision role](FLAGS.md)). The agent gets its words, marked as content and not as yours;
- an image model that is not on this computer gets a picture only through `vision_analyze_cloud`. Each picture
  is a card in the approvals that names the model, its address, the picture and the question. The approval
  is for that file as it was and for that model: when either changes, nothing is sent. A key or an invisible
  character in the question is taken out before the card is made, so what you read is what is asked. This tool
  is offered only while such a model is set up, and never with `NERVA_STRICT_LOCAL`, in safe mode, with cloud
  models switched off, or to a strictly local agent.

After an agent has read text or a picture from outside, it opens no new web address in the same turn. The
address of a picture it has just looked at stays open for ten minutes, so it can ask about a region. It then
sees the picture as it was when it was read, also when the address shows another one by now. A video is a
separate tool, `video_analyze` ([setup](FLAGS.md)).

## Files Nerva sends

In your own private chat a reply can carry up to four files. Nerva is told how in that turn, and
writes a line such as `MEDIA: outputs/chart.png`; the line is removed and the file follows the text.
PNG, JPEG and other pictures arrive as photos, GIFs as animations, videos as videos, sound as a
voice note and the rest as documents. A file Telegram refuses in one form is sent as a document.

- A file must be in `outputs`, `workspace/outputs`, `reports` or `media/generated` in the data
  folder, or in a folder listed in `NERVA_MEDIA_DELIVERY_DIRS`. In a `MEDIA:` line, `outputs/` means
  `workspace/outputs` first, because the file tools write there. The checks on links, hidden and
  secret-like names and size stay the same for all of them.
- A guest, a group and a turn the hub started by itself (`/bg`, `/loop`) get no files. A scheduled
  question does: see below.
- When a file is not sent, the chat gets the reason: it does not exist, it is too large, its folder
  is not allowed, or Telegram asked to wait. The thread on the Comms page shows the same. Nerva waits once per file, for up to 10 seconds; a longer wait
  is reported.
- With the Action Kernel on, a file the kernel does not grant waits as a request in the approvals.
  The request states the folder, type, size and digest. After you approve it, the file is sent only
  if it is still the same file; otherwise the chat is told it was not sent.
- A scheduled reminder with attachments sends them as the same kinds.
- The voice channel carries no files. In a message sent there, or in a notice sent to the browser, a
  `MEDIA:` line is replaced by a note with the file's name.

### In the browser and the terminal

The answer to your own question carries files the same way, under the same folders, checks and limit
of four. The line is taken out of the answer, also while it is being written. A `/btw` side question
carries no files.

- In the console's chat the files stand under the answer. A picture is shown, a sound or a video opens
  with its player when you click **Show**, and every file has **Save**. Other types, a web page or a drawing in SVG
  among them, are never opened there.
- `nerva chat -i` lists each file with a number; `/attached 2` saves the second in the current folder and
  `/attached 2 report.pdf` elsewhere. `nerva chat MESSAGE` names the files on standard error, and
  `--save-files DIR` saves them; when one cannot be saved the command ends with 1. A file that exists
  is never written over.
- An editor connected over ACP and the galaxy window at `/os/` show the names only, with the reason for a file that was refused.
- When a file is not attached, the reason stands beside the answer.
- The hub keeps a copy of each file as it was when the answer was given, in `reply-attachments` in the
  data folder. Copies go after 30 days, or earlier when they pass 256 MB or 1000 files together, the
  oldest first. Deleting a conversation or a job deletes its copies, and a deleted conversation that
  you restore comes back without them. The original stays where it was saved. A backup of the data
  folder holds the copies too.
- Only the owner gets files, and only the owner can open them (`GET /api/chat/attachments/{id}`). A
  guest's answer loses the line and says so.
- The Action Kernel is not asked here, because the file goes to the owner's own page and not to an
  outside service.

### From a scheduled question

A job that asks Nerva something can attach files too. They stay with the run (Jobs, **runs** and the
unread results), and the message names them. When the job delivers to your own private Telegram chat
the files follow the message, once, also after quiet hours; with the Action Kernel on it decides each
one as for a script's file. In any other chat or channel you get the names, and in another Telegram
chat a line that says why the files did not come. A file that Telegram does not take is reported there
and stays with the run.

### From a script

`nerva send --channel telegram -a outputs/report.pdf "the report"` sends the words and then the file,
with no model call. Repeat `-a` for up to four files; the words may be left out. A `MEDIA: PATH` line
in the message argument does the same. In a body from `--file` or a pipe such a line stays text,
because a program's output must not pick a file.

- The hub reads the file, so the path is one on the hub's machine, under the same folders and checks
  as above. A relative path starts at the shell's folder; `outputs/`, `reports/` and
  `media/generated/` mean the hub's own folders when no such file is there.
- Files go only to your own private chat with the bot, also when the message is addressed by a
  `#name`. If a group is your home channel, send `/channels name me` to the bot in the private chat
  and use `--channel '#me'`. `nerva send --list` shows which destinations take files.
- When one file may not leave, nothing is sent, the words included, and the command ends with 1 and
  the reason. When Telegram itself refuses a file, the command ends with 1 and says what did arrive.
- With the Action Kernel on, a file it refuses holds everything back, and one it leaves to you waits
  as a request: the words are sent, the output names the request, the command ends with 0, and the
  file follows after you approve it. The request is made in your conversation with the bot, so before
  you first write to the bot such a file is refused and nothing is sent.
- Each send leaves one `channel.send` record in the signed action log, also when it fails or a file is
  refused, with the type, size and digest of each file that arrived and neither its name nor its path.
  A message turned down before its files are looked at (safe mode, an unknown destination, too long)
  or by the channel's send rate leaves none.

`--key`, which keeps a repeated script from sending the same words twice, does not go with files:
the command refuses the two together and sends nothing.

Over HTTP it is `POST /api/channels/send` (admin) with `attachments`, a list of paths; a `MEDIA:` line
in its `text` is text.

Albums are not sent: each file is its own message. No live Telegram or email provider acceptance was performed for this
local implementation.
