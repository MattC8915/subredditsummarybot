# Subreddit Summary Bot web application

Spring Boot 2.7 / Java 21 API and React 18 client. This export contains source
and tests only, with no deployment profiles, production data, or credentials.
The Python Flask service and collectors in the repository provide configuration
management and roundup generation; Spring provides sessions, authentication,
account management, email delivery, roundup viewing, and the React application.

## Prerequisites

- Java 21, Node 22, npm, and network access for dependency downloads.
- A separate development PostgreSQL database with the project's schema and
  Spring Session JDBC tables; the application validates rather than creates it.
- A local Flask service (default `http://localhost:5001`). Never expose Flask
  directly to the internet: Spring is the authenticated boundary.
- OpenSearch containing the `posts2` and `comments2` indices for viewing posts.
  TLS certificate verification is enabled. Configure your trusted CA normally.
- Your own Reddit OAuth application, reCAPTCHA keys, and SMTP service for the
  account features that require them. Spotify playback is optional and requires
  your own Spotify application and eligible user account.

## Configuration

Copy `.env.example` to an ignored local file, fill it with development values,
and **export** those variables into the Spring process. Spring does not load
`.env` automatically. Copy `src/main/client/.env.example` to
`src/main/client/.env.local` for browser configuration. Browser variables are
public identifiers, never server secrets. The two client IDs and callback base
URL must match the server's OAuth configuration. Register `/redditCallback`
and `/spotifySuccess` on the corresponding provider applications.

Email/password login needs no Google client. To enable Google login, set
`SPRING_PROFILES_ACTIVE=oauth`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, and
`REACT_APP_GOOGLE_LOGIN_ENABLED=true`. Register `/login/oauth2/code/google`.
No unrelated API provider configuration is included.

The delivery scheduler is **off** by default. Scheduled delivery requires
`EMAIL_SCHEDULER_ENABLED=true`, `EMAIL_LEDGER_ENABLED=true`, and `APP_ENV=vps`.
`APP_ENV=local` keeps polling inert even when the scheduler bean is enabled.
Only opt into these settings against explicitly provisioned isolated services;
Spring's `APP_ENV` is separate from Python's `ENV` recipient gate.
SMTP defaults to localhost:1025 without authentication; use a
local capture server for development. Use HTTPS, `SESSION_COOKIE_SECURE=true`,
and operator-authored legal notices before accepting public users.

## Test and build

```sh
./gradlew test
cd src/main/client
npm ci --legacy-peer-deps --ignore-scripts
CI=true npm test -- --watchAll=false --runInBand
CI=false npm run build
cd ../../..
./gradlew bootJar
```

The local build keeps existing ESLint warnings. A strict `CI=true npm run build`
currently fails because Create React App promotes those warnings to errors; this
is not a clean-lint claim. The Gradle resource task embeds `src/main/client/build` into the application.
Build the frontend first for a complete runnable jar. For local development,
`npm start` proxies requests to localhost:8080; run `./gradlew bootRun` separately
only after configuring your isolated development services. No startup command
is required to run the unit tests. Do not reuse a production environment file.

## Scope

Roundup and account UI, filtering, and direct-link media playback are retained.
Third-party link discovery and its storage/API/UI have been removed. Analytics,
ads, production legal text, and personal contact assets are not included.
This is legacy application code, not a claim of a completed security audit or
current dependency support. Review dependencies and access controls before any
public deployment.
