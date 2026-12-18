package com.musicapp.app;

import android.app.PendingIntent;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;
import java.io.File;
import java.io.FileInputStream;
import java.io.InputStream;
import java.io.OutputStream;

/** Hands a downloaded update to Android's installer, and keeps the (optional) GitHub access token private. */
final class Updater {
    private Updater() { }

    private static final String PREFS = "retag_update";

    static String getToken(Context c) {
        return c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString("token", "");
    }

    static void setToken(Context c, String t) {
        c.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString("token", t == null ? "" : t.trim()).apply();
    }

    /** True when Android already lets this app install apps (always true before Android 8). */
    static boolean canInstall(Context c) {
        return Build.VERSION.SDK_INT < 26 || c.getPackageManager().canRequestPackageInstalls();
    }

    /** Opens Android's "install unknown apps" screen for this app (nothing happens if it is already allowed). */
    static void askInstallPermission(Context c) {
        try {
            if (canInstall(c)) return;
            Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + c.getPackageName()));
            s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            c.startActivity(s);
        } catch (Throwable ignore) { }
    }

    /**
     * Starts installing the APK the app downloaded into its own cache folder.
     * Returns "ok", "permission" (Android first has to be told that this app may install apps) or "error: ...".
     */
    static String install(Context c, String path) {
        try {
            File f = new File(path).getCanonicalFile();
            File dir = new File(c.getCacheDir(), "update").getCanonicalFile();
            if (!f.getPath().startsWith(dir.getPath() + File.separator) || !f.isFile()) {
                return "error: the update file is not where the app put it";
            }
            if (Build.VERSION.SDK_INT >= 26 && !c.getPackageManager().canRequestPackageInstalls()) {
                Intent s = new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + c.getPackageName()));
                s.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                c.startActivity(s);
                return "permission";
            }
            PackageInstaller installer = c.getPackageManager().getPackageInstaller();
            PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
            params.setSize(f.length());
            if (Build.VERSION.SDK_INT >= 31) {
                // On newer Android this lets an update install without a question when Android allows it; otherwise it asks as usual.
                params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
            }
            int id = installer.createSession(params);
            PackageInstaller.Session session = installer.openSession(id);
            try {
                try (InputStream in = new FileInputStream(f); OutputStream out = session.openWrite("retag", 0, f.length())) {
                    byte[] buf = new byte[65536];
                    int n;
                    while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
                    session.fsync(out);
                }
                Intent done = new Intent(c, InstallReceiver.class);
                int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
                PendingIntent pending = PendingIntent.getBroadcast(c, id, done, flags);
                session.commit(pending.getIntentSender());
            } catch (Exception e) {
                session.abandon();
                throw e;
            } finally {
                session.close();
            }
            return "ok";
        } catch (Throwable t) {
            return "error: " + t;
        }
    }
}
