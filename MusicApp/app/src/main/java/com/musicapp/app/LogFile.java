package com.musicapp.app;

import android.content.Context;
import android.os.Environment;
import java.io.*;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** Writes the log: inside the app, and a copy in Music/music app when that folder exists. */
final class LogFile {
    static final String NAME = "music_app_log.txt";

    static synchronized void append(Context c, String msg) {
        String line = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss", Locale.US).format(new Date()) + "  " + msg + "\n";
        write(new File(c.getFilesDir(), NAME), line);
        try {
            File ext = new File(Environment.getExternalStorageDirectory(), "Music/music app");
            if (ext.isDirectory()) write(new File(ext, NAME), line);
        } catch (Throwable ignore) { }
    }

    private static void write(File f, String line) {
        try {
            if (f.exists() && f.length() > 400000) {
                byte[] all = readBytes(f);
                int from = Math.max(0, all.length - 200000);
                try (FileOutputStream o = new FileOutputStream(f, false)) { o.write(all, from, all.length - from); }
            }
            try (FileOutputStream o = new FileOutputStream(f, true)) { o.write(line.getBytes("UTF-8")); }
        } catch (Throwable ignore) { }
    }

    static byte[] readBytes(File f) throws IOException {
        try (FileInputStream in = new FileInputStream(f); ByteArrayOutputStream out = new ByteArrayOutputStream()) {
            byte[] buf = new byte[8192]; int n;
            while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
            return out.toByteArray();
        }
    }

    static String tail(Context c, int maxChars) {
        try {
            String s = new String(readBytes(new File(c.getFilesDir(), NAME)), "UTF-8");
            return s.length() > maxChars ? s.substring(s.length() - maxChars) : s;
        } catch (Throwable t) { return "(no log yet)"; }
    }

    static String stack(Throwable t) {
        StringWriter sw = new StringWriter();
        t.printStackTrace(new PrintWriter(sw));
        return sw.toString();
    }
}
