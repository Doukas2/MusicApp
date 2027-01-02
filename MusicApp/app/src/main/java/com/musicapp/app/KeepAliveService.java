package com.musicapp.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

/** Keeps the app alive (with a small notification) while it is renaming or searching, even when you are in another app. */
public class KeepAliveService extends Service {
    static final String CH_WORK = "retag_work2", CH_DONE = "retag_done";
    private PowerManager.WakeLock wl;

    private static String job;
    private static boolean started;

    static void jobStart(Context c, String label) { job = label; if (!MainActivity.visible) show(c); }

    static void jobEnd(Context c) { job = null; hide(c); }

    /** Leaving the app: put up the progress notification if something is running. */
    static void show(Context c) {
        if (job == null) return;
        try {
            Intent i = new Intent(c, KeepAliveService.class).putExtra("label", job);
            if (started) { ((NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE)).notify(4711, progress(c, job)); return; }
            if (Build.VERSION.SDK_INT >= 26) c.startForegroundService(i); else c.startService(i);
            started = true;
        } catch (Throwable t) { LogFile.append(c, "keep-alive show: " + LogFile.stack(t)); }
    }

    /** Back in the app: every notification goes away. */
    static void hide(Context c) {
        try {
            if (started) { c.startService(new Intent(c, KeepAliveService.class).setAction("stop")); started = false; }
            NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
            nm.cancel(4712);
        } catch (Throwable t) { LogFile.append(c, "keep-alive hide: " + LogFile.stack(t)); }
    }

    static Notification progress(Context c, String label) {
        channels(c);
        Notification.Builder b = builder(c, CH_WORK).setContentTitle("Re-tag").setContentText(label).setOngoing(true).setOnlyAlertOnce(true)
                .setProgress(100, percent(label), percent(label) < 0);
        if (Build.VERSION.SDK_INT >= 31) b.setForegroundServiceBehavior(Notification.FOREGROUND_SERVICE_IMMEDIATE);
        return b.build();
    }

    static void channels(Context c) {
        if (Build.VERSION.SDK_INT < 26) return;
        NotificationManager nm = (NotificationManager) c.getSystemService(Context.NOTIFICATION_SERVICE);
        NotificationChannel w = new NotificationChannel(CH_WORK, "Working", NotificationManager.IMPORTANCE_DEFAULT);
        w.setSound(null, null); w.enableVibration(false);
        nm.deleteNotificationChannel("retag_work");
        w.setShowBadge(false);
        NotificationChannel d = new NotificationChannel(CH_DONE, "Finished", NotificationManager.IMPORTANCE_DEFAULT);
        nm.createNotificationChannel(w); nm.createNotificationChannel(d);
    }

    static int percent(String s) {
        java.util.regex.Matcher m = java.util.regex.Pattern.compile("(\\d+)%").matcher(s);
        return m.find() ? Integer.parseInt(m.group(1)) : -1;
    }

    static Notification.Builder builder(Context c, String ch) {
        Notification.Builder b = Build.VERSION.SDK_INT >= 26 ? new Notification.Builder(c, ch) : new Notification.Builder(c);
        b.setContentIntent(android.app.PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP), android.app.PendingIntent.FLAG_IMMUTABLE));
        PendingIntent pi = PendingIntent.getActivity(c, 0, new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return b.setSmallIcon(android.R.drawable.stat_notify_sync).setContentIntent(pi);
    }

    @Override public IBinder onBind(Intent i) { return null; }

    @Override public int onStartCommand(Intent i, int flags, int startId) {
        String label = i != null && i.getStringExtra("label") != null ? i.getStringExtra("label") : "Working";
        try {
            if (i != null && "stop".equals(i.getAction())) { stopForeground(true); stopSelf(); return START_NOT_STICKY; }
            Notification n = progress(this, label);
            if (Build.VERSION.SDK_INT >= 29) startForeground(4711, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
            else startForeground(4711, n);
            if (wl == null) {
                PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
                wl = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "retag:work");
                wl.acquire(60 * 60 * 1000L);
            }
        } catch (Throwable t) { LogFile.append(this, "keep-alive: " + LogFile.stack(t)); }
        return START_NOT_STICKY;
    }

    @Override public void onDestroy() {
        try { if (wl != null && wl.isHeld()) wl.release(); } catch (Throwable ignored) {}
        super.onDestroy();
    }
}
