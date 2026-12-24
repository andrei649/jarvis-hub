# Calendar

> Pepper's Google Calendar — read today's agenda, create events, check availability

**Version:** 0.3.0
**Author:** claude
**Agents:** pepper

## Usage
Uses the Google sign-in you make in the Console (Connect, Integrations, Google
Calendar); a new sign-in or a disconnect counts from the next question. Without
one, or when Google refuses, it says which. `GOOGLE_CALENDAR_TOKEN` in `.env` is
only an override: it lasts about an hour and is not renewed, so leave it empty.

## Commands
- `today <input>` — list today's events with the time each starts
- `add_event <input>` — create an event: `<title>|<start ISO>|<end ISO>`
- `free <input>` — "am I free [tomorrow at 3pm]?" / "când sunt liber?". With a
  concrete time → yes/no via `am_i_free`. Without one → lists the day's remaining
  free slots (today by default). Understands today/tomorrow/azi/mâine + an hour
  (`3pm`, `15:30`, `la 3`).

## Example Output
```
Agenda de azi (2):
- toată ziua Conferință
- 14:00 Review Q2
Eveniment creat: „Meeting” (2026-06-01T10:00 – 2026-06-01T11:00). [abc123]
Da, ești liber pe 21 Jun 15:00.
Sloturi libere azi (3):
- 11:00–11:30
- 11:30–12:00
- 16:00–16:30
```
