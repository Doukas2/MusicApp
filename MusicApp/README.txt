Re-tag (Android) - build project
==============================
Upload everything in this folder to your GitHub repository (MusicApp).
GitHub then builds MusicApp.apk by itself: Actions tab > latest run > Artifacts > MusicApp-APK.

app/src/main/python/musicapp_main.py   the music engine (your Termux app, adapted)
app/src/main/java/...                  the Android shell (screen, permissions, crash screen)
app/src/main/assets/welcome.html       the first-open screen
app/src/main/assets/theme/             colors (theme.css, presets.js), pop-ups (popups.css), animations (animations.css, animations.js)
app/icons/                             the icon files (SVG or PNG with a transparent background) - see below
app/musicapp.keystore                  fixed signing key, so new builds install over old ones
Log file on the phone: Music/music app/music_app_log.txt

Icons (MusicApp/app/icons/)
---------------------------
Every icon in the app is one file in this folder (nothing is drawn inside the code any more).
Use these exact names, as .svg OR .png (if both exist, the .svg is used):
  x  check  cloud  folder  minus  music  plus  search  sort  undo
  add-artist  add-playlist  download  go-back  rename  update-albums  view-list-as-albums
  refresh      the arrow you see when you pull the list down
  fab-add      the + inside the round button
  fab-edit     the pen inside the round button (album / playlist pages)
  music-note   the single note on the covers of missing songs
PNG icons need a TRANSPARENT background (the app only uses the shape and paints it in the theme color).
Use at least 256x256 pixels (512x512 for a very crisp result); they are shown small, so they stay sharp.
(The icon of the app itself, on your home screen, is different: it lives in app/src/main/res/ because Android needs it there.)

Fonts (MusicApp/app/fonts/)
---------------------------
One folder per place that has its own font: header-font, accent-font, album-font, song-title-font,
artist-font, settings-font, quick-options-font. Put ONE font file (.ttf .otf .woff2 .woff, any name) in a folder.
Empty folder = it uses the Accent Font, and if that is empty too, the phone's normal font.
Details: app/fonts/README.txt. In the app: Settings > Advanced settings > Fonts.

Small things you may want to change (all in app/src/main/assets/theme/)
-----------------------------------------------------------------------
  theme.css, presets.js   colors (made by theme-preview.html)
  popups.css              how every pop-up, menu and message looks
  animations.css / .js    the animations and the swiping numbers
  fonts.css / fonts.js    which font is used where
  layout.css              back button height, round + button

Updates (the app updates itself from your GitHub repository)
------------------------------------------------------------
Every push to GitHub builds the app. The workflow gives each build a higher version number and publishes it as the
release "latest" (the version number is written in the release notes). When Re-tag opens it looks at that release;
if it is newer than the installed app it offers "Update now": it downloads the APK, checks it, and hands it to Android,
which asks for one confirmation. No uninstalling: the new build installs over the old one.
- First time only: install this version by hand once (it can go over the old one), and when Re-tag asks, allow it to
  "install unknown apps". After that updates come by themselves.
- The workflow also writes the repository name into the app (update-repo.txt), so nobody has to type it.
- Settings > Advanced settings > Updates: installed version, "Check for updates now", switch for checking at start-up,
  the repository (owner/name, filled in by itself) and, only for a PRIVATE repository, a read-only GitHub access token (kept inside the app).
- The numbers come from .github/workflows/main.yml (APP_VERSION_CODE / APP_VERSION_NAME) and app/build.gradle.
