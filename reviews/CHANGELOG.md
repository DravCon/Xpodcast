# Changes to how the shows are made

Newest first. Each entry says how the next review will tell whether it worked.

| Date | File | Change | Problem | How we'll know |
|---|---|---|---|---|
| 2027-01-01 | `reviewer/editor.py` | The fact-check sees the same text and related headlines as the writer for stories outside the main segments, not just 300 characters (approved by Avinash) | It removed true closing items in all 5 episodes it checked: 9 of its 12 corrections were wrong | Compare each closing correction in `fact_check` with `digest.json`: none removes something the sources say |
| 2027-01-01 | `config.yaml` | Describe Latent Space, Exponential View and Hamel Husain's blog as publications with several writers, to be credited by name unless the text shows who wrote it | Articles by other people were credited to the founder 6 times between 18 and 30 December (e.g. Meg Tanaka's to Swyx) | Check `author` in `digest.json` against who the script credits: no mismatches |
| 2027-01-01 | `breaking/prompt.md` | One caveat per story, then something new; replaces "call out hype about twice in the episode" | "An option, not a stake" style corrections in nearly every story, over 10 an episode on 29 Dec, 30 Dec and 1 Jan | Count those lines: at most one per story, with unconfirmed claims still marked as such |
| 2026-12-28 | `config.yaml`, `breaking/config.yaml` | All voices get "Kotwal" as "Kote-vaal" | Avinash compared three samples and chose this one, because it works in the backup voices too | - |
| 2026-12-28 | `config.yaml` | Renamed "Kotwal's Daily Podcast" to "Kotwal's Tech Podcast" | It's no longer daily | - |
| 2026-12-28 | `config.yaml`, `prompts/script_writer.md`, `daily.yml` | Main show moves from daily to Wednesdays and Saturdays, with 5-7 ideas instead of 6-9 | Not enough strong ideas for every day; both shows felt alike | Story-choice and depth scores go up; no repeats |
| 2026-12-28 | `config.yaml`, `breaking/config.yaml` | Say "Kotwal" as KOHT-waal | Voices said KAHT-wul | Avinash confirms by ear |
| 2026-12-28 | `art/` | New, clearly different covers | The two shows looked alike | - |
| 2026-12-28 | `xpodcast/note.py`, both configs | Open every episode with a spoken note on fallbacks, writer, fact-check and voices | Avinash asked for it: two days of backup-writer episodes gave no sign of it | The note matches `script.json` and `episode.json` |
| 2026-12-28 | `breaking/sources.py` | Read each Techmeme story separately, even when several share one block of the page | Unrelated articles were attached to the first story in a block, which raised its rank and could reach the script; other stories lost their coverage | Related articles in `digest.json` are about the same story |
| 2026-12-28 | `xpodcast/write.py`, `prompts/script_writer.md` | Never close on a company's offer; credit quoted words to the person who wrote them | Dec 28: closed on a LangChain offer; credited Armin Ronacher's words to Simon Willison | Weekly accuracy score |
| 2026-12-27 | `config.yaml`, `breaking/config.yaml` | Turn on the fact-check before recording | Dec 27 errors: iOS instead of macOS, an invented closing item | `fact_check` in `script.json` shows useful corrections; fewer errors in the weekly review |
| 2026-12-27 | `xpodcast/fetch.py`, `config.yaml` | Read the full article when a feed has only a blurb; leave out stories that still have under 400 characters | 19 of 107 stories in the main show were built on under 800 characters, one on 146 | "stretched stories" disappears from the daily review |
| 2026-12-27 | `xpodcast/write.py` | Cap a story's length by how much source text it has | same | same |
| 2026-12-27 | `xpodcast/fetch.py`, `breaking/fetch.py` | Tell the writer the topics and closing items of recent episodes | The main show discussed grading AI agents on Dec 15, 16, 17 and 22 | "repeats" becomes rare |
| 2026-12-27 | `xpodcast/write.py`, both prompts | Limit pet phrases per episode | "All over the tech press" in 14 of 15 Breaking Tech episodes | "worn-out phrases" becomes rare |
| 2026-12-27 | `xpodcast/write.py`, both prompts | Closing item must come from the sources; no invented motives; credit the right outlet; mention sponsorship | Dec 27 errors | Weekly accuracy score |
| 2026-12-27 | `config.yaml` | LangChain's company blog: at most one slot a day; skip small package releases | LangChain's posts were used 19 times in two weeks, as often as Latent Space | Weekly story-choice score |
