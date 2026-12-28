# Changes to how the shows are made

Newest first. Each entry says how the next review will tell whether it worked.

| Date | File | Change | Problem | How we'll know |
|---|---|---|---|---|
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
