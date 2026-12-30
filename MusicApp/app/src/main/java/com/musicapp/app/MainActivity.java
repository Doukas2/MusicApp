package com.musicapp.app;

import android.Manifest;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.ViewGroup;
import android.webkit.*;
import android.widget.FrameLayout;
import android.widget.Toast;
import androidx.activity.ComponentActivity;
import androidx.activity.OnBackPressedCallback;
import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.*;
import java.net.HttpURLConnection;
import java.net.URL;

public class MainActivity extends ComponentActivity {
    private WebView web;
    private FrameLayout rootView;     // the main layout
    private FrameLayout siteBox;      // the in-app website window (null when closed)
    private WebView siteWeb;          // the tab on screen
    private final java.util.ArrayList<WebView> tabs = new java.util.ArrayList<>();   // forgotten when the window closes
    private android.widget.LinearLayout tabStrip;
    private FrameLayout tabPages;
    private String siteUrl, siteStart;   // the first address and its typing script, used again by "+"
    private Bridge bridge;
    private boolean started = false;
    private ValueCallback<Uri[]> fileCb;
    private String pendingFolderId;
    private ActivityResultLauncher<Uri> treeLauncher;
    private ActivityResultLauncher<Intent> fileLauncher;

    @Override protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        bridge = new Bridge(this);
        treeLauncher = registerForActivityResult(new ActivityResultContracts.OpenDocumentTree(), uri -> {
            if (pendingFolderId != null) {
                bridge.results.put(pendingFolderId, uri == null ? "" : uri.toString());
                pendingFolderId = null;
            }
        });
        fileLauncher = registerForActivityResult(new ActivityResultContracts.StartActivityForResult(), r -> {
            Uri[] res = WebChromeClient.FileChooserParams.parseResult(r.getResultCode(), r.getData());
            if (fileCb != null) { fileCb.onReceiveValue(res); fileCb = null; }
        });

        if (CrashActivity.hasPending(this)) {       // a crash from last time that was never shown
            startActivity(new Intent(this, CrashActivity.class));
            finish();
            return;
        }

        try {
            getWindow().setStatusBarColor(0xFF151A23);
            getWindow().setNavigationBarColor(0xFF151A23);
            FrameLayout root = new FrameLayout(this);
            root.setBackgroundColor(0xFF151A23);
            rootView = root;
            web = new WebView(this);
            web.setBackgroundColor(0xFF151A23);
            root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
            setContentView(root);
            setupWebView();
            getOnBackPressedDispatcher().addCallback(this, new OnBackPressedCallback(true) {
                @Override public void handleOnBackPressed() {
                    // The back button never closes the app: it goes back one step or cancels what is open.
                    if (siteBox != null) {          // the website window is open: go back inside it, or close it
                        if (siteWeb != null && siteWeb.canGoBack()) siteWeb.goBack();
                        else if (tabs.size() > 1) closeTab(siteWeb); else closeSite();
                        return;
                    }
                    if (!started) return;
                    web.evaluateJavascript("(window.androidBack?window.androidBack():false)", null);
                }
            });
            if (hasAccess()) startApp();
            else web.loadUrl("file:///android_asset/welcome.html");
        } catch (Throwable t) {
            CrashActivity.launch(this, "The app could not open its screen", LogFile.stack(t));
        }
    }

    /** true while the app is on screen (no "finished" notification is needed then) */
    static volatile boolean visible = false;

    /** Android 13+: asks once for permission to show the "finished" notification. */
    void askNotifyOnce() {
        try {
            if (android.os.Build.VERSION.SDK_INT < 33) return;
            if (checkSelfPermission("android.permission.POST_NOTIFICATIONS") == android.content.pm.PackageManager.PERMISSION_GRANTED) return;
            android.content.SharedPreferences sp = getSharedPreferences("retag_update", MODE_PRIVATE);
            if (sp.getBoolean("askedNotify", false)) return;
            sp.edit().putBoolean("askedNotify", true).apply();
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 77);
        } catch (Throwable t) { LogFile.append(this, "askNotify: " + LogFile.stack(t)); }
    }

    @Override protected void onPause() { visible = false; super.onPause(); }

    @Override protected void onResume() {
        super.onResume();
        visible = true;
        try { if (web != null && !started && hasAccess()) startApp(); } catch (Throwable t) { LogFile.append(this, "onResume: " + LogFile.stack(t)); }
        // First time the app is open (file access is done): ask once, right away, for the permission that lets it install its own updates.
        try {
            android.content.SharedPreferences sp = getSharedPreferences("retag_update", MODE_PRIVATE);
            if (started && !sp.getBoolean("askedInstall", false)) {
                sp.edit().putBoolean("askedInstall", true).apply();
                Updater.askInstallPermission(this);
            }
        } catch (Throwable t) { LogFile.append(this, "install permission: " + LogFile.stack(t)); }
    }

    @Override public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        super.onRequestPermissionsResult(code, perms, results);
        if (!started && hasAccess()) startApp();
    }

    // ------------------------------------------------------------------ access
    private boolean hasAccess() {
        if (Build.VERSION.SDK_INT >= 30) return Environment.isExternalStorageManager();
        return checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED;
    }

    void requestAll() {
        try {
            if (Build.VERSION.SDK_INT >= 30) {
                try {
                    startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:" + getPackageName())));
                } catch (Exception e) {
                    startActivity(new Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION));
                }
            } else {
                requestPermissions(new String[]{Manifest.permission.READ_EXTERNAL_STORAGE, Manifest.permission.WRITE_EXTERNAL_STORAGE}, 1);
            }
        } catch (Throwable t) {
            LogFile.append(this, "requestAll: " + LogFile.stack(t));
            toast("Could not open the Android settings screen. Open Settings > Apps > Re-tag > Permissions and allow file access.");
        }
    }

    // ------------------------------------------------------------------ Python engine
    private void startApp() {
        started = true;
        try {   // show that something is happening while the engine starts
            web.evaluateJavascript("(function(){if(document.getElementById('all'))document.body.innerHTML='<div style=\"padding:48px 24px;font:18px sans-serif;color:#b8c2d6\">Starting Re-tag...</div>'})()", null);
        } catch (Throwable ignore) { }
        new Thread(() -> {
            try {
                if (!Python.isStarted()) Python.start(new AndroidPlatform(getApplicationContext()));
                String r = Python.getInstance().getModule("musicapp_main")
                        .callAttr("start", getApplicationContext(), bridge, getFilesDir().getAbsolutePath()).toString();
                String[] p = r.split("\\|");
                final String url = "http://127.0.0.1:" + p[0] + "/?t=" + p[1];
                runOnUiThread(() -> web.loadUrl(url));
            } catch (Throwable t) {
                started = false;
                final String why = LogFile.stack(t);
                runOnUiThread(() -> CrashActivity.launch(this, "The music engine could not start", why));
            }
        }, "start-python").start();
    }

    /** Own folder browser: Android's system picker refuses Download and other top folders, but this app has all-files access. */
    private void browseFolder(final String id, final File dir) {
        final File[] kids = dir.listFiles(f -> f.isDirectory() && !f.getName().startsWith("."));
        final java.util.List<File> list = new java.util.ArrayList<>();
        if (kids != null) { java.util.Arrays.sort(kids, (a, b) -> a.getName().compareToIgnoreCase(b.getName())); list.addAll(java.util.Arrays.asList(kids)); }
        final File root = Environment.getExternalStorageDirectory();
        final boolean top = dir.equals(root);
        final java.util.List<String> names = new java.util.ArrayList<>();
        if (!top) names.add("\u2190  Back (up one folder)");
        for (File f : list) names.add("\uD83D\uDCC1  " + f.getName());
        String title = dir.getAbsolutePath().replace(root.getAbsolutePath(), "Internal storage");
        android.app.AlertDialog.Builder b = new android.app.AlertDialog.Builder(this)
            .setTitle(title)
            .setItems(names.toArray(new String[0]), (d, which) -> {
                if (!top && which == 0) browseFolder(id, dir.getParentFile());
                else browseFolder(id, list.get(which - (top ? 0 : 1)));
            })
            .setPositiveButton("Use this folder", (d, w) -> {
                String rel = dir.getAbsolutePath().substring(root.getAbsolutePath().length());
                if (rel.startsWith("/")) rel = rel.substring(1);
                bridge.results.put(id, "content://folder/tree/" + Uri.encode("primary:" + rel));
            })
            .setNegativeButton("Cancel", (d, w) -> bridge.results.put(id, ""))
            .setOnCancelListener(d -> bridge.results.put(id, ""));
        b.show();
    }

    void launchFolderPicker(String id) {
        if (hasAccess()) { browseFolder(id, Environment.getExternalStorageDirectory()); return; }
        pendingFolderId = id;
        try { treeLauncher.launch(null); }
        catch (Throwable t) {
            LogFile.append(this, "folder picker: " + LogFile.stack(t));
            bridge.results.put(id, "");
        }
    }

    // ------------------------------------------------------------------ WebView
    private void setupWebView() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);
        web.addJavascriptInterface(new Js(), "Android");
        if (android.os.Build.VERSION.SDK_INT >= 26) web.setRendererPriorityPolicy(WebView.RENDERER_PRIORITY_IMPORTANT, false);

        web.setWebViewClient(new WebViewClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest r) {
                if ("/app-icon.png".equals(r.getUrl().getPath()))           // the one app icon image (res/drawable-nodpi/ic_launcher_foreground.png)
                    return new WebResourceResponse("image/png", null, getResources().openRawResource(R.drawable.ic_launcher_foreground));
                return null;
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                Uri u = r.getUrl();
                String host = u.getHost();
                if ("file".equals(u.getScheme()) || "127.0.0.1".equals(host)) return false;
                try { startActivity(new Intent(Intent.ACTION_VIEW, u)); }       // links open in the browser
                catch (Throwable t) { toast("No app can open this link"); }
                return true;
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) {
                    LogFile.append(MainActivity.this, "Page error: " + e.getDescription() + " " + r.getUrl());
                    v.loadData("<body style='background:#151a23;color:#fff;font-family:sans-serif;padding:24px'><h3>The screen could not load</h3><p>"
                            + e.getDescription() + "</p><p>Close the app and open it again. The details were saved to the log.</p></body>", "text/html", "UTF-8");
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams params) {
                if (fileCb != null) fileCb.onReceiveValue(null);
                fileCb = cb;
                try { fileLauncher.launch(params.createIntent()); return true; }
                catch (Throwable t) { fileCb = null; return false; }
            }
            @Override public boolean onConsoleMessage(ConsoleMessage m) {
                if (m.messageLevel() == ConsoleMessage.MessageLevel.ERROR)
                    LogFile.append(MainActivity.this, "Screen console error: " + m.message() + " (line " + m.lineNumber() + ")");
                return true;
            }
        });
        web.setDownloadListener((url, ua, cd, mime, len) -> downloadFile(url, ua, cd, mime));
    }

    /** Fetch a WebView download, preserving the browser user-agent and site cookies. */
    private void downloadFile(final String url, final String userAgent, final String contentDisposition, final String mimeType) {
        new Thread(() -> {
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
                c.setInstanceFollowRedirects(true);
                c.setConnectTimeout(20000);
                c.setReadTimeout(60000);
                if (userAgent != null && !userAgent.isEmpty()) c.setRequestProperty("User-Agent", userAgent);
                String ck = CookieManager.getInstance().getCookie(url);
                if (ck != null) c.setRequestProperty("Cookie", ck);
                c.connect();
                int status = c.getResponseCode();
                if (status < 200 || status >= 300) throw new IOException("HTTP " + status);
                String cd = c.getHeaderField("Content-Disposition");
                if (cd == null) cd = contentDisposition;
                String mime = c.getContentType();
                if (mime == null || mime.isEmpty()) mime = mimeType;
                String name = URLUtil.guessFileName(c.getURL().toString(), cd, mime);
                try (InputStream in = c.getInputStream()) {
                    saveStream(name, mime == null ? "application/octet-stream" : mime, in);
                } finally {
                    c.disconnect();
                }
                toast("Saved to your Downloads folder: " + name);
            } catch (Throwable t) {
                LogFile.append(this, "download: " + LogFile.stack(t));
                toast("Download failed: " + t.getMessage());
            }
        }, "website-download").start();
    }

    private void saveStream(String name, String mime, InputStream in) throws Exception {
        if (Build.VERSION.SDK_INT >= 29) {
            ContentValues v = new ContentValues();
            v.put(MediaStore.MediaColumns.DISPLAY_NAME, name);
            v.put(MediaStore.MediaColumns.MIME_TYPE, mime);
            v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS);
            Uri uri = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
            if (uri == null) throw new IOException("Could not create the file in Downloads");
            try (OutputStream o = getContentResolver().openOutputStream(uri)) { copy(in, o); }
        } else {
            File dir = Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS);
            dir.mkdirs();
            try (OutputStream o = new FileOutputStream(new File(dir, name))) { copy(in, o); }
        }
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        byte[] buf = new byte[16384]; int n;
        while ((n = in.read(buf)) > 0) out.write(buf, 0, n);
    }

    // ------------------------------------------------------------------ website window (types a search for you)
    void openSite(final String url, final String script) {
        closeSite();
        siteUrl = url;
        siteStart = script;
        FrameLayout box = new FrameLayout(this);
        box.setBackgroundColor(0xFF151A23);
        android.widget.LinearLayout col = new android.widget.LinearLayout(this);
        col.setOrientation(android.widget.LinearLayout.VERTICAL);

        android.widget.Button close = new android.widget.Button(this);
        close.setText("Close website");
        close.setOnClickListener(v -> closeSite());
        col.addView(close, new android.widget.LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        android.widget.HorizontalScrollView scroll = new android.widget.HorizontalScrollView(this);
        tabStrip = new android.widget.LinearLayout(this);
        scroll.addView(tabStrip);
        col.addView(scroll, new android.widget.LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        tabPages = new FrameLayout(this);
        col.addView(tabPages, new android.widget.LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f));

        box.addView(col, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        rootView.addView(box, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        siteBox = box;
        WebView w = newTab(script);
        showTab(w);
        w.loadUrl(url);
    }

    /** One more tab (not shown yet). script: typed into the page after it first loads, or null. */
    private WebView newTab(final String script) {
        WebView w = new WebView(this);
        w.setTag(script);
        WebSettings ws = w.getSettings();
        ws.setJavaScriptEnabled(true);
        ws.setDomStorageEnabled(true);
        ws.setLoadWithOverviewMode(true);
        ws.setSupportMultipleWindows(true);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(w, true);
        // NOTE: the Android bridge is NOT given to this window: other websites must not control the app.
        w.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                String sc = r.getUrl().getScheme();
                if ("http".equals(sc) || "https".equals(sc)) return false;      // stay inside the window
                try { startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl())); } catch (Throwable ignore) { }
                return true;
            }
            @Override public void onPageFinished(WebView v, String u) {
                Object sc = v.getTag();
                if (sc != null) {                // run the typing script once, after the first page has loaded
                    v.setTag(null);
                    v.evaluateJavascript((String) sc, null);
                }
                drawTabs();
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (!r.isForMainFrame()) return;
                LogFile.append(MainActivity.this, "Website error: " + e.getDescription() + " " + r.getUrl());
                int code = e.getErrorCode();
                final Uri page = r.getUrl();
                String sc = page.getScheme();
                if ((code == ERROR_CONNECT || code == ERROR_HOST_LOOKUP) && ("http".equals(sc) || "https".equals(sc)) && !isFinishing()) {
                    new android.app.AlertDialog.Builder(MainActivity.this)
                        .setMessage("This page can't open inside the app. Open it in your browser?")
                        .setPositiveButton("Open", (d, which) -> {
                            try { startActivity(new Intent(Intent.ACTION_VIEW, page)); } catch (Throwable ignore) { toast("No browser found"); }
                        })
                        .setNegativeButton("Cancel", null)
                        .show();
                }
            }
        });
        // Download links must be handled in these website tabs too. The main app
        // WebView has its own listener, but popup/new tabs are separate WebViews.
        w.setDownloadListener((url, ua, cd, mime, len) -> downloadFile(url, ua, cd, mime));
        w.setWebChromeClient(new WebChromeClient() {
            @Override public void onReceivedTitle(WebView v, String title) { drawTabs(); }
            // a link or button that asks for a new window gets a new tab (only after a real tap)
            @Override public boolean onCreateWindow(WebView v, boolean dialog, boolean userGesture, android.os.Message result) {
                if (!userGesture || tabs.size() >= 8) return false;
                WebView n = newTab(null);
                ((WebView.WebViewTransport) result.obj).setWebView(n);
                result.sendToTarget();
                showTab(n);
                return true;
            }
            @Override public void onCloseWindow(WebView v) { closeTab(v); }
        });
        // hold a link (or a picture that is a link) to open it in a new tab
        w.setOnLongClickListener(v -> {
            WebView.HitTestResult hit = w.getHitTestResult();
            int type = hit.getType();
            if (type != WebView.HitTestResult.SRC_ANCHOR_TYPE && type != WebView.HitTestResult.SRC_IMAGE_ANCHOR_TYPE) return false;
            android.os.Handler h = new android.os.Handler(android.os.Looper.getMainLooper()) {
                @Override public void handleMessage(android.os.Message m) {
                    String u = m.getData().getString("url");
                    if (siteBox == null || u == null || !(u.startsWith("http://") || u.startsWith("https://"))) return;
                    if (tabs.size() >= 8) { toast("Close a tab first"); return; }
                    newTab(null).loadUrl(u);
                    drawTabs();
                    toast("Opened in a new tab");
                }
            };
            w.requestFocusNodeHref(h.obtainMessage());
            return true;
        });
        w.setVisibility(android.view.View.GONE);
        tabs.add(w);
        tabPages.addView(w, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        return w;
    }

    private void showTab(WebView w) {
        siteWeb = w;
        for (WebView t : tabs) t.setVisibility(t == w ? android.view.View.VISIBLE : android.view.View.GONE);
        drawTabs();
    }

    private void closeTab(WebView w) {
        int at = tabs.indexOf(w);
        if (at < 0) return;
        if (tabs.size() == 1) { closeSite(); return; }
        tabs.remove(at);
        tabPages.removeView(w);
        w.destroy();
        if (siteWeb == w) showTab(tabs.get(Math.max(0, at - 1))); else drawTabs();
    }

    /** The row of tabs: tap to switch, x to close, + for a fresh copy of the search. */
    private void drawTabs() {
        if (tabStrip == null) return;
        tabStrip.removeAllViews();
        for (int i = 0; i < tabs.size(); i++) {
            final WebView t = tabs.get(i);
            String title = t.getTitle();
            if (title == null || title.isEmpty()) title = "Tab " + (i + 1);
            if (title.length() > 16) title = title.substring(0, 15) + "\u2026";
            tabButton(title, t == siteWeb, v -> showTab(t));
            if (tabs.size() > 1) tabButton("\u2715", t == siteWeb, v -> closeTab(t));
        }
        tabButton("+", false, v -> {
            if (tabs.size() >= 8) { toast("Close a tab first"); return; }
            WebView n = newTab(siteStart);
            showTab(n);
            n.loadUrl(siteUrl);
        });
    }

    private void tabButton(String text, boolean on, android.view.View.OnClickListener tap) {
        android.widget.Button b = new android.widget.Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextColor(on ? 0xFF151A23 : 0xFFFFFFFF);
        b.setBackgroundColor(on ? 0xFF6FA8E0 : 0xFF2A3142);
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setPadding(32, 0, 32, 0);
        b.setOnClickListener(tap);
        android.widget.LinearLayout.LayoutParams p = new android.widget.LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        p.setMargins(text.equals("\u2715") ? 0 : 8, 4, 0, 4);
        tabStrip.addView(b, p);
    }

    void closeSite() {
        if (siteBox == null) return;
        try { rootView.removeView(siteBox); } catch (Throwable ignore) { }
        for (WebView t : tabs) {
            try { t.stopLoading(); tabPages.removeView(t); t.destroy(); } catch (Throwable ignore) { }
        }
        tabs.clear();
        siteBox = null; siteWeb = null; tabStrip = null; tabPages = null;
    }

    private void toast(final String m) { runOnUiThread(() -> Toast.makeText(this, m, Toast.LENGTH_LONG).show()); }

    /** What the screens can call, as "Android.something(...)". */
    class Js {
        @JavascriptInterface public void allowAll() { runOnUiThread(() -> requestAll()); }

        /** Updates: installs the downloaded APK ("ok", "permission" or "error: ..."); the GitHub token stays inside the app. */
        @JavascriptInterface public String installApk(final String path) { return Updater.install(MainActivity.this, path); }
        @JavascriptInterface public boolean canInstallApps() { return Updater.canInstall(MainActivity.this); }
        @JavascriptInterface public String getUpdateToken() { return Updater.getToken(MainActivity.this); }
        @JavascriptInterface public void setUpdateToken(final String t) { Updater.setToken(MainActivity.this, t); }

        @JavascriptInterface public boolean copyText(final String t) {
            runOnUiThread(() -> ((ClipboardManager) getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("Re-tag", t)));
            return true;
        }

        @JavascriptInterface public void saveText(final String name, final String text) {
            new Thread(() -> {
                try {
                    saveStream(name, "text/plain", new ByteArrayInputStream(text.getBytes("UTF-8")));
                } catch (Throwable t) {
                    LogFile.append(MainActivity.this, "saveText: " + LogFile.stack(t));
                    toast("Could not save: " + t.getMessage());
                }
            }).start();
        }

        @JavascriptInterface public void logError(String m) { LogFile.append(MainActivity.this, "Screen error: " + m); }

        @JavascriptInterface public void openUrl(final String u) {
            runOnUiThread(() -> { try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(u))); } catch (Throwable ignore) { } });
        }

        /** Opens the website inside the app and, when it has loaded, runs the script (types the search and presses Search). */
        @JavascriptInterface public void openUrlWithScript(final String u, final String script) {
            runOnUiThread(() -> {
                try {
                    String sc = Uri.parse(u).getScheme();
                    if (!"http".equals(sc) && !"https".equals(sc)) { toast("The website address must start with https://"); return; }
                    openSite(u, script);
                } catch (Throwable t) {
                    LogFile.append(MainActivity.this, "openUrlWithScript: " + LogFile.stack(t));
                    try { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(u))); } catch (Throwable ignore) { }
                }
            });
        }

        @JavascriptInterface public void shareLog() {
            runOnUiThread(() -> CrashActivity.shareText(MainActivity.this, LogFile.tail(MainActivity.this, 60000)));
        }
    }
}
