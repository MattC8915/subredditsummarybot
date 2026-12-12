# Python component

This tree preserves the summary bot CLI, collection and score refresh, configuration and matching models, PostgreSQL/OpenSearch persistence, recurring roundups, Reddit PM queue/transport and Gmail helpers. `flask-api` remains an internal service for the web backend; it has no independent end-user authentication. Do not expose it directly to the Internet. Flask's development entrypoint binds loopback by default.

## Local setup

Use Python 3.9 or a newer compatible interpreter. Install `requirements.txt` in an isolated virtualenv. For Gunicorn, install `flask-api/requirements-local.txt`. The dependency versions preserve the private source's tested API contracts; this export is not a dependency security upgrade.

Set process environment variables using `.env.python.example` as the inventory. Python does not automatically load a dotenv file. No credentials, OAuth caches or captured customer PMs are included. Gmail files default to `~/.config/summarybot/`, outside the checkout. The OAuth pickle must be trusted local data, never a downloaded file.

A PostgreSQL schema and OpenSearch indices are required for live collection/delivery. Supporting queue/coordination migrations are included, but they are not a complete clean-install schema. A full bootstrap schema is not included in this snapshot; reconstruct and validate one against disposable services before running database commands. No migration was applied for this export. Python defaults `RRDB_NAME` to `subredditsummarybot`, matching the templates. SQL grants target the generic example role `summarybot_worker`, which must be provisioned explicitly. Custom-account durable PM delivery is **not supported** without a separately reviewed forward schema/data migration and registry change; credentials alone never rename persisted senders. Read the root README's precise fork account limitation.

Outbound site links use `SUMMARYBOT_BASE_URL`. `SUMMARYBOT_SUPPORT_SUBREDDIT` optionally adds a support invitation for a bare subreddit name; without a valid value no support destination is advertised. Exception traces highlight this checkout's `SUMMARYBOT_BASE_PATH` (default: repository root), not a private deployment path. Cleanup OpenSearch clients require an explicit `OS_USER` or the appropriate `SUMMARYBOT_CLEANUP_OS_READ_USER` / `SUMMARYBOT_CLEANUP_OS_DELETE_USER`; there is no deployment-account fallback.

`SUMMARYBOT_USERNAME` has no implicit original-account default. Recurring-post compose links encode the configured username and subjects, and are omitted when the username is unset or empty. `createMulti` requires the username before obtaining a client. This does not make custom-account durable PM delivery supported.

Special-roundup notifications use only `OPERATOR_REDDIT_USERNAME`; blank disables notification. The development chat-response gate uses the same configured operator, never a placeholder. Notification PMs still obey the development recipient allowlist.

`SUMMARYBOT_DUMP_SUBREDDIT` is an optional **bare** subreddit name (3–21 ASCII letters, digits, or underscores). Dump-post recovery does not create a post when this is unset, empty, invalid, or submission sending is denied by `allowSend(None)` (currently only `ENV=vps` permits it). No subreddit/client or dump-post database state is accessed for disabled creation. `REDDIT_TEST_RECIPIENTS` does not enable submissions. A valid destination still obeys the existing recovery age restriction; the original failed-reply exception is re-raised after skipped or successful recovery. `SUMMARYBOT_DUMP_POST_ID` is separate and points to an existing dump thread. Do not enable production sending just to exercise recovery; use network-free mocks.

From the repository root:

```sh
PYTHONPATH=include:. python freshBot.py getposts
PYTHONPATH=include:. python freshBot.py messages
PYTHONPATH=include:. python freshBot.py dailymail
PYTHONPATH=include:. python freshBot.py weeklymail
PYTHONPATH=include:. python freshBot.py reddit-pm-status
PYTHONPATH=include:. python freshBot.py reddit-pm-dispatch
PYTHONPATH=include:flask-api python flask-api/flask_app.py
```

These commands can read/write configured services; do not run them against an existing deployment merely to smoke-test a clone. Development sending requires explicit `REDDIT_TEST_RECIPIENTS`; `ENV=vps` bypasses that development recipient restriction.

## Offline verification

```sh
python tools/run_offline_tests.py
PYTHONPATH=include:flask-api python -m unittest discover -s flask-api/tests -p 'test_*.py'
```

The offline runner blocks both Python sockets and native psycopg2 connections. Opt-in PostgreSQL integration tests are skipped, even if the caller has a test DSN configured. Runtime tests use synthetic accounts and messages, not private provider observations. Two known baseline tests in `test_sender_lazy_reads` still fail; see the root README for their exact names. Verification reports are deliberately kept outside this source tree. No live Reddit, Gmail or database integration is claimed.

## Deliberate removals

No mirror bot, companion account clients/reader pools, mirror search/retrieval/rendering, ingestion/ML package, production wrappers, one-off account/data repair commands, captured private PM fixtures, OAuth secrets, caches, deployment docs, Git history or repository remotes are included. The optional summarybot chat handlers and their Selenium helpers remain, using only environment-backed summarybot credentials. Browser/chat operation was not exercised.

Three premade examples are included: a submission roundup for JavaScript, a comment roundup for Linux, and a synthetic placeholder configuration in `official_premade_configs/example.json`. These are examples, not a complete curated catalog. The `music_subs` metadata lookup remains only for summarybot config defaults; it cannot generate or retrieve mirror links.

`.export-audit/`, generated logs and bytecode are local build/verification artifacts, not publication content.
