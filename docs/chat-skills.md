# Use several skills in a conversation

Choose procedures you have reviewed and a local model. You need owner access. The examples below assume you have installed two procedures called `outline` and `edit`. Substitute names from your own catalog.

## For one desktop message

1. In Chat, select the recipient and write the instruction.
2. Open the message options and choose **Skills** (**Abilități** in Romanian). Select a procedure. Reopen the picker to add another, up to five.
3. Check the numbered order, move entries with the arrows or remove one. Check the slash names at the start of the message before sending. Picking a skill leaves the draft unsent.
4. Send and check the load notice. You can also type `/outline /edit Summarize this note`.

The picker edits the current message. Switching recipients or conversations clears the tracked selection. Normal slash behavior applies, including short carry-over of eligible recent reads. A later change in availability can leave a typed stack with a skipped member. Check the notice before relying on its output.

## For repeated text turns in the terminal

Run `nerva chat -i --skills outline,edit`. Repeating the short option as `-s outline -s edit` also works. Use **/preload** to inspect the selection and **/preload clear** to stop requesting it. For one scripted question use `nerva chat -s outline "Draft a plan"`.

The terminal sends the selected names separately on each ordinary text turn. Your original question stays in history. The hub checks the selected recipient and reads the procedures again each time. If any selection is unavailable or cannot fit, the turn refuses the stack. Cloud chat cannot accept this expanded context. Automatic lookups are skipped. Existing permissions still govern tools and any external actions they perform.

The selection lives in this terminal conversation. Changing recipients or starting another conversation clears it. Clearing also drops queued messages that depended on the selection and tells you how many were dropped. Interactive slash commands and image turns skip the selection. Clearing does not erase history or independent recent reads. Preloading itself adds nothing to automatic carry-over. A hub without this request field needs an update.

These controls cover desktop and terminal. Native mobile remains frozen. The history keeps the message you typed, and a title made from it uses those words, not the text of the procedures.

## How uses and views are counted

**Skill Switches** shows how often each procedure was used and viewed. `nerva skills list` shows the uses and when the last one happened. The two counts are kept apart and survive a restart.

- When the model reads a procedure, or one of its files, in full, that is one view and one use.
- When the model already has that copy and gets a short reminder instead, only the view is counted.
- Running one of the procedure's commands is a use, not a view.
- A procedure you load with a slash command, a stack or **/preload** still counts as a view only.
- A refused read counts nothing.

A procedure you installed or wrote yourself joins the learning journey once it has a use.
