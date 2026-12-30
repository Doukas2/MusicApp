package com.musicapp.app;

import android.app.NotificationManager;
import android.content.Context;
import android.content.Intent;
import android.media.MediaScannerConnection;
import java.util.concurrent.ConcurrentHashMap;

/** Lets the Python side ask for Android screens (the folder picker) without blocking Android. */
public class Bridge {
    private final MainActivity act;
    final ConcurrentHashMap<String, String> results = new ConcurrentHashMap<>();

    Bridge(MainActivity a) { act = a; }

    /** Python calls this; the answer is collected later with takeResult(). */
    public void pickFolder(final String id) {
        act.runOnUiThread(() -> act.launchFolderPicker(id));
    }

    /** Returns the picked folder address, "" if cancelled, or null if there is no answer yet. */
    public String takeResult(String id) {
        return results.remove(id);
    }

    /** Makes a newly saved public image visible to Gallery and other media apps. */
    public void scanMedia(final String path, final String mimeType) {
        if (path == null || path.isEmpty()) return;
        act.runOnUiThread(() -> {
            try {
                MediaScannerConnection.scanFile(
                    act,
                    new String[] { path },
                    new String[] { (mimeType == null || mimeType.isEmpty()) ? null : mimeType },
                    (scannedPath, uri) -> {
                        if (uri == null) LogFile.append(act, "Media scan returned no URI for: " + scannedPath);
                    }
                );
            } catch (Throwable t) {
                LogFile.append(act, "Media scan: " + LogFile.stack(t));
            }
        });
    }

    /** Python: a long job starts. Keeps the app running in the background (small notification). */
    public void jobStart(final String label) {
        act.runOnUiThread(() -> {
            try {
                act.askNotifyOnce();
                Intent i = new Intent(act, KeepAliveService.class).putExtra("label", label);
                if (android.os.Build.VERSION.SDK_INT >= 26) act.startForegroundService(i); else act.startService(i);
            } catch (Throwable t) { LogFile.append(act, "jobStart: " + LogFile.stack(t)); }
        });
    }

    /** Python: all jobs are done. Stops the background mode; tells you with a notification only if you are not in the app. */
    public void jobEnd(final String title, final String text) {
        act.runOnUiThread(() -> {
            try {
                act.stopService(new Intent(act, KeepAliveService.class));
                if (title != null && !title.isEmpty() && !MainActivity.visible) {
                    KeepAliveService.channels(act);
                    NotificationManager nm = (NotificationManager) act.getSystemService(Context.NOTIFICATION_SERVICE);
                    nm.notify(4712, KeepAliveService.builder(act, KeepAliveService.CH_DONE).setContentTitle(title).setContentText(text).setAutoCancel(true).build());
                }
            } catch (Throwable t) { LogFile.append(act, "jobEnd: " + LogFile.stack(t)); }
        });
    }
}
