# Subreddit Summary Bot

Subreddit Summary Bot collects posts and comments from selected subreddits and builds daily or weekly roundups using keywords and filters. Subscribers manage their settings in a web app and receive roundups by Reddit message or email.

## Project layout

- `freshBot.py`, `include/`: Reddit collection, matching, roundup generation, and delivery.
- `flask-api/`: internal API for configuration and account operations.
- `spring-rr/`: Spring Boot API for accounts, subscriptions, and roundup views.
- `spring-rr/src/main/client/`: React web app.
- `official_premade_configs/`, `unofficial_premade_config/`: sample subreddit configurations.
- `sql/`: supporting migrations and a polling-checkpoint table example.

```text
React -> Spring Boot -> PostgreSQL / OpenSearch
                 |
                 v
             Flask bridge -> Python configuration helpers

Python polling -> selection/rendering -> PostgreSQL delivery queue
                                                |
                                                v
                                  configured delivery workers
```

## Requirements

- Python 3.9 or newer and the dependencies in `requirements.txt`.
- JDK 21 and the included Gradle wrapper for the Spring Boot application.
- Node 22 and npm for the React app. Install its dependencies with `--legacy-peer-deps`.
- PostgreSQL and HTTPS OpenSearch for application development; neither is needed for the offline tests below.

The repository includes supporting SQL migrations, but not a complete database bootstrap schema. A new installation needs that schema before the full application can start.

## Configuration

Use `.env.example`, `.env.python.example`, and `spring-rr/.env.example` as guides for your own local configuration. The applications do not automatically load a root `.env` file; supply the values through your launcher or process environment.

- Python's bot account uses `SUMMARYBOT_*`; its separate reader uses `READER_REDDIT_*`. Spring's Reddit OAuth uses `REDDIT_CLIENT_ID` and `REDDIT_CLIENT_SECRET`.
- Python uses `RRDB_HOST`, `RRDB_PORT`, and `RRDB_NAME`; Spring uses `RRDB_JDBC_URL`. Both use `RRDB_USER` and `RRDB_PASSWORD`.
- Configure `SUMMARYBOT_BASE_URL` for Python and `BASE_URL` for Spring to point to the same web app. Set `FLASK_PORT` and `FLASK_BASE_URL` consistently.
- Both components use `OS_HOST`, `OS_PORT`, `OS_USER`, and `OS_PASSWORD` for OpenSearch. Python requires HTTPS with a trusted certificate.
- Spring uses `SMTP_*` and `MAIL_FROM`; Python's optional Gmail transport uses `EMAIL_*` and `GMAIL_*`.
- Browser settings belong in `spring-rr/src/main/client/.env.local`. Values prefixed `REACT_APP_*` are visible to browser users.

Outbound jobs are off by default. See [local development notes](docs/LOCAL_DEVELOPMENT.md) for the settings that enable delivery, operator notifications, and recurring posts. Keep the internal Flask API on loopback or a trusted backend network.

## Tests and builds

From the repository root:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python -m compileall -q include flask-api tools freshBot.py
python tools/run_offline_tests.py
PYTHONPATH=include:flask-api python -m unittest discover -s flask-api/tests -p 'test_*.py'

(cd spring-rr && ./gradlew --no-daemon --console=plain test)
(cd spring-rr/src/main/client && npm ci --legacy-peer-deps --ignore-scripts)
(cd spring-rr/src/main/client && CI=true npm test -- --watchAll=false --runInBand)
(cd spring-rr/src/main/client && CI=false npm run build)
(cd spring-rr && ./gradlew --no-daemon --console=plain bootJar)
```

The Python offline runner currently has two failing tests:

- `tests.test_sender_lazy_reads.SenderLazyReadsTest.testFreshSubmitFlairReplyAndPersistenceNeverReadWithWriter`
- `tests.test_sender_lazy_reads.SenderLazyReadsTest.testRecurringCommentPersistsReaderMetadataButOriginalSubmissionId`

The database integration tests are skipped by default. The React production build succeeds with `CI=false` but still reports ESLint warnings. Build the frontend before `bootJar` so it is included in the Java artifact.

## Database setup

The SQL files are supporting migrations, not a complete installation sequence. They assume existing tables and a `summarybot_worker` role. The `local-reddit-poll-checkpoint.sql` example overlaps the historical checkpoint migration; do not apply both. See [Python notes](PYTHON_EXPORT.md) and [Spring notes](spring-rr/README.md) for component details.

The durable Reddit PM sender registry and SQL constraints name the `subredditsummarybot` and `summarybot-delivery` accounts. Using other account names requires a coordinated schema and registry change before PM delivery will work.
