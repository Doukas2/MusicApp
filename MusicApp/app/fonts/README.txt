FONTS  (MusicApp/app/fonts/)
============================
Every folder here is one place where the app uses a font. Put ONE font file in it
(.ttf, .otf, .woff2 or .woff - any file name) and rebuild. That's all.

  header-font/          Header Font          tab names and page titles
  accent-font/          Accent Font          everything else: search, "Date added", song counts, buttons, small details
  album-font/           Album Font           album names (Albums tab, album pages) and playlist names
  song-title-font/      Song Title Font      the titles of the songs
  artist-font/          Artist Font          artist names (Artists tab, and under every song title)
  settings-font/        Settings Font        the Settings tab, the folder screen and the pop-ups opened from Settings
  quick-options-font/   Quick Options Font   everything behind the + button (Quick rename, Update albums ...)

EMPTY FOLDER = no font of its own: it uses the Accent Font, and if that folder is empty too, the phone's normal font.
(Git / GitHub do not keep empty folders, so to "empty" one, delete the font file but keep a text file in it.)

Variable fonts (one file with many weights) work best: the app asks for Medium (500) in titles.
A font with only one weight also works, it just will not get bolder.

In the app: Settings > Advanced settings > Fonts shows which file each place uses, and lets you switch a custom font
off again (to compare it with the fallback) without rebuilding.

The fonts that are in the folders now (all free, SIL Open Font License 1.1, see FONT-LICENSES.txt):
  Comfortaa (header, album)   rounded and geometric, has Greek letters
  Nunito (accent, settings)   soft rounded terminals, very readable
  M PLUS Rounded 1c (song title, artist)   rounded, has Greek letters (cut down to Latin, Greek, Cyrillic)
  Quicksand (quick options)   light, modern, rounded
