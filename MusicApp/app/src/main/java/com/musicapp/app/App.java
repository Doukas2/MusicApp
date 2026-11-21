package com.musicapp.app;

import android.app.Application;

public class App extends Application {
    @Override public void onCreate() {
        super.onCreate();
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> {
            try { CrashActivity.launch(getApplicationContext(), "Music App crashed", LogFile.stack(e)); } catch (Throwable ignore) { }
            try { Thread.sleep(400); } catch (Throwable ignore) { }
            android.os.Process.killProcess(android.os.Process.myPid());
            System.exit(10);
        });
    }
}
