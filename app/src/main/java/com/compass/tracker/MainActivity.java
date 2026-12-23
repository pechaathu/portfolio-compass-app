package com.compass.tracker;

import android.annotation.SuppressLint;
import android.app.DownloadManager;
import android.content.Context;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.webkit.CookieManager;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.JavascriptInterface;
import android.content.Intent;
import android.os.Build;
import android.util.Base64;
import android.content.ContentValues;
import android.provider.MediaStore;
import android.widget.Toast;

import java.io.OutputStream;
import java.io.FileOutputStream;
import java.io.File;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;
import androidx.appcompat.app.AppCompatActivity;
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout;

public class MainActivity extends AppCompatActivity {

    private WebView web;
    private SwipeRefreshLayout refresh;
    private ValueCallback<Uri[]> filePathCallback;
    private ActivityResultLauncher<Intent> fileChooser;

    @SuppressLint("SetJavaScriptEnabled")
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        refresh = new SwipeRefreshLayout(this);
        web = new WebView(this);
        refresh.addView(web);
        setContentView(refresh);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);           // localStorage (targets, chit names)
        s.setDatabaseEnabled(true);             // IndexedDB (holdings / txns / chit)
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setLoadWithOverviewMode(true);
        s.setUseWideViewPort(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setMediaPlaybackRequiresUserGesture(false);
        // allow the bundled file:// page to call your https cloud server
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_COMPATIBILITY_MODE);

        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, true);

        // Bridge so the dashboard's Excel/JSON "Export" (blob downloads, which a
        // plain WebView drops) actually saves to the phone's Downloads folder.
        web.addJavascriptInterface(new DownloadBridge(), "AndroidDownloader");

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView webView,
                                             ValueCallback<Uri[]> cb,
                                             FileChooserParams params) {
                filePathCallback = cb;
                try {
                    fileChooser.launch(params.createIntent());
                } catch (Exception e) {
                    filePathCallback = null;
                    return false;
                }
                return true;
            }
        });

        web.setWebViewClient(new WebViewClient() {
            // Inject the cloud server URL BEFORE the page's own scripts run,
            // so the dashboard's `const SERVER` picks it up.
            @Override
            public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
                String server = Config.SERVER_URL == null ? "" : Config.SERVER_URL.trim();
                if (!server.isEmpty()) {
                    view.evaluateJavascript(
                        "window.COMPASS_SERVER=" + jsString(server) + ";", null);
                }
            }
            @Override
            public void onPageFinished(WebView view, String url) {
                refresh.setRefreshing(false);
                // Override blob/data anchor downloads so Export buttons work:
                // read the blob as base64 and hand it to the Android bridge.
                view.evaluateJavascript(DOWNLOAD_SHIM, null);
            }
            // Keep navigation inside the WebView; open real external links in browser
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest req) {
                Uri u = req.getUrl();
                String scheme = u.getScheme();
                if (scheme != null && (scheme.equals("http") || scheme.equals("https"))) {
                    // annual-report PDFs / external sources → system browser
                    startActivity(new Intent(Intent.ACTION_VIEW, u));
                    return true;
                }
                return false;
            }
        });

        // Let the dashboard's "Export" buttons save files to Downloads
        web.setDownloadListener((url, ua, contentDisposition, mimetype, contentLength) -> {
            try {
                DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
                String name = URLUtil.guessFileName(url, contentDisposition, mimetype);
                r.setMimeType(mimetype);
                r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
                r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
                DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
                dm.enqueue(r);
                Toast.makeText(this, "Saving " + name + " to Downloads", Toast.LENGTH_SHORT).show();
            } catch (Exception e) {
                Toast.makeText(this, "Download failed: " + e.getMessage(), Toast.LENGTH_LONG).show();
            }
        });

        fileChooser = registerForActivityResult(
            new ActivityResultContracts.StartActivityForResult(),
            result -> {
                if (filePathCallback == null) return;
                Uri[] results = null;
                if (result.getResultCode() == RESULT_OK && result.getData() != null) {
                    Intent data = result.getData();
                    if (data.getDataString() != null) {
                        results = new Uri[]{ Uri.parse(data.getDataString()) };
                    }
                }
                filePathCallback.onReceiveValue(results);
                filePathCallback = null;
            });

        refresh.setOnRefreshListener(() -> web.reload());

        if (savedInstanceState != null) {
            web.restoreState(savedInstanceState);
        } else {
            web.loadUrl("file:///android_asset/index.html");
        }
    }

    private static String jsString(String s) {
        return "\"" + s.replace("\\", "\\\\").replace("\"", "\\\"") + "\"";
    }

    // JS injected after each load: intercept clicks on <a download> whose href is
    // a blob: or data: URL, convert the payload to base64, and pass it to Android.
    private static final String DOWNLOAD_SHIM =
        "(function(){" +
        "  if(window.__compassDLShim)return; window.__compassDLShim=true;" +
        "  function send(name,b64){ try{ AndroidDownloader.saveBase64(name,b64); }catch(e){} }" +
        "  function handle(href,name){" +
        "    fetch(href).then(r=>r.blob()).then(b=>{" +
        "      var fr=new FileReader();" +
        "      fr.onloadend=function(){ var s=fr.result||''; var i=s.indexOf(','); send(name, i>=0?s.slice(i+1):s); };" +
        "      fr.readAsDataURL(b);" +
        "    }).catch(function(){});" +
        "  }" +
        "  document.addEventListener('click',function(ev){" +
        "    var a=ev.target; while(a&&a.tagName!=='A') a=a.parentElement;" +
        "    if(!a) return; var href=a.getAttribute('href')||'';" +
        "    if(href.indexOf('blob:')===0||href.indexOf('data:')===0){" +
        "      ev.preventDefault();" +
        "      var nm=a.getAttribute('download')||('compass-'+Date.now());" +
        "      handle(href,nm);" +
        "    }" +
        "  },true);" +
        "})();";

    /** Receives base64 file payloads from the page and writes them to Downloads. */
    public class DownloadBridge {
        @JavascriptInterface
        public void saveBase64(String filename, String base64) {
            try {
                byte[] bytes = Base64.decode(base64, Base64.DEFAULT);
                String safe = (filename == null || filename.isEmpty())
                        ? ("compass-" + System.currentTimeMillis()) : filename;
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
                    ContentValues cv = new ContentValues();
                    cv.put(MediaStore.Downloads.DISPLAY_NAME, safe);
                    cv.put(MediaStore.Downloads.MIME_TYPE, guessMime(safe));
                    cv.put(MediaStore.Downloads.IS_PENDING, 1);
                    Uri col = MediaStore.Downloads.EXTERNAL_CONTENT_URI;
                    Uri item = getContentResolver().insert(col, cv);
                    if (item != null) {
                        try (OutputStream os = getContentResolver().openOutputStream(item)) {
                            if (os != null) os.write(bytes);
                        }
                        cv.clear();
                        cv.put(MediaStore.Downloads.IS_PENDING, 0);
                        getContentResolver().update(item, cv, null, null);
                    }
                } else {
                    File dir = android.os.Environment.getExternalStoragePublicDirectory(
                            android.os.Environment.DIRECTORY_DOWNLOADS);
                    if (!dir.exists()) dir.mkdirs();
                    File out = new File(dir, safe);
                    try (FileOutputStream fos = new FileOutputStream(out)) {
                        fos.write(bytes);
                    }
                }
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                        "Saved " + safe + " to Downloads", Toast.LENGTH_SHORT).show());
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(MainActivity.this,
                        "Save failed: " + e.getMessage(), Toast.LENGTH_LONG).show());
            }
        }
    }

    private static String guessMime(String name) {
        String n = name.toLowerCase();
        if (n.endsWith(".xlsx")) return "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
        if (n.endsWith(".csv"))  return "text/csv";
        if (n.endsWith(".json")) return "application/json";
        if (n.endsWith(".html")) return "text/html";
        if (n.endsWith(".pdf"))  return "application/pdf";
        return "application/octet-stream";
    }

    @Override
    protected void onSaveInstanceState(Bundle outState) {
        super.onSaveInstanceState(outState);
        web.saveState(outState);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }
}
