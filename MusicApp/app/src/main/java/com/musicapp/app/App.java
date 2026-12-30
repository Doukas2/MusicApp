package com.musicapp.app;

import android.app.Application;

public class App extends Application {
    @Override public void onCreate() {
        super.onCreate();
        registerActivityLifecycleCallbacks(new ActivityLifecycleCallbacks() {
            @Override public void onActivityPaused(android.app.Activity a) { if (a instanceof MainActivity) KeepAliveService.show(a); }
            @Override public void onActivityResumed(android.app.Activity a) { if (a instanceof MainActivity) KeepAliveService.hide(a); }
            @Override public void onActivityCreated(android.app.Activity a, android.os.Bundle b) {}
            @Override public void onActivityStarted(android.app.Activity a) {}
            @Override public void onActivityStopped(android.app.Activity a) {}
            @Override public void onActivitySaveInstanceState(android.app.Activity a, android.os.Bundle b) {}
            @Override public void onActivityDestroyed(android.app.Activity a) {}
        });
        Thread.setDefaultUncaughtExceptionHandler((t, e) -> {
            try { CrashActivity.launch(getApplicationContext(), "Re-tag crashed", LogFile.stack(e)); } catch (Throwable ignore) { }
            try { Thread.sleep(400); } catch (Throwable ignore) { }
            android.os.Process.killProcess(android.os.Process.myPid());
            System.exit(10);
        });
    }
}
