# Local development boundaries

## Configure without inherited accounts

1. Create an isolated Python virtual environment. Review the dependency manifests before installing them; the legacy pins may require platform-specific changes. Install Java/Gradle and Node/npm separately for the web application.
2. Use `.env.example` for the shared configuration inventory and `.env.python.example` / `spring-rr/.env.example` for component details. Store completed values in ignored local files, then export only what the process needs through your own launcher; Python and Spring do not automatically load `.env`. Python `RRDB_HOST` / `RRDB_PORT` / `RRDB_NAME` and Spring `RRDB_JDBC_URL` must identify the same disposable database. Their templates now agree on `subredditsummarybot` and shared `EMAIL_DELIVERY_ZONE=UTC`. Spring SMTP (`SMTP_*`) is separate from Python Gmail (`EMAIL_*` / `GMAIL_*`). Browser values go in the client's `.env.local` and are public.
3. Use a fresh local PostgreSQL database and local OpenSearch indexes containing synthetic records. Create roles yourself, with only the permissions needed for the test. Do not copy a database dump or account row from an existing installation.
4. Inspect all scheduled jobs and outbound transports before starting an application context or bot command. Keep delivery disabled. Do not enable email/Reddit delivery merely to test rendering or persistence.
5. Run the selected checks in the root README. A compilation check does not prove HTTP startup, schema compatibility, provider authentication, delivery, or end-to-end behavior.

No deployment automation, production profile, or complete application database is included. A successful selected unit test does not imply that the full application starts.

## PostgreSQL excerpt

`sql/local-reddit-poll-checkpoint.sql` is a standalone, empty table definition based on the polling checkpoint contract. Its composite key is `(subreddit, entity_type)`; subreddit names must be nonempty, trimmed, lowercase, and the entity type must be `post` or `comment`.

Only apply it to a disposable database you created locally. Inspect the target connection before running SQL. The file is deliberately not idempotent: an existing table is an error, rather than proof that its columns match. It performs no account setup and is not a substitute for a complete schema migration system.

`sql/` also contains seven historical queue/coordination migrations. They assume an existing application schema and the generic example runtime role `summarybot_worker`, and are not a fresh-install sequence or upgrades for an existing installation. Provision your local role and membership explicitly, or adapt the grants to your least-privilege runtime role. The minimal checkpoint excerpt overlaps `2026-09-16-reddit-poll-checkpoints.sql`; do not apply both blindly. The rest of the schema must be reconstructed and validated separately. Hibernate auto-generation alone cannot establish Python-specific constraints, queues, enums, indexes, functions, or integration contracts. See the root README's fork account limitation before configuring durable PM senders; custom credential usernames cannot rename persisted identities.

## Synthetic premade configuration

`official_premade_configs/example.json` illustrates category matching, a weekly schedule, and post limits using a placeholder subreddit. The file is inert until loaded by application code. It has not been validated against a live subreddit and is not a delivery authorization. Replace placeholders only with resources and accounts you control. Loading a premade into a running application may create persistent configuration and lead to later scheduled delivery.

## Handling secrets and fixtures

- Keep account credentials, tokens, cookies, email addresses, message contents, and real recipient lists out of test fixtures and Git history.
- A frontend environment variable is not a secret store. Build-time browser values are observable by anyone who loads the bundle.
- `.gitignore` reduces accidental additions; it does not remove already tracked files or replace a secret scan.
- If a secret is accidentally published, rotate/revoke it. Deleting a line from the latest revision does not invalidate the credential.
- Before publishing an assembled snapshot, scan every included file, including configuration, JSON, images, source maps, archives, and any generated output. Keep scan reports outside the public tree if they contain source excerpts.

No private operational runbooks or personal/private-message fixtures are prerequisites for these local checks.
