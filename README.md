# MediaCollect

Collects profiles, posts, reels, stories, hashtag results and media files from Instagram, Facebook, Twitter (X) and Threads through [Apify](https://apify.com) actors, and stores them in one MySQL schema shared by all platforms.

- [Setup guide (中文)](SETUP.md)
- [Architecture and how to add a platform](ARCHITECTURE.md)

## Quick start

Requires Python 3.10+, MySQL 8.0.19+ and at least one Apify token.

```bash
pip install -r requirements.txt
cp .env.example .env                    # fill in the Apify token and database login
cp accounts.example.txt accounts.txt    # list the accounts to collect
mysql -u your_user -p -e "CREATE DATABASE IF NOT EXISTS crawler CHARACTER SET utf8mb4"
mysql -u your_user -p < init_unified_database.sql
mysql -u your_user -p < init_instagram_extras.sql # highlights, tagged posts and views
mysql -u your_user -p < init_logs_database.sql    # run log, in a separate `logs` database

python main.py --mode single --platform instagram --username nasa
```

## Usage

### Modes

| Command | What it collects |
|---|---|
| `python main.py` | Asks for the platform and target |
| `python main.py --mode single --platform instagram --username nasa` | One user |
| `python main.py --mode daily` | Every account in `accounts.txt` on an enabled platform |
| `python main.py --mode batch --platform twitter` | Every user already in the database for one platform |
| `python main.py --mode all` | The same, for every enabled platform |
| `python main.py --mode extras` | Instagram highlights and tagged posts, now; every account in `accounts.txt`, or one with `--username` |
| `python main.py --mode hashtag --platform instagram --hashtag "travel,food"` | Hashtag results |

`python main.py --help` lists every option.

`daily`, `batch`, `all` and `extras` take a lock file, so a second run started by mistake stops immediately.

### Limits and time ranges (single user)

```bash
python main.py --mode single --platform instagram --username nasa \
  --post-limit 20 --reel-limit 0 --story-limit 5
python main.py --mode single --platform facebook --username nasa \
  --posts-newer-than "2 months" --caption-text
```

A limit of `0` skips that kind of content. Options you leave out use `PLATFORM_SETTINGS`.

### Parallel runs

```bash
python main.py --mode daily --async --concurrent-limit 5
python main.py --mode daily --multiprocess --num-processes 4
```

Collection mostly waits for Apify, so threads (`--async`) are usually enough.

### Hashtags over a long period

```bash
python batch_time_collector.py --platform twitter --hashtag AI \
  --start-time 2024-01 --end-time 2025-01 --split-strategy months --interval-size 1
```

For hashtags, only the Twitter actor can search by date, so only Twitter is split into intervals. Instagram and Threads are fetched once and then filtered to the range, which cannot reach older posts than the actor returns.

### Scheduled runs

Point Windows Task Scheduler or cron at `python /path/to/MediaCollect/main.py --mode daily`. Settings, logs and media paths do not depend on the working directory.

Stories disappear after 24 hours, so run at least once a day.

`daily`, `batch` and `all` fetch the Instagram stories of all accounts together, up to 50 per actor run, because that actor charges for each start. `single` starts it once per user, so prefer a batch mode for several accounts.

### Highlights and tagged posts

After the normal collection, `daily` also fetches content that does not need a daily check. The kinds and the days between two attempts are set by `extras` in `PLATFORM_SETTINGS`; remove a kind to turn it off. A failed attempt also counts, so a broken actor is not paid for every day. `--mode extras` ignores the interval.

- **Highlights**: listed first, which costs next to nothing. Content costs about $0.0035 per story, so only the first `highlight_limit` highlights are checked, and only when one of them is not in the database yet. The list is roughly ordered by last update, so a new highlight can be missed if two older ones were updated after it. The log shows how many are not stored yet. Stories added later to a stored highlight are not looked for.
  To fetch every old highlight of a user once:

  ```bash
  python main.py --mode extras --username nasa --full-highlights
  ```

  This can be expensive: an account with 22 highlights and 1,162 stories cost $4.
- **Tagged posts**: the latest posts in which other accounts tagged the user, `tagged_limit` per attempt. The user's own posts are left out. The actor cannot filter by date, so posts that are already stored are paid for again.

## Supported platforms

| Platform | Users | Hashtags | Time range | Enabled by default |
|---|---|---|---|---|
| Instagram | Profile, posts, reels, stories, highlights, tagged posts | Posts or reels | Users only; last 7 days unless specified | Yes |
| Facebook | Page, posts, photos | – | Users | No |
| Twitter (X) | Profile, tweets | Yes | Users and hashtags | Yes |
| Threads | Profile, threads | Yes | Users only; last 3 days unless specified | Yes |

Limits of the X and Threads actors:

- **X**: each run returns at most the 20 latest tweets on the Apify free plan. The profile is read from the author of those tweets, so it has no bio or following count, and an account without tweets is reported as failed. A time range uses the actor's search instead, which returns no view counts and sometimes no like counts; counts that are already stored are kept.
- **Threads**: `profile_interval_days` sets how often the profile is fetched, because it costs more than the posts of a normal day. Posts of the last 3 days are fetched again on every run, which updates their counts. Private accounts cannot be collected.
- **X hashtags** use a different actor and are searched as keywords, so tweets that mention the word without `#` are included. `--results-limit` applies to each hashtag, but one search often stops after 20 to 90 tweets even when the limit is higher. To get more, split the period into short intervals with `batch_time_collector.py`, for example `--split-strategy days --interval-size 1`. Dates are in UTC. A search normally takes under a minute, but can take about three when the actor has to switch its connection.

The actors in use are listed under `APIFY_ACTORS` in [config/platform_config.py](config/platform_config.py).

## Configuration

Secrets and paths live in `.env`; see [SETUP.md](SETUP.md). Behaviour lives in [config/platform_config.py](config/platform_config.py):

| Setting | Purpose |
|---|---|
| `PLATFORM_SETTINGS` | Per platform: on/off, limits, time range, media download |
| `APIFY_ACTORS` | Actor used for each kind of content |
| `MIN_DELAY`, `MAX_DELAY`, `BATCH_SIZE`, `BATCH_DELAY_*` | Pauses between users in sequential runs |
| `RETRY_COUNT`, `DOWNLOAD_TIMEOUT` | Media download retries and timeout |
| `FIELD_TRANSFORMERS` | Conversions applied to a column before it is saved |

With several Apify tokens, the one with the most remaining quota is used first, and a token that runs out is replaced by the next one during the run.

## Output

### Media

Files are saved as `<MEDIA_FOLDER_PATH>/<username>/<post_id>_<index>.<ext>`; hashtag results go to `hashtag_<first tag>/` and tagged posts to `tagged_<username>/`. Highlights use the user's own folder. Files that already exist are skipped.

### Database

| Table | Content | Unique key |
|---|---|---|
| `social_users` | One profile snapshot per collection, so follower history is kept | – |
| `social_posts` | Posts, tweets, reels, threads | `platform, post_id` |
| `social_stories` | Stories | `platform, post_id` |
| `social_hashtag_posts` | Hashtag results | `platform, hashtag, post_id` |
| `social_highlight_stories` | Stories kept in highlights | `platform, highlight_id, post_id` |
| `social_tagged_posts` | Posts by others that tag a collected user (`username`) | `platform, username, post_id` |
| `collection_history` | One row per collection attempt; `highlights_<username>` and `tagged_<username>` for extras | – |

These views read details out of `raw_data`, also for data collected earlier:

| View | Content |
|---|---|
| `v_social_story_stickers` | Mentions, links and shared posts in stories |
| `v_social_post_people` | Tagged people and coauthors of Instagram posts |
| `v_social_post_music` | Artist and song of Instagram reels |
| `v_social_post_metric_history` | Likes and comments of recent posts at each profile collection |

Searching several hashtags at once stores them together, for example `travel,food`, in the `hashtag` column; run them separately to keep them apart. Collecting a post again updates its row. `created_at` on posts and stories is the publish time in UTC; `create_time` is the local time of collection. The full actor response is kept in `raw_data`.

```sql
-- Targets that failed or were only partly collected in the last 7 days
SELECT started_at, platform, username, success, error_message
FROM collection_history
WHERE started_at >= NOW() - INTERVAL 7 DAY AND error_message IS NOT NULL
ORDER BY started_at DESC;

-- Latest profile of every user
SELECT u.platform, u.username, u.follower_count, u.create_time
FROM social_users u
JOIN (SELECT MAX(id) AS id FROM social_users GROUP BY platform, username) latest USING (id);

-- Most liked posts
SELECT platform, author_username, like_count, post_url
FROM social_posts
ORDER BY like_count DESC
LIMIT 20;
```

## Checking for failures

Every target ends in one of three states:

| State | `success` | `error_message` |
|---|---|---|
| Success | 1 | NULL |
| Partial: some content or media could not be fetched | 1 | Reason |
| Failed: no profile, or the database write failed | 0 | Reason |

- **Discord**: if `DISCORD_WEBHOOK_URL` is set, a run with any failed or partial target sends one summary.
- **Exit code**: `1` if any target failed, otherwise `0`.
- **Run log**: every run and every log line is stored in MySQL; see below.
- **Log files**: `logs/MediaCollect_YYYY-MM-DD.log` in the project folder, kept for 30 days. They are also written when MySQL is unavailable.

| Message | Meaning |
|---|---|
| `全部 N 個 Apify Token 的額度都已用完` | Every token has used its monthly quota. Add one or wait for the reset. |
| `查無使用者資料` | The account does not exist, was renamed, or is not visible to the actor. |
| `回傳 N 筆，但格式無法辨識` | The actor changed its output. Update that platform's parser. |
| `媒體下載失敗` | A media URL expired or was refused. Collecting the user again gets a new URL while the post is still in range. |
| `另一個 MediaCollect 實例正在執行` | Another batch run holds the lock. |

### Run log

Two tables in the `logs` database (`LOG_DB_NAME` in `.env`; leave it empty to log to files only):

| Table | Content |
|---|---|
| `mediacollect_runs` | One row per program run: arguments, status, counts, error, heartbeat |
| `mediacollect_logs` | Every log line with its run, platform, target and traceback; kept for 90 days |

The row in `mediacollect_runs` is written when the run starts, so a run that never finished is visible too. Counts are filled in at the end; for a run that did not finish, look in `mediacollect_logs`.

| `status` | Meaning |
|---|---|
| `running` | In progress. `last_seen_at` is updated every 30 seconds; if it is minutes old, the process is gone. |
| `success`, `partial`, `failed` | Finished; `failed` means at least one target failed or the run could not start |
| `crashed` | Stopped by an unexpected exception; the traceback is in `mediacollect_logs` |
| `interrupted` | Stopped with Ctrl+C |
| `lost` | Killed or the computer went down. Set by the next run on the same computer, once the heartbeat is 10 minutes old; it changes back if the run was only asleep. |

```sql
-- Recent runs
SELECT id, mode, status, success_count, partial_count, failed_count, started_at, finished_at, error_message
FROM logs.mediacollect_runs ORDER BY id DESC LIMIT 20;

-- Everything that happened in one run
SELECT logged_at, level, component, target, message
FROM logs.mediacollect_logs WHERE run_id = 123 ORDER BY logged_at, id;

-- What is a run doing right now?
SELECT r.id, r.last_seen_at, l.logged_at, l.target, l.message
FROM logs.mediacollect_runs r
JOIN logs.mediacollect_logs l ON l.id = (SELECT MAX(id) FROM logs.mediacollect_logs WHERE run_id = r.id)
WHERE r.status = 'running';

-- Problems in the last 7 days
SELECT logged_at, run_id, level, platform, target, message, traceback
FROM logs.mediacollect_logs
WHERE level IN ('WARNING', 'ERROR', 'CRITICAL') AND logged_at >= NOW() - INTERVAL 7 DAY
ORDER BY logged_at DESC;
```

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use no network, database or Apify quota.

## Legal

For education and research. You are responsible for following the terms of each platform and of Apify, and the privacy laws that apply to the data you collect.
