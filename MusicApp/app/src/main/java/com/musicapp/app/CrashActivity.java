package com.musicapp.app;

import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.graphics.Typeface;
import android.os.Bundle;
import android.view.Gravity;
import android.view.View;
import android.widget.*;
import java.io.File;
import java.io.FileOutputStream;

/** Shows a crash on screen with Copy / Share buttons. Runs in its own process so it survives a crash. */
public class CrashActivity extends Activity {
    static final String PENDING = "pending_crash.txt";

    static void launch(Context c, String title, String text) {
        try {
            String body = (title == null ? "" : title) + "\n\n" + (text == null ? "" : text);
            LogFile.append(c, "CRASH: " + body);
            try (FileOutputStream o = new FileOutputStream(new File(c.getFilesDir(), PENDING))) { o.write(body.getBytes("UTF-8")); }
            Intent i = new Intent(c, CrashActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            i.putExtra("body", body.length() > 60000 ? body.substring(0, 60000) : body);
            c.startActivity(i);
        } catch (Throwable ignore) { }
    }

    static boolean hasPending(Context c) { return new File(c.getFilesDir(), PENDING).exists(); }

    private int dp(int v) { return (int) (v * getResources().getDisplayMetrics().density); }

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        String body = getIntent().getStringExtra("body");
        File pending = new File(getFilesDir(), PENDING);
        if (body == null) {
            try { body = new String(LogFile.readBytes(pending), "UTF-8"); } catch (Throwable t) { body = "(no details were saved)"; }
        }
        pending.delete();
        final String text = body;

        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xFF151A23);
        root.setPadding(dp(16), dp(24), dp(16), dp(16));

        TextView title = new TextView(this);
        title.setText("Music App stopped");
        title.setTextColor(0xFFFFFFFF); title.setTextSize(22); title.setTypeface(Typeface.DEFAULT_BOLD);
        root.addView(title);

        TextView hint = new TextView(this);
        hint.setText("The details below were saved to the log file (Music/music app/music_app_log.txt). Tap Share or Copy and send them to whoever is helping you.");
        hint.setTextColor(0xFFB8C2D6); hint.setTextSize(14); hint.setPadding(0, dp(8), 0, dp(8));
        root.addView(hint);

        ScrollView sv = new ScrollView(this);
        TextView tv = new TextView(this);
        tv.setText(text); tv.setTextIsSelectable(true); tv.setTypeface(Typeface.MONOSPACE);
        tv.setTextSize(12); tv.setTextColor(0xFFFFC9C9); tv.setPadding(dp(8), dp(8), dp(8), dp(8));
        tv.setBackgroundColor(0xFF1B2230);
        sv.addView(tv);
        root.addView(sv, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL); row.setGravity(Gravity.CENTER); row.setPadding(0, dp(12), 0, 0);
        row.addView(button("Share", v -> shareText(this, text + "\n\n--- recent log ---\n" + LogFile.tail(this, 30000))));
        row.addView(button("Copy", v -> {
            ((ClipboardManager) getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("Music App crash", text));
            Toast.makeText(this, "Copied", Toast.LENGTH_SHORT).show();
        }));
        row.addView(button("Open again", v -> {
            Intent i = new Intent(this, MainActivity.class);
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TASK);
            startActivity(i); finish();
        }));
        root.addView(row);
        setContentView(root);
    }

    private Button button(String label, View.OnClickListener l) {
        Button bt = new Button(this);
        bt.setText(label); bt.setOnClickListener(l);
        bt.setLayoutParams(new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));
        return bt;
    }

    static void shareText(Context c, String text) {
        try {
            if (text.length() > 90000) text = text.substring(text.length() - 90000);
            Intent s = new Intent(Intent.ACTION_SEND);
            s.setType("text/plain"); s.putExtra(Intent.EXTRA_TEXT, text); s.putExtra(Intent.EXTRA_SUBJECT, "Music App log");
            Intent ch = Intent.createChooser(s, "Send the log");
            ch.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            c.startActivity(ch);
        } catch (Throwable ignore) { }
    }
}
