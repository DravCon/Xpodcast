# Breaking Tech

The second Xpodcast show: a 10–14 minute daily briefing on the tech and AI news that broke in the **last 24 hours**. Two hosts, **Ava** (the anchor) and **Leo** (the analyst), cover 5–10 stories (fewer on a quiet day), lead with the biggest, and say who is reporting what.

**Subscribe:** `https://dravcon.github.io/Xpodcast/breaking/feed.xml`
(Apple Podcasts: Library → ⋯ → *Follow a Show by URL*; Overcast / Pocket Casts: *Add URL*.)

A new episode is ready around **6:30 AM India time** every day. It runs right after the main show and uses the same free GitHub setup and API keys, so there is nothing extra to set up.

## How it picks the news

1. **Collects** every headline from the last 24 hours (no paid APIs):
   - **Techmeme**: the day's top tech stories as picked by its editors, with how many other outlets and people are covering each one;
   - **news sites**: The Verge, TechCrunch, Ars Technica, Bloomberg, the New York Times, Wired, the BBC, MIT Technology Review, The Decoder, 404 Media and more;
   - **official announcements**: OpenAI, Anthropic, Google DeepMind, Google AI, Microsoft, NVIDIA, Apple, Meta, GitHub, Hugging Face, Mistral;
   - **Hacker News** stories with 100+ points;
   - links shared on **Bluesky** by tech journalists and researchers (Casey Newton, Kara Swisher, Simon Willison, Ethan Mollick and others).
2. **Drops** what isn't news: deals, how-tos, puzzle hints, Ask HN, podcasts and newsletters.
3. **Groups** headlines about the same story across outlets.
4. **Ranks** each story by how widely it was reported and by whom: an official announcement or a Techmeme top story counts more than one small blog, and Hacker News points and Bluesky shares add to it. AI and big-tech stories get a small boost; small funding rounds get a penalty. Stories below a minimum score (`min_score`) are left out, so a story only on Hacker News, or one minor report, doesn't make the show.
5. **Skips** stories already covered in the last two episodes (unless there is a real update), and anything the main show discussed that morning.
6. Hands the top 16 to the writer, with the best article for each (or another outlet's if the first is paywalled).

## Customize

Everything is in [`config.yaml`](config.yaml): sources and their weights, Bluesky accounts, interests, length, hosts and voices. The hosts' instructions are in [`prompt.md`](prompt.md). Each day's files are saved in `breaking/episodes/<date>/`.

To check every source from GitHub's servers and preview today's stories: **Actions → Check sources → Run workflow** (see the *breaking* job).

## Run locally

```bash
python -m breaking check-sources
python -m breaking fetch            # today's stories -> breaking/episodes/<date>/digest.json
python -m breaking run --publish local
```

## How it fits in the repo

- `breaking/`: this show's code (Techmeme and Bluesky sources, ranking), settings, prompt and episodes.
- The writer, voices and publishing code are shared with the main show (`xpodcast/`).
- `.github/workflows/breaking.yml` runs it daily. Both shows share one GitHub Pages site (the main feed at `/feed.xml`, this one at `/breaking/feed.xml`), so each daily run rebuilds both feeds.
