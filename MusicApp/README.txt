Music App (Android) - build project
===================================
Upload everything in this folder to your GitHub repository (MusicApp).
GitHub then builds MusicApp.apk by itself: Actions tab > latest run > Artifacts > MusicApp-APK.

app/src/main/python/musicapp_main.py   the music engine (your Termux app, adapted)
app/src/main/java/...                  the Android shell (screen, permissions, crash screen)
app/src/main/assets/welcome.html       the first-open screen
app/musicapp.keystore                  fixed signing key, so new builds install over old ones
Log file on the phone: Music/music app/music_app_log.txt
