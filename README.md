# subredditsummarybot

Source for the subreddit roundup product: Python collects and selects Reddit content; a Spring Boot API and React interface manage subscriptions, accounts, roundup views, and media playback. The mirrorbot crawler, its third-party discovery features, and its private cache are excluded.

**This is not a turnkey deployment.** Use your own provider registrations and disposable development services. Database bootstrap, search mappings, public deployment hardening, and end-to-end integration still need work. Review the legacy dependency stack before exposing any service to a network. A build is not a security audit.

## Components

- `freshBot.py`, `include/`: polling, filters/matching, score refresh, recurring posts, rendering, Gmail helpers, and Reddit PM queue/transport. Collection, delivery, and cleanup commands can have external side effects.
- `flask-api/`: internal Python HTTP bridge used by Spring. It has no independent end-user authentication; keep it on loopback or a trusted backend network, never publicly exposed.
- `spring-rr/`: Spring Boot 2.7 API, authentication/sessions, account management, email delivery, and web application packaging.
- `spring-rr/src/main/client/`: React 18 client for configuration, roundups, and direct-link media playback.
- `official_premade_configs/`: JavaScript submission example and a synthetic placeholder `example.json`. `unofficial_premade_config/linux.json` is a comment-roundup example. These are examples, not a complete premade catalog or authorization to send anything.
- `sql/`: seven historical coordination/delivery migrations plus one minimal polling-checkpoint excerpt. **Not a complete schema or an ordered bootstrap procedure.**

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

## Development prerequisites

- Python 3.9 or a compatible newer interpreter and an isolated virtualenv. Review `requirements.txt` and `flask-api/requirements-local.txt`; the pins are intentionally legacy.
- JDK 21 and the included Gradle 8.14.4 wrapper. Java source compatibility in `build.gradle` remains 14; that is not the recommended build JDK.
- Node 22 and npm for the legacy Create React App toolchain. Peer dependency installation requires `--legacy-peer-deps`.
- Only for integration work: newly provisioned, disposable PostgreSQL and HTTPS OpenSearch services with synthetic data. No running database is needed for the offline unit checks below.

## Configuration

Neither Python nor Spring automatically loads a root `.env`. `.env.example` lists shared local settings and the main application-specific names; export reviewed values into the process you intend to run. See `.env.python.example`, `spring-rr/.env.example`, and the component READMEs for optional settings. Never source a production environment to run tests.

- Python reads `SUMMARYBOT_USERNAME` / `SUMMARYBOT_PASSWORD`, not the similarly named Python constants `SUMMARY_BOT_USERNAME` / `SUMMARY_BOT_PASSWORD` as environment keys. App-only reading requires the separate `READER_REDDIT_*` settings. Spring's Reddit OAuth uses `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET`.
- `SUMMARYBOT_USERNAME` has no implicit account fallback. Recurring-post PM compose links URL-encode that configured username and the subjects; if unset or empty, the subscription invitation is omitted. Multireddit creation requires this setting before opening a Reddit client. This does not remove the durable PM account limitation below.
- Set `OPERATOR_REDDIT_USERNAME` explicitly for special-roundup notifications and development chat responses. Blank disables these operator-specific paths; no placeholder account is used. Normal PM recipient restrictions still apply to notifications.
- Dump-thread recovery creates a new post only when `SUMMARYBOT_DUMP_SUBREDDIT` is explicitly set to a bare subreddit name (3–21 ASCII letters, digits, or underscores) **and** submission sending is permitted (`allowSend(None)`, currently requiring `ENV=vps`). Unset, empty, or invalid values disable creation without resolving a subreddit/client or reading/updating dump-post state. A development recipient allowlist alone never enables dump submissions. No original subreddit is a fallback. `SUMMARYBOT_DUMP_POST_ID` separately identifies an existing dump thread. The triggering reply exception is still raised after skipped or successful recovery, and the existing recovery age restriction remains.
- Python uses `RRDB_HOST`, `RRDB_PORT`, `RRDB_NAME`; Spring uses `RRDB_JDBC_URL`. Both share `RRDB_USER` / `RRDB_PASSWORD`. The supplied templates target the same **example** database, `subredditsummarybot`; they do not create it. If you change it, change both forms.
- Set both `SUMMARYBOT_BASE_URL` (Python) and `BASE_URL` (Spring) consistently. Python roundup links, verification emails, command replies, and Flask account-connection messages use that configured site. Optionally set `SUMMARYBOT_SUPPORT_SUBREDDIT` to a bare subreddit name (3–21 ASCII letters, digits, or underscores); unset, empty, or invalid values omit the support invitation. No original support destination is used as a fallback. `FLASK_PORT` and the port in `FLASK_BASE_URL` must also agree.
- Both components share `OS_HOST`, `OS_PORT`, `OS_USER`, `OS_PASSWORD`. Python currently requires HTTPS with certificate verification; Spring's `OS_SCHEME` should remain `https`. Provision a trusted local CA rather than disabling validation. Both expect `posts2` / `comments2` indices.
- Spring mail uses `SMTP_*` and `MAIL_FROM`; Python's optional Gmail transport uses `EMAIL_*` / `GMAIL_*`. Those are distinct transports, not interchangeable environment names. Templates explicitly set shared `EMAIL_DELIVERY_ZONE=UTC` because the components otherwise have different fallback zones.
- `EMAIL_SCHEDULER_ENABLED=false` is the Spring default. Scheduled email polling requires all three settings: `EMAIL_SCHEDULER_ENABLED=true`, `EMAIL_LEDGER_ENABLED=true`, and **`APP_ENV=vps`**. With `APP_ENV=local` the job may be registered but delivery polling returns without sending. This Spring gate is separate from Python's `ENV=vps`. Python work is explicitly invoked, not scheduled by this export. Leave `ENV` unset: `ENV=vps` bypasses the development PM recipient restriction. An explicit `REDDIT_TEST_RECIPIENTS` allowlist is required for development PM sending, but is not a general no-side-effects switch.
- Browser settings go in ignored `spring-rr/src/main/client/.env.local`, using that directory's `.env.example`. All `REACT_APP_*` values are visible in the browser bundle. Never put server secrets there. Optional Google login needs matching server profile and frontend opt-in; see `spring-rr/README.md`.

Keep real values in ignored local files or external credential stores. `.gitignore` is only an accidental-addition guard, not proof of safe publication.

## Offline tests and builds

From the repository root, in a clean development environment:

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

Run independent web checks even if the Python runner exits nonzero. The offline Python runner blocks socket connections and native `psycopg2.connect`, and removes inherited integration-test DSNs. Use it rather than unrestricted discovery of `include/tests`. Its suite retains two known baseline failures:

- `tests.test_sender_lazy_reads.SenderLazyReadsTest.testFreshSubmitFlairReplyAndPersistenceNeverReadWithWriter`
- `tests.test_sender_lazy_reads.SenderLazyReadsTest.testRecurringCommentPersistsReaderMetadataButOriginalSubmissionId`

Opt-in PostgreSQL integration tests and the missing full-schema assertion are skipped. A failing suite must not be reported as green. The Flask startup test imports the real app and checks route registration; it is not a full-stack test. `flask-api/verify_local.py` is a separate database-connected check and is **not** part of this offline workflow.

The frontend must be built before `bootJar` so Gradle can embed it. The explicit local `CI=false` build retains legacy ESLint warnings; `CI=true npm run build` treats them as errors and currently fails. This is not a clean-lint claim. These checks download dependencies and generate ignored local output; no bot, Spring server, provider session, scheduler, or deployment needs to be started.

## Runtime and database limitations

Read [local development boundaries](docs/LOCAL_DEVELOPMENT.md), [Python component notes](PYTHON_EXPORT.md), and [web component notes](spring-rr/README.md) before any runtime command. Python CLI examples there perform real work. `npm start` and `./gradlew bootRun` are development commands only after you have intentionally provisioned isolated services; successful unit tests do not establish that startup works.

There is no complete clean-install PostgreSQL schema here. The historical migrations assume existing tables. Their runtime grants use the generic example role `summarybot_worker`; provision that role yourself and grant membership to the configured `RRDB_USER`, or adapt only the grants to a local least-privilege role before use. These sanitized excerpts are not upgrades for an existing deployment. `sql/local-reddit-poll-checkpoint.sql` defines only a minimal checkpoint table, overlapping the historical checkpoint migration; it is not an additional migration to blindly apply alongside it. Neither it nor Hibernate auto-generation establishes all Python constraints, queues, enums, indexes, and application contracts. Reconstruct and validate the complete schema and OpenSearch mappings separately, using synthetic data and local-only roles. Python's default `RRDB_NAME` and both connection templates use `subredditsummarybot`.

### Fork account limitation: durable Reddit PM delivery

**Arbitrary fork usernames are not supported by the included durable PM schema.** `REDDIT_PM_SENDERS` is fixed to the same `subredditsummarybot` and `summarybot-delivery` identities constrained by SQL. `SUMMARYBOT_USERNAME` and `SUMMARYBOT_DELIVERY_USERNAME` provide credentials; they do not rename durable keys. `REDDIT_PM_ENABLED_SENDERS` accepts only registered keys, and credential usernames must exactly match their sender key. A different account fails closed rather than impersonating the historical sender. This snapshot transfers no existing account or right to use it; the example identities do not make this a runnable fork.

A fork needs a separately reviewed forward schema/data migration plus the matching registry change before durable PM delivery can work: account for `reddit_pm_delivery.sender_key` (including its historical default), `reddit_pm_recipient.sender_key`, and ordered `rejected_senders` arrays; replace the sender membership and rejection-set constraints together. Preserve `sender_locked`, `fallback_safe`, whitelist capability checks, ownership/lease fences, and the transport's exact authenticated-username check. Never relabel historical accepted, pinned, or uncertain deliveries as another Reddit account or automatically replay them. Stop workers and reconcile such rows under their original identity first. Do not edit old sender migrations or simply relax checks to arbitrary text. No such migration or PostgreSQL integration proof is supplied here.

No live Reddit/Gmail/SMTP/database integration, full application startup, or deployment is claimed. Public operators must review access controls, dependency security, legal notices, and the trusted Flask boundary before accepting users. Production settings, private operational evidence, source history, account data, tokens, and captured private-message fixtures do not belong in this repository.
