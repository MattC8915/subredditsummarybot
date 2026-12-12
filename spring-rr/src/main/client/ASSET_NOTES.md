# Frontend asset export notes

The public export removes **51 bundled image assets** whose third-party branding
or provenance is unnecessary for this source release:

- All 46 files under `src/components/media_queue/images/`, including 11 legacy
  skin images. No files from that directory are required by the fallback UI.
- Four Reddit, Google sign-in, and Facebook sign-in images under `src/resources/`.
- The unused React starter logo, `src/logo.svg`.

Site badges now use visible initials (or `?` for unknown sites) and an accessible
`<site> icon` label. The official-website badge uses the existing generic home
icon from `react-icons`. Reddit connection/post links and Google/Spotify sign-in
controls use plain text; their existing targets and handlers are unchanged.
There are no new image hotlinks or copied replacement brand marks.

Retained app artwork: `src/resources/rr-logo.png` is the app's own text wordmark;
`public/logo192.png` and `public/favicon.ico` contain app initials, not the Reddit
mascot or another provider's logo. These were visually inspected. The manifest's
pre-existing reference to the absent `logo512.png` was removed.

This is not a legal clearance of the app or its dependencies. Package-provided
icons/fonts/CSS remain subject to their licenses. In particular, the existing
Semantic UI CSS still emits its package-provided brand-icon font files at build
time; these are not copied standalone source artwork. Existing remote user content,
album artwork, embedded players, and third-party SDK behavior are unchanged;
this removal concerns bundled source assets, not runtime provider integrations.

## Verification

- `CI=true npm test -- --watchAll=false --runInBand`: 9 suites, 94 tests passed.
- `CI=false npm run build`: production build succeeded with existing unrelated
  unused-variable, hook-dependency, and embedded-anchor accessibility warnings.
- All removed paths are absent; source imports no longer reference these assets.
- All remaining public manifest icon targets exist.

## Removed files

- `src/components/media_queue/images/MusicBrainz_logo.png`
- `src/components/media_queue/images/MusicBrainz_logo_icon.png`
- `src/components/media_queue/images/Reddit_Mark_OnWhite.png`
- `src/components/media_queue/images/TwitchGlitchPurple.svg`
- `src/components/media_queue/images/am-icon.png`
- `src/components/media_queue/images/amazon-music-icon.png`
- `src/components/media_queue/images/apple-music-official.jpeg`
- `src/components/media_queue/images/apple-touch-icon-retina.png`
- `src/components/media_queue/images/apple-touch-icon.png`
- `src/components/media_queue/images/bandcamp-icon.png`
- `src/components/media_queue/images/complex_logo.png`
- `src/components/media_queue/images/deezer-logo.png`
- `src/components/media_queue/images/discogs logo.png`
- `src/components/media_queue/images/espn.svg`
- `src/components/media_queue/images/facebook_icon.png`
- `src/components/media_queue/images/genius-icon.png`
- `src/components/media_queue/images/google_icon.png`
- `src/components/media_queue/images/grails-cupsonly-logo-white.svg`
- `src/components/media_queue/images/iheart-radio-icon.png`
- `src/components/media_queue/images/instagram_icon.png`
- `src/components/media_queue/images/lastfm-icon.png`
- `src/components/media_queue/images/nbc-sports.svg`
- `src/components/media_queue/images/pandora_icon.png`
- `src/components/media_queue/images/pandora_small.png`
- `src/components/media_queue/images/sc-icon.png`
- `src/components/media_queue/images/skin/database_add.png`
- `src/components/media_queue/images/skin/database_delete.png`
- `src/components/media_queue/images/skin/database_edit.png`
- `src/components/media_queue/images/skin/database_save.png`
- `src/components/media_queue/images/skin/database_table.png`
- `src/components/media_queue/images/skin/exclamation.png`
- `src/components/media_queue/images/skin/house.png`
- `src/components/media_queue/images/skin/information.png`
- `src/components/media_queue/images/skin/shadow.jpg`
- `src/components/media_queue/images/skin/sorted_asc.gif`
- `src/components/media_queue/images/skin/sorted_desc.gif`
- `src/components/media_queue/images/spinner.gif`
- `src/components/media_queue/images/spotify_icon_black.png`
- `src/components/media_queue/images/spotify_icon_green.png`
- `src/components/media_queue/images/spotify_icon_white.png`
- `src/components/media_queue/images/streamable_icon.png`
- `src/components/media_queue/images/tidal-icon.png`
- `src/components/media_queue/images/tunein.png`
- `src/components/media_queue/images/twitter_icon.png`
- `src/components/media_queue/images/youtube-music.png`
- `src/components/media_queue/images/youtube_icon.png`
- `src/logo.svg`
- `src/resources/Reddit_Mark_OnWhite-big.png`
- `src/resources/Reddit_Mark_OnWhite.png`
- `src/resources/btn_google_signin_dark_normal_web@2x.png`
- `src/resources/facebook_login_button.png`
