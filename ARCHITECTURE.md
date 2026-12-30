# Architecture

## Flow

```
main.py / batch_time_collector.py        parse arguments, pick the targets
        │
        ▼
core/crawler.py  SocialMediaCrawler      collect → save → download media → history → report
        │
        ├─ core/batch.py                 sequential, threads or processes
        ├─ core/factory.py               platform name → collector class
        │       └─ platforms/*.py        actor inputs and parsers
        │               └─ core/base_collector.py    shared collection flow
        │                       ├─ core/apify_runner.py       tokens, actor runs, error detection
        │                       └─ lib/media_downloader.py    file downloads
        ├─ core/database_manager.py      MySQL
        └─ lib/discord_notify.py         failure summary
```

`core/run_log.py` wraps both entry points and copies every log line to MySQL.

Every way of running goes through `SocialMediaCrawler`, so saving, failure handling and reporting are written once. A platform module only says which actor to call and how to read its response.

## Modules

| Module | Responsibility |
|---|---|
| `core/crawler.py` | The full flow for one target, batches, and the final report |
| `core/base_collector.py` | `UserCollector`, `HashtagCollector` and `ExtraCollector`: call actors, parse, record partial failures, download media |
| `core/apify_runner.py` | `TokenPool` chooses tokens; `ApifyRunner` runs an actor and separates "no data" from "failed" |
| `core/factory.py` | `REGISTRY` of platforms |
| `core/options.py` | `CollectOptions`: limits and time range for one collection |
| `core/data_models.py` | `PlatformUser`, `SocialPost`, `HashtagPost`, `MediaItem` and the result classes |
| `core/parsing.py` | Date, hashtag and field helpers shared by the parsers |
| `core/database_manager.py` | Inserts and upserts |
| `core/run_log.py` | Records each run and its log lines in the `logs` database |
| `core/batch.py` | Execution strategies and `Outcome`, the per-target summary |
| `core/time_split.py` | Splits a date range into intervals |
| `core/errors.py` | Exception types |
| `config/platform_config.py` | Environment variables, platform settings, actor IDs, field transformers |
| `config/accounts_loader.py` | Reads `accounts.txt` |
| `lib/` | Logger, file lock, downloader and Discord; nothing platform-specific |

## Failure handling

The rule throughout is that a failure must never look like "there was nothing to collect".

1. `ApifyRunner.run()` raises `FetchError` when an actor cannot be called. Items that report an error, and runs that did not end as `SUCCEEDED`, become `ActorResult.error`. The actors' `no_items` and `status` messages are normal and mean there is no data.
2. `fetch_items()` raises if there is an error and no data. If some data arrived, it keeps the data and records the error. It also records an error when an actor returned items but none could be parsed, which is what a renamed field looks like.
3. `collect_all()` fails the target if the profile cannot be fetched. An error in a later step is recorded and the remaining steps still run. When the profile is skipped because of `profile_interval_days`, the target fails only if every step fails.
4. `SocialMediaCrawler` adds database and download errors to the same `errors` list, writes `collection_history`, and reports once at the end of the run.

A result is therefore successful, partial (`success` with a non-empty `errors`) or failed.

### Prefetching in a batch

Some actors charge for every start. A `UserCollector` can override `prefetch()` to fetch such content for all users in one run; `collect_batch()` calls it before the first user and passes each user's `ActorResult` along with the task, also to child processes. `run_actor()` then returns the prefetched result instead of calling the actor, so parsing and error handling stay the same. Instagram stories work this way. An error that names one account (`ActorResult.user_errors`) is recorded for that user only. If the run itself fails, the story step is recorded as failed for every user, whose result is then partial, and is not retried one by one, which would cost far more.

### Extras

An `ExtraCollector` fetches user content that is not needed every day, such as highlights. `collect_extras()` runs after the daily batch, so an exhausted quota cannot affect the stories and posts of the same run. It reads the last attempt from `collection_history` and skips a target that is not due. The IDs already stored are read before the actor is called: highlights use them to skip what is stored, and a missing table stops the target before anything is spent. Extras have their own tables because their raw data comes from other actors and would overwrite the format in `social_posts` and `social_stories`.

### Apify tokens

On first use, `TokenPool` asks Apify for the remaining quota of each token, drops the ones that are used up and sorts the rest from most to least remaining. If a call is refused because of quota, the token is removed and the same call is retried with the next one. `QuotaExhaustedError` is raised only when none are left. Threads share one pool; each process has its own.

## Run log

`track_run()` wraps everything after argument parsing, including the lock. It inserts a `mediacollect_runs` row, attaches `DatabaseLogHandler` to the `MediaCollect` logger, and updates the row at the end. Existing `logger` calls need no change.

- **Does not slow collection down**: `emit()` only adds to a queue. A background thread writes every 2 seconds and updates the heartbeat. If MySQL is down, one warning goes to the log file and up to 20,000 lines wait for it to return. Only the start and end of a run talk to MySQL directly, with timeouts, so an unreachable server delays a run but never fails it.
- **Target**: `log_target()` tags the lines of the current thread with platform and target.
- **Processes**: a child process does not inherit the handler. `join_run()` attaches it to the same run, and `flush()` runs after each task because children do not wait for the background thread.
- **No recursion**: messages from the run log itself carry `skip_db` when they come from the writer.
- **Own engine**: it does not use `DatabaseManager`, which logs its own writes.

## Storage

All platforms share the same tables, told apart by the `platform` column. Table and column definitions are in [init_unified_database.sql](init_unified_database.sql) and [init_instagram_extras.sql](init_instagram_extras.sql).

- **Upsert**: posts, stories, hashtag posts and extras use `INSERT ... ON DUPLICATE KEY UPDATE`. Each table is one transaction, so a failed write leaves the existing rows as they were.
- **Row by row**: rows are executed one at a time on purpose. `pymysql`'s `executemany` parses the statement with a regular expression that backtracks exponentially on an upsert with this many columns, and the program appears to hang.
- **`social_users`** has no unique key. Each collection adds a row, which keeps follower history.
- **Times**: parsers return naive UTC, so publish times are UTC. `create_time`, `updated_at`, `started_at` and `finished_at` are local.
- **`raw_data`** keeps the actor's full response, so a parser fix can be checked against old data.

The upsert uses the row alias syntax (`VALUES (...) AS new`), which needs MySQL 8.0.19 or later.

## Adding a platform

1. Add the platform to `PlatformType` in `core/data_models.py`.
2. Add its settings to `PLATFORM_SETTINGS` and its actor IDs to `APIFY_ACTORS` in `config/platform_config.py`. Setting names match the fields of `CollectOptions`.
3. Create `platforms/<name>_collector.py`:

```python
ACTORS = APIFY_ACTORS['tiktok']


class TikTokCollector(UserCollector):
    platform = PlatformType.TIKTOK

    def fetch_profile(self) -> Optional[PlatformUser]:
        return self.fetch_one(ACTORS['profile'], {'profiles': [self.username]}, parse_user)

    def steps(self, options: CollectOptions) -> List[CollectStep]:
        return [CollectStep('影片', lambda: self.fetch_videos(options.post_limit))]

    def fetch_videos(self, limit: int) -> List[SocialPost]:
        return self.fetch_items(
            ACTORS['post'], {'profiles': [self.username], 'resultsPerPage': limit}, parse_video)


def parse_user(raw: Dict[str, Any]) -> Optional[PlatformUser]:
    ...


def parse_video(raw: Dict[str, Any]) -> Optional[SocialPost]:
    ...
```

4. Register it in `core/factory.py`:

```python
PlatformType.TIKTOK: PlatformSpec('platforms.tiktok_collector', 'TikTokCollector'),
```

The command line, batches, storage, media download and reporting then work without further changes.

Guidelines for the module:

- A parser takes one raw item. Return `None` to skip it, for example when it has no ID. Do not catch exceptions; the framework records them.
- Use `parse_datetime()` for every time and `dump_raw()` for `raw_data`.
- Mark story steps with `CollectStep(..., is_story=True)`; they are saved to `social_stories`.
- For hashtags, subclass `HashtagCollector`, implement `fetch_hashtag_posts()` and give the class name as the third argument of `PlatformSpec`. Set `supports_time_range = True` only if the actor can search by date.
- For content that does not need a daily check, subclass `ExtraCollector`, add its class to `extras` in `PlatformSpec`, its interval to `extras` in `PLATFORM_SETTINGS`, and its table to `_EXTRA_TABLES` in `core/database_manager.py`.
- Set `supports_time_range = False` on a `UserCollector` whose actor cannot filter by date, so the user is told that the range is ignored.
- Add parser tests to `tests/test_platforms.py` with a shortened, anonymised actor response.

## Using it from Python

```python
from core.crawler import SocialMediaCrawler
from core.options import CollectOptions

if __name__ == '__main__':
    with SocialMediaCrawler() as crawler:
        result = crawler.collect_user(
            'instagram', 'nasa', CollectOptions.for_platform('instagram', post_limit=10))
        print(result.status_text, result.errors)
```

To fetch without saving, use `create_collector('instagram', 'nasa').collect_all()` from `core/factory.py`.

## Tests

`python -m pytest` runs without network, database or quota: Apify clients, the database engine and HTTP responses are replaced with fakes, and logs go to a temporary folder.
