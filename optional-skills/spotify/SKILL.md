# Spotify

> Jerome's Spotify playback control — search, play, pause, skip, now playing

**Version:** 0.2.1
**Author:** claude
**Agents:** jerome

## Usage
Uses the Spotify sign-in you make in the Console (Connect, OAuth sign-ins); a new
sign-in or a disconnect counts from the next message. Spotify plays on the device
where you last used it, and needs a Premium account for that. Without a sign-in, an
active device or Premium, the answer says which one is missing. While the emergency
stop is on, nothing is played, paused or skipped.

Ask in plain words, in English or Romanian:

- `play <track>`, `play the album <name>`, `play the <name> playlist`, `pune piesa <nume>`
- `play` or `resume the music`, `pause` or `oprește muzica`
- `skip this song`, `următoarea piesă`
- `what is playing`, `ce cântă`

A message that is not about music goes to the assistant as usual: `play chess with me`,
`pause the backup`. What follows `play` is a title unless the skill knows it as one of the
other things people play, like a common game, a video or a part; one it does not know is
searched on Spotify. When a title is taken for one of those, say `play the song <title>`.
A title with `!`, `?` or a full stop inside needs `play_focus <title>`. The commands below
work as they are written there, in a message of up to 200 characters.

A guest (another person who writes to the assistant) can use it only after you share
the skill `Spotify` with guests. What you write to an agent that works only on this
computer (Frigga, Ultron, Howard) is not sent to Spotify.

`SPOTIFY_REFRESH_TOKEN` in `.env` is only an override: it goes before the sign-in and
renews itself. Leave it and `SPOTIFY_ACCESS_TOKEN`, which lasts an hour, empty.

## Commands
- `play_focus <input>` — play the best match for `<input>`: a track, `album <name>` or `playlist <name>`
- `resume_playback` — go on with what was playing
- `pause` — pause current playback
- `skip` — skip to the next track
- `now_playing` — show the currently playing track

## Example Output
```
Pun „Weightless” — Marconi Union. 🎧
Acum: „Weightless” — Marconi Union.
```
