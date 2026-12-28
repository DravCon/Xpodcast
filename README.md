# Xpodcast: Kotwal's Daily Podcast

A free, private two-host podcast, out on Wednesdays and Saturdays, on what the most credible people in AI and tech are saying, building and arguing about. (The day's breaking news is the job of the second show, [Breaking Tech](breaking/README.md).)

Every morning a GitHub Action:

1. **Fetches** the last 3 days' posts from:
   - the blogs and newsletters of the people you follow (Simon Willison, Karpathy, Import AI, Latent Space, Julia Evans, and others);
   - respected AI newsletters (Interconnects, Ahead of AI, One Useful Thing, Last Week in AI, AI as Normal Technology, Exponential View, TLDR AI, Lil'Log) and MIT Technology Review's AI section;
   - what credible AI and tech people are saying on Bluesky in their own words (Ethan Mollick, Nathan Lambert, Gary Marcus, Casey Newton and others): a free stand-in for X;
   - up to 3 notable new arXiv papers, picked by community upvotes on Hugging Face Daily Papers.
2. **Picks and de-duplicates** up to 20 items. People you follow come first, then Bluesky voices, newsletters and papers by weight (`boost` in `config.yaml`). No single source takes more than 3 slots, and anything discussed in the last 4 episodes is skipped. Each source has a one-line bio (`who`), so the hosts can say why a person's view carries weight.
3. **Writes** a 15–20 minute conversation between two hosts. **Maya** is the anchor and **Theo** is the skeptic engineer. The writer is Gemini (free tier) or Claude (optional, paid).
4. **Voices** it with Kokoro, a free open-source model that runs on the Action's CPU, and saves an MP3.
5. **Publishes** the MP3 as a GitHub Release asset and updates a podcast feed on GitHub Pages. You subscribe once on your phone.

Running cost: **$0**. GitHub Actions and Pages are free for public repos, Kokoro is open source, and Gemini's free tier covers one script a day.

## Second show: Breaking Tech

[`breaking/`](breaking/) is a separate daily show about only the tech and AI news that broke in the last 24 hours, ranked by how widely it was reported (Techmeme, major news sites, official announcements, Hacker News and Bluesky). It uses this repo's setup and keys, and has its own feed:
`https://dravcon.github.io/Xpodcast/breaking/feed.xml`. See [`breaking/README.md`](breaking/README.md).

## One-time setup (about 10 minutes)

1. **Get a free Gemini API key** at <https://aistudio.google.com/apikey>.
   In this repo go to **Settings → Secrets and variables → Actions → New repository secret**, name it `GEMINI_API_KEY` and paste the key.
2. **Turn on GitHub Pages:** **Settings → Pages → Build and deployment → Source: GitHub Actions**.
3. **Make sure the code is on the default branch** (`main`), because scheduled Actions only run there.
4. **Run it once by hand:** **Actions → Daily episode → Run workflow**. It takes about 6–8 minutes.
5. **Subscribe on your phone** with this feed URL:
   `https://dravcon.github.io/Xpodcast/feed.xml`
   - Apple Podcasts: Library → ⋯ (top right) → *Follow a Show by URL*
   - Overcast: **+** → *Add URL*
   - Pocket Casts: Search → paste the URL

After that a new episode is ready by **7 AM India time** on Wednesdays and Saturdays (`show.publish_days` in `config.yaml`; Breaking Tech is daily). The run starts at 5:53 AM IST (00:23 UTC). To change it, edit the `cron` line in `.github/workflows/daily.yml`; cron times are in UTC, which is IST minus 5:30.

## Customize

Everything lives in [`config.yaml`](config.yaml):

| Want to… | Change |
|---|---|
| Add or remove sources | `sources.rss` (any RSS/Atom feed; `boost:` sets its priority), `sources.arxiv`, `sources.hackernews` |
| Test every source from GitHub | Actions → **Check sources** → Run workflow |
| Update the feeds after changing a title, cover or description | Actions → **Rebuild feeds** → Run workflow (no new audio) |
| Longer or shorter episodes | `episode.min_minutes` / `episode.max_minutes` |
| Different topics emphasised | `interests` |
| Host names, personalities or voices | `hosts` (Kokoro voices: `af_heart`, `af_bella`, `am_michael`, `am_adam`, `bf_emma`, `bm_george`, …) |
| Better voices | `tts.engine: gemini` (uses the same Gemini key; its free tier may be rate-limited) |
| Claude as the writer | `writer.engine: anthropic` and add an `ANTHROPIC_API_KEY` secret (paid, roughly cents per episode) |

The writing instructions for the hosts are in [`prompts/script_writer.md`](prompts/script_writer.md).

Each day's files are saved in `episodes/<date>/`:
- `digest.json`: the stories collected
- `script.json`: the dialogue
- `episode.json`: audio link and show notes

## Spoken production note

Every episode opens with a short note: whether there was a fallback, who wrote it, what the fact-check did, and whose voices you hear. The text comes from what really happened ([`xpodcast/note.py`](xpodcast/note.py)), not from the AI writer. Turn it off with `show.spoken_note: false`.

## Quality reviews

- **Daily (free, automatic).** After each episode, `python -m reviewer daily` scores it out of 100 and saves `review.json` beside it. It checks for the backup writer or voices, late or short episodes, stories stretched out of too little text, repeated subjects and worn-out phrases. If something serious went wrong (backup writer, backup voices, no episode) it opens a GitHub issue. The score doesn't judge accuracy or how good the conversation is.
- **Fact-check before recording (paid, on).** Turn it off with `editor.enabled: false` in a show's config. An AI editor compares the script with its sources, corrects wrong lines and scores each story. One extra OpenRouter call per episode.
- **Weekly.** A scheduled Claude task follows [`reviewer/WEEKLY.md`](reviewer/WEEKLY.md): it reads the week's scripts against their sources, rates both shows, and makes at most two changes to the prompts or settings. `python -m reviewer guard` stops it from touching code, hosts, AI models or anything that costs money. Reports and a change log are in [`reviews/`](reviews/).

## Switching the AI writer (OpenRouter)

[OpenRouter](https://openrouter.ai) gives you one API key for hundreds of models, so you can swap the script writer without code changes.

1. Create a key at <https://openrouter.ai/keys>, add a few dollars of credit, and save it as the repository secret `OPENROUTER_API_KEY`.
2. **See models and prices:** Actions → **OpenRouter models** → Run workflow. The run summary lists each model with its estimated cost per episode (typically $0.01–$0.70).
3. **Compare writers on the same stories:** Actions → **Writer bake-off** → Run workflow, and list the models to try (for example `gemini,openai/gpt-6.2-sol,google/gemini-4-neon`). The run summary shows length, real cost, time and an excerpt for each. The full scripts are attached as a download. Nothing is published.
4. **Use the winner every day:** in `config.yaml`, set `writer.engine: openrouter` and `writer.openrouter_model: <model id>`. Optionally add backups in `openrouter_fallbacks`.
5. **Try a model for one episode only:** Actions → **Daily episode** → Run workflow → set *writer* to `openrouter` and *writer_model* to the model id.

## Your X following list (free)

1. On x.com: **Settings → Your account → Download an archive of your data**. X emails you when it's ready.
2. Open `x.com/<your_handle>/following`, scroll to the bottom, then select all, copy and paste into `data/following.txt`.
3. Run:
   ```bash
   python -m xpodcast following --archive data/following.js --paste data/following.txt
   ```
   This writes `data/following.csv` with handle, name, topic tags, bio and link.

`data/` is git-ignored. **Never commit your archive**: it contains your DMs, and this repo is public.

## Run locally

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...            # free key from aistudio.google.com
python -m xpodcast check-feeds       # check every RSS feed
python -m xpodcast run --publish local
python -m http.server -d site 8000   # open http://localhost:8000
python -m pytest -q                  # offline tests
```

## Privacy note

The repo, and therefore the feed URL, is public. It is marked `itunes:block` so it won't appear in podcast directories, but anyone with the link can listen. To keep it fully private, make the repo private and move hosting to a private bucket (for example the Cloudflare R2 free tier). That variant is not built yet.
