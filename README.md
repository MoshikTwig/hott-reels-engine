# Head of the Table Talk Reels engine

Makes a branded, original 30 to 40 second vertical Reel every day, for free:

1. Reads the wrestling RSS feeds (or picks an evergreen topic from `topics.yaml`).
2. Writes the script and caption with the free Gemini API, following the brand rules.
3. Narrates it with free Microsoft neural voices (`edge-tts`).
4. Finds real, freely licensed photos of the wrestlers on Wikimedia Commons (credited in the caption), adds slow zoom, a gold headline bar and word-by-word captions, and renders the video with FFmpeg.
5. Sends the Reel and caption to Telegram for review. Nothing is posted automatically yet.

## Daily news posts

Every day just after 10:00 Israel time, when Gemini's free daily quota starts over, `.github/workflows/news-posts.yml` reads the feeds, picks the 3 stories fans will care about most, and makes a finished post for each:

- A branded 1080x1350 image: the article's own main photo, a big headline with the wrestler's name in gold, a BREAKING / REPORT / RUMOR tag and the logo. Stories without a usable photo are skipped.
- One caption for Facebook and Instagram: a capitals headline, the facts (rumors labeled), a question for the comments and hashtags starting with `#HeadOfTheTableTalk`. No source names or links to other websites, since Facebook shows posts that send people away to fewer people.

After the news, it adds one **Table Debate** post: a hot take or question about another of the day's stories, on that story's own photo, with the page's opinion and a question for fans.

The images and captions arrive in Telegram ready to post.

### Getting the facts right

- The posts are written from the full article (from the feed, or else the article's page), because feed summaries stop in the middle of a sentence. When it can't be read, the summary is used. The article text is only kept in memory: it is never saved in the queue.
- `engine/factcheck.py` then checks every post against its story. Plain rules correct misspelled names and catch match results and title changes the story doesn't have, disqualification wins shown as normal wins, and copied sentences. After that Gemini compares each claim with the story and corrects it. A post that can't be made right is dropped and a spare takes its place, so some days may have fewer posts. If Gemini doesn't answer, the rules alone decide, and a post whose headline may hold a misspelled name is dropped.
- The run's log shows each correction and each dropped post, in lines that start with `Fact check:`.
- The daily Reel works the same way: its script is written from the full article, and its title, voice lines, screen texts, headlines, vote options and caption are checked before the video is made. A script that can't be corrected is written once more, and after that another story is used. It may only promise "the real reason" when the article states one: the writer has to hand over that sentence, and the check looks it up in the article. If the check itself breaks, the Reel still comes, and it only goes live after a tap on **Post it** in Telegram.

### Automatic posting

The news posts go live by themselves at 11:00, 15:00 and 19:00 Israel time and the Table Debate post at 07:00 the next morning, and Telegram gets a message for each. The repository variable `PUBLISH_VIA` chooses how:

- `make` (or not set): through the Make.com scenario.
- `meta`: straight to Facebook and Instagram through Meta's Graph API, with the `META_PAGE_TOKEN` secret (the token of a system user who manages the Page, or a Page token; `META_PAGE_ID` picks the Page when it manages several). Telegram gets the link of each live post. A post that fails is tried again in the same run and at the next posting times (3 in all), and a place that already has the post is never sent it twice. Approved Reels work the same way.

To test the Meta connection without posting, also while Make does the posting: **Actions → Publish queued posts** with **check_meta** ticked. To go back to Make, set the variable to `make`. Every evening at 20:00 Tick looks at the token by itself and warns on Telegram when it stopped working or lost a permission, so there is a night to fix it before the next post.

Run it by hand from **Actions → Daily news posts**. Tick **dry_run** to only make the posts, saved under the run's **Artifacts**.

## Reel formats

| Format | When | What |
| --- | --- | --- |
| `who_said_it` | Mon, Sat | Quiz: a famous quote, 3 seconds to guess in the comments, then the reveal |
| `table_report` | Tue, Fri | News breakdown from the feeds, with CONFIRMED / RUMOR stamps |
| `said_it_best` | Wed | One legendary promo line and the story behind it |
| `behind_character` | Thu | A true story about the real person behind a wrestler |
| `classic_rewind` | Sun | A legendary moment from `topics.yaml` |
| `verdict` | by hand | A debate from `topics.yaml`, ending with a vote |

Change the days in `config.yaml`, and add topics to the end of `topics.yaml`.

## Setup (one time)

Add these in **Settings → Secrets and variables → Actions → New repository secret**:

| Secret | Where to get it |
| --- | --- |
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey) → Create API key |
| `TELEGRAM_BOT_TOKEN` | Message `@BotFather` on Telegram → `/newbot` |
| `TELEGRAM_CHAT_ID` | Send your bot any message, then open `https://api.telegram.org/bot<TOKEN>/getUpdates` and copy `chat.id` |

Optional: drop royalty-free `.mp3` tracks (for example from the YouTube Audio Library) in `assets/music/`.

## Running it

- Automatically every day at 06:00 UTC.
- By hand: **Actions → Make a Reel → Run workflow**, and choose a format.
- The video and caption are attached to each run under **Artifacts**, and sent to Telegram if set up.

Locally:

```bash
pip install -r requirements.txt   # needs ffmpeg installed too
GEMINI_API_KEY=... python -m engine.run --format verdict
python -m engine.run --script examples/montreal-screwjob.json --no-notify   # no AI needed
```

## Content rules the engine enforces

- English only, no footage or images of real wrestlers, only our own graphics and narration.
- The first hashtag is always `#HeadOfTheTableTalk`.
- Unconfirmed news is labeled "Reportedly" or "Rumor".
