package com.musicapp.app;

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
}
