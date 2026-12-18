# vox-watcher

The watcher checks VOX Egypt for **Dune** or **Doomsday** at **City Centre Almaza** by default.
Keywords match any part of a name, ignoring case. For example, `Doomsday` matches
both `Avengers: Doomsday` and `Avengers: Doomsday (Infinity Vision)`.

## Telegram commands

Send these in the chat configured by `TELEGRAM_CHAT_ID`. The watcher reads commands
before checking VOX on each scheduled run, usually every five minutes. GitHub Actions
can run late. Use **Run workflow** in `run` mode for an earlier check.

| Command | Effect |
| --- | --- |
| `/filters` | Show the active lists and command examples |
| `/movies Dune, Doomsday` | Replace the movie list with two keywords |
| `/cinemas Almaza` | Limit booking alerts to Almaza |
| `/cinemas Almaza, Mall of Egypt` | Accept either cinema |
| `/movies all` | Allow every movie at the selected cinemas |
| `/cinemas all` | Allow every cinema and enable new listing alerts |

Each list is independent. Include all keywords you want to keep when replacing a list.
With a cinema filter, the bot waits for a showtime at a matching cinema. It skips
listings without a confirmed venue and only includes matching cinemas in alerts.
The watcher keeps its previous alert history, so it won't resend known bookings.

## Configuration and storage

- The workflow uses the `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_ID` secrets. Local runs
  read the same settings from the environment or a local `.env` file.
- Nonempty `WATCH_MOVIES` and `WATCH_CINEMAS` repository variables or local settings
  override the starting defaults. Telegram commands take priority for each list.
- The workflow commits saved filter keywords and the Telegram update offset to
  `state.json`. Anyone with access to the repository history can read saved keywords.
  Only send movie and cinema names in filter commands.
- Use a dedicated bot. The watcher reads updates with
  [Telegram getUpdates](https://core.telegram.org/bots/api#getupdates), which requires
  polling without an active webhook. Anyone in the configured chat can change its filters.

Run `python -m unittest -v` with `requests` and `beautifulsoup4` installed to test
the watcher offline. The tests use temporary state and simulated Telegram updates.
