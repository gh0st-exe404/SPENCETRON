package com.spencetron.app;

import android.annotation.SuppressLint;
import android.annotation.TargetApi;
import android.app.Activity;
import android.app.AlertDialog;
import android.app.DownloadManager;
import android.content.ActivityNotFoundException;
import android.content.BroadcastReceiver;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.graphics.Insets;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.ConsoleMessage;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.webkit.PermissionRequest;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageButton;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

/**
 * Android shell for SPENCETRON: the same role {@code SpencetronDesktop/MainWindow.xaml.cs} plays on
 * Windows. The grid UI, agent loop and bot desktops all live on the user's own SPENCETRON control
 * server (port 7717); this activity connects to it, shows the native-WebView-optimised grid UI,
 * and supplies the pieces a plain WebView lacks: a server splash/connect screen, file uploads
 * through the Storage Access Framework, downloads, clipboard paste, JS dialogs, live desktop
 * WebSocket/VNC rendering and a menu to switch servers or clear site data.
 */
public class MainActivity extends Activity {

    private static final String TAG = "Spencetron";
    private static final String PREFS = "spencetron";
    private static final String KEY_SERVER = "server_url";
    private static final String KEY_RECENT = "recent_servers";
    private static final int MAX_RECENT = 5;
    private static final int REQ_FILE = 1001;
    private static final int REQ_STORAGE = 1002;

    /**
     * Phone-width compatibility layer injected into the grid UI (the server's own web/ files are
     * never modified). The upstream UI is responsive down to its 820 px sidebar breakpoint, but
     * on phone widths a few things still overflow: the topbar buttons are clipped, the welcome
     * panel sizes to its max-content width, the chat composer's grid track grows to its nowrap
     * hint/textarea, and the brain dropzone/segmented control sit side by side. These rules are
     * appended as the last stylesheet in the page, so they win over the upstream rules of equal
     * specificity. Validated against the real UI at 320 / 360 / 412 px widths.
     */
    private static final String PHONE_CSS = """
            @media (max-width: 760px) {
              .topbar { gap: 5px; padding: 0 8px; }
              .brand { flex: 0 1 auto; min-width: 0; overflow: hidden; font-size: 12px; letter-spacing: 0.06em; margin-right: 0; }
              .brand .logo { width: 10px; height: 10px; margin-right: 6px; }
              .topbar button, .topbar .btn { padding: 6px 8px; font-size: 10px; letter-spacing: 0.08em; }
              .topbar .kill { padding: 6px 10px; }
              .welcome { grid-template-columns: minmax(0, 1fr); padding: 12px; }
              .welcome-panel { width: 100%; max-width: 100%; padding: 16px; gap: 12px; }
              .welcome-panel h1 { font-size: 18px; letter-spacing: 0.12em; }
              .welcome-lead { line-height: 1.55; }
              .welcome-step { flex-wrap: wrap; gap: 10px; padding: 12px; }
              .welcome-step .step-text { min-width: 0; flex: 1 1 150px; }
              .welcome-step button, .welcome-step .btn { flex: 1 1 100%; justify-content: center; }
              .view-inner { padding: 12px; gap: 14px; }
              .composer { grid-template-columns: minmax(0, 1fr); }
              .composer-box, .composer-row, .attach-tray { min-width: 0; max-width: 100%; }
              .brain-side { max-height: 46cqh; }
              .brain-side .dropzone { display: flex; flex-wrap: wrap; justify-content: center; align-items: center; gap: 6px; padding: 8px; }
              .brain-controls { flex-wrap: wrap; }
              .brain-controls .seg { margin-right: 0; max-width: 100%; }
              .drop-actions { justify-content: center; }
              .tab { padding-left: 5px; padding-right: 5px; font-size: 9.5px; letter-spacing: 0.02em; gap: 2px; }
            }
            """;

    private static final String NARROW_CSS = """
            @media (max-width: 380px) {
              .topbar { padding: 0 6px; gap: 4px; }
              .brand { display: block; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 10.5px; letter-spacing: 0.02em; line-height: 52px; height: 52px; }
              .brand .logo { vertical-align: middle; margin-right: 4px; position: relative; top: -1px; }
              .topbar button, .topbar .btn { padding: 5px 6px; font-size: 9.5px; letter-spacing: 0.04em; }
              .topbar .kill { padding: 5px 8px; }
            }
            """;

    private View rootView;
    private WebView webView;
    private ProgressBar pageProgress;
    private ScrollView connectPanel;
    private TextView connectStatus;
    private ProgressBar connectSpinner;
    private EditText serverInput;
    private Button connectButton;
    private TextView cancelButton;
    private View recentBox;
    private LinearLayout recentContainer;
    private TextView helpBox;
    private ImageButton menuButton;

    private SharedPreferences prefs;
    private Handler mainHandler;
    private ExecutorService ioExecutor;

    /** Normalised origin of the grid we are on (or connecting to), e.g. http://192.168.1.20:7717 */
    private String serverOrigin;
    /** Origin of the page that last loaded successfully; null before the first load. */
    private String pageOrigin;
    /** A server probe is running. */
    private boolean probing;
    /** The grid page has loaded and the connect overlay is hidden. */
    private boolean pageReady;
    /** The current main-frame load failed; onPageFinished must not reveal the page. */
    private boolean loadFailed;
    private boolean destroyed;
    private long lastBackPress;

    private ValueCallback<Uri[]> filePathCallback;
    private PendingDownload pendingDownload;
    private long trackedDownloadId = -1;
    private String trackedDownloadName;
    private BroadcastReceiver downloadReceiver;
    private boolean receiverRegistered;

    private static final class PendingDownload {
        final String url;
        final String userAgent;
        final String fileName;
        final String mimeType;

        PendingDownload(String url, String userAgent, String fileName, String mimeType) {
            this.url = url;
            this.userAgent = userAgent;
            this.fileName = fileName;
            this.mimeType = mimeType;
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        // bindViews() MUST run before applyEdgeToEdge(): the latter attaches the inset listener
        // to rootView. Calling it earlier was a null-dereference crash on every Android 11+ phone.
        bindViews();
        if (Build.VERSION.SDK_INT >= 30) {
            applyEdgeToEdge();
        }
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        mainHandler = new Handler(Looper.getMainLooper());
        ioExecutor = Executors.newSingleThreadExecutor();
        configureWebView();
        registerDownloadReceiver();
        wireUi();
        renderRecents();

        String saved = ServerUrl.normalizeOrigin(prefs.getString(KEY_SERVER, null));
        if (saved != null) {
            serverInput.setText(saved);
            connectTo(saved);
        } else {
            showIdleState(getString(R.string.connect_prompt));
        }
    }

    private void bindViews() {
        rootView = findViewById(R.id.root);
        webView = findViewById(R.id.webview);
        pageProgress = findViewById(R.id.page_progress);
        connectPanel = findViewById(R.id.connect_panel);
        connectStatus = findViewById(R.id.connect_status);
        connectSpinner = findViewById(R.id.connect_spinner);
        serverInput = findViewById(R.id.server_input);
        connectButton = findViewById(R.id.connect_button);
        cancelButton = findViewById(R.id.cancel_button);
        recentBox = findViewById(R.id.recent_box);
        recentContainer = findViewById(R.id.recent_container);
        helpBox = findViewById(R.id.help_box);
        menuButton = findViewById(R.id.menu_button);
    }

    /**
     * Android 15 (API 35) draws apps edge-to-edge. On API 30+ the app opts in explicitly and pads
     * the root for the system bars, display cutout and the on-screen keyboard itself, so the web
     * UI never hides under the status bar, navigation bar or the IME.
     */
    @TargetApi(30)
    private void applyEdgeToEdge() {
        getWindow().setDecorFitsSystemWindows(false);
        WindowInsetsController controller = getWindow().getInsetsController();
        if (controller != null) {
            controller.setSystemBarsAppearance(0,
                    WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                            | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS);
        }
        rootView.setOnApplyWindowInsetsListener((v, insets) -> {
            Insets bars = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout()
                    | WindowInsets.Type.ime());
            v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
            return insets;
        });
    }

    private void configureWebView() {
        if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
            WebView.setWebContentsDebuggingEnabled(true);
        }

        WebSettings s = webView.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(true);
        s.setJavaScriptCanOpenWindowsAutomatically(false);
        s.setSupportMultipleWindows(false);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setDisplayZoomControls(false);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        s.setTextZoom(100);
        // The local SPENCETRON server (local-server/run_local.py) serves its simple mobile UI at
        // "/" for this marker and keeps the full desktop UI for browsers (and for /?ui=full).
        String ua = s.getUserAgentString();
        if (ua != null && !ua.contains("SpencetronAndroid/")) {
            s.setUserAgentString(ua + " SpencetronAndroid/1.0");
        }

        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(webView, false);

        // Only the configured SPENCETRON origin is ever loaded in the WebView; everything else is
        // handed to the system browser (see SpencetronClient.shouldOverrideUrlLoading).
        webView.addJavascriptInterface(new ClipboardBridge(this), "SpencetronAndroid");
        webView.setWebViewClient(new SpencetronClient());
        webView.setWebChromeClient(new SpencetronChrome());
        webView.setDownloadListener(this::onDownloadRequested);
    }

    private void wireUi() {
        connectButton.setOnClickListener(v -> attemptConnect());
        serverInput.setOnEditorActionListener((v, actionId, event) -> {
            boolean enter = event != null && event.getKeyCode() == KeyEvent.KEYCODE_ENTER
                    && event.getAction() == KeyEvent.ACTION_DOWN;
            if (actionId == EditorInfo.IME_ACTION_GO || enter) {
                attemptConnect();
                return true;
            }
            return false;
        });
        cancelButton.setOnClickListener(v -> cancelServerChange());
        menuButton.setOnClickListener(v -> showMenu());
        findViewById(R.id.help_toggle).setOnClickListener(v ->
                helpBox.setVisibility(helpBox.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE));
    }

    // -- connect flow ---------------------------------------------------------------------------

    private void attemptConnect() {
        if (probing) {
            return;
        }
        String input = serverInput.getText() == null ? "" : serverInput.getText().toString();
        String origin = ServerUrl.normalizeOrigin(input);
        if (origin == null) {
            connectSpinner.setVisibility(View.GONE);
            connectStatus.setText(R.string.invalid_address);
            serverInput.requestFocus();
            return;
        }
        hideKeyboard();
        serverInput.clearFocus();
        serverInput.setText(origin);
        connectTo(origin);
    }

    private void connectTo(String origin) {
        if (probing || destroyed) {
            return;
        }
        probing = true;
        serverOrigin = origin;
        pageReady = false;
        loadFailed = false;
        prefs.edit().putString(KEY_SERVER, origin).apply();

        setFormEnabled(false);
        setRecentEnabled(false);
        cancelButton.setVisibility(View.GONE);
        menuButton.setVisibility(View.GONE);
        pageProgress.setVisibility(View.GONE);
        connectPanel.setVisibility(View.VISIBLE);
        connectSpinner.setVisibility(View.VISIBLE);
        connectStatus.setText(getString(R.string.connecting_to, ServerUrl.displayHostPort(origin)));
        connectPanel.post(() -> {
            if (connectPanel != null) {
                connectPanel.scrollTo(0, 0);
            }
        });

        ioExecutor.execute(() -> {
            ServerProbe.Result result = ServerProbe.probe(origin);
            if (destroyed) {
                return;
            }
            mainHandler.post(() -> onProbeResult(origin, result));
        });
    }

    private void onProbeResult(String origin, ServerProbe.Result result) {
        if (destroyed || !origin.equals(serverOrigin)) {
            return;
        }
        probing = false;
        if (!result.ok) {
            setFormEnabled(true);
            setRecentEnabled(true);
            connectSpinner.setVisibility(View.GONE);
            connectStatus.setText(result.message);
            cancelButton.setVisibility(pageOrigin != null ? View.VISIBLE : View.GONE);
            return;
        }

        addRecent(origin);
        renderRecents();
        setRecentEnabled(false);
        connectStatus.setText(R.string.connected_loading);

        if (pageOrigin != null && !pageOrigin.equals(origin)) {
            webView.clearHistory();
        }
        webView.setVisibility(View.VISIBLE);
        pageProgress.setProgress(5);
        pageProgress.setVisibility(View.VISIBLE);
        loadFailed = false;
        webView.loadUrl(ServerUrl.baseUrl(origin));
    }

    /** Shows the connect overlay from the menu while a grid is loaded so the user can edit it. */
    private void showServerChooser() {
        if (probing) {
            return;
        }
        connectPanel.setVisibility(View.VISIBLE);
        connectPanel.post(() -> {
            if (connectPanel != null) {
                connectPanel.scrollTo(0, 0);
            }
        });
        pageProgress.setVisibility(View.GONE);
        menuButton.setVisibility(View.GONE);
        connectSpinner.setVisibility(View.GONE);
        connectStatus.setText(pageReady ? getString(R.string.server_change_hint)
                : getString(R.string.connect_prompt));
        serverInput.setText(serverOrigin == null ? "" : serverOrigin);
        setFormEnabled(true);
        setRecentEnabled(true);
        renderRecents();
        cancelButton.setVisibility(pageOrigin != null ? View.VISIBLE : View.GONE);
        serverInput.requestFocus();
        serverInput.postDelayed(() -> {
            if (destroyed || serverInput == null || connectPanel.getVisibility() != View.VISIBLE) {
                return;
            }
            InputMethodManager imm =
                    (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.showSoftInput(serverInput, InputMethodManager.SHOW_IMPLICIT);
            }
        }, 120);
    }

    /**
     * Back/cancel from the chooser or a failed connect: return to the grid page that last loaded
     * successfully, without changing server or reloading.
     */
    private void cancelServerChange() {
        if (probing || pageOrigin == null || webView == null) {
            return;
        }
        hideKeyboard();
        serverOrigin = pageOrigin;
        prefs.edit().putString(KEY_SERVER, serverOrigin).apply();
        pageReady = true;
        serverInput.setText(serverOrigin);
        serverInput.clearFocus();
        connectSpinner.setVisibility(View.GONE);
        connectPanel.setVisibility(View.GONE);
        menuButton.setVisibility(View.VISIBLE);
        webView.setVisibility(View.VISIBLE);
        webView.requestFocus();
    }

    private void showIdleState(String status) {
        probing = false;
        connectPanel.setVisibility(View.VISIBLE);
        connectSpinner.setVisibility(View.GONE);
        pageProgress.setVisibility(View.GONE);
        menuButton.setVisibility(View.GONE);
        cancelButton.setVisibility(View.GONE);
        connectStatus.setText(status);
        setFormEnabled(true);
        setRecentEnabled(true);
    }

    private void showLoadError(String message) {
        probing = false;
        pageReady = false;
        loadFailed = true;
        connectPanel.setVisibility(View.VISIBLE);
        connectPanel.post(() -> {
            if (connectPanel != null) {
                connectPanel.scrollTo(0, 0);
            }
        });
        connectSpinner.setVisibility(View.GONE);
        pageProgress.setVisibility(View.GONE);
        menuButton.setVisibility(View.GONE);
        cancelButton.setVisibility(pageOrigin != null ? View.VISIBLE : View.GONE);
        connectStatus.setText(message);
        if (serverOrigin != null) {
            serverInput.setText(serverOrigin);
        }
        setFormEnabled(true);
        setRecentEnabled(true);
        renderRecents();
    }

    private void setFormEnabled(boolean enabled) {
        serverInput.setEnabled(enabled);
        connectButton.setEnabled(enabled);
        if (enabled) {
            serverInput.setAlpha(1f);
        } else {
            serverInput.setAlpha(0.55f);
        }
    }

    private void setRecentEnabled(boolean enabled) {
        recentBox.setAlpha(enabled ? 1f : 0.55f);
        for (int i = 0; i < recentContainer.getChildCount(); i++) {
            recentContainer.getChildAt(i).setEnabled(enabled);
            recentContainer.getChildAt(i).setClickable(enabled);
        }
    }

    private void hideKeyboard() {
        InputMethodManager imm = (InputMethodManager) getSystemService(Context.INPUT_METHOD_SERVICE);
        if (imm != null && serverInput != null) {
            imm.hideSoftInputFromWindow(serverInput.getWindowToken(), 0);
        }
    }

    // -- recent servers -------------------------------------------------------------------------

    private List<String> loadRecents() {
        List<String> list = new ArrayList<>();
        String raw = prefs.getString(KEY_RECENT, "[]");
        try {
            JSONArray arr = new JSONArray(raw);
            for (int i = 0; i < arr.length(); i++) {
                String value = arr.optString(i, "");
                if (!value.isEmpty() && !list.contains(value)) {
                    list.add(value);
                }
            }
        } catch (JSONException ignored) {
            // corrupt list: start over
        }
        return list;
    }

    private void addRecent(String origin) {
        List<String> list = loadRecents();
        list.remove(origin);
        list.add(0, origin);
        while (list.size() > MAX_RECENT) {
            list.remove(list.size() - 1);
        }
        JSONArray arr = new JSONArray();
        for (String s : list) {
            arr.put(s);
        }
        prefs.edit().putString(KEY_RECENT, arr.toString()).apply();
    }

    private void renderRecents() {
        List<String> list = loadRecents();
        recentContainer.removeAllViews();
        if (list.isEmpty()) {
            recentBox.setVisibility(View.GONE);
            return;
        }
        recentBox.setVisibility(View.VISIBLE);
        float density = getResources().getDisplayMetrics().density;
        int padH = (int) (14 * density);
        int padV = (int) (8 * density);
        for (String origin : list) {
            TextView chip = new TextView(this);
            chip.setText(origin);
            chip.setTextColor(getColor(R.color.cyan));
            chip.setTextSize(12.5f);
            chip.setTypeface(Typeface.MONOSPACE);
            chip.setBackgroundResource(R.drawable.bg_chip);
            chip.setPadding(padH, padV, padH, padV);
            chip.setClickable(true);
            chip.setFocusable(true);
            chip.setOnClickListener(v -> {
                if (probing) {
                    return;
                }
                hideKeyboard();
                serverInput.setText(origin);
                attemptConnect();
            });
            LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
            lp.bottomMargin = (int) (8 * density);
            recentContainer.addView(chip, lp);
        }
    }

    // -- WebView clients ------------------------------------------------------------------------

    private class SpencetronClient extends WebViewClient {

        @Override
        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri uri = request.getUrl();
            String scheme = uri.getScheme() == null ? "" : uri.getScheme().toLowerCase(Locale.ROOT);
            if (scheme.equals("about")) {
                return false;
            }
            if (scheme.equals("http") || scheme.equals("https")) {
                if (ServerUrl.sameOrigin(serverOrigin, uri.toString())) {
                    return false; // grid page, login page, assets, API and VNC WebSocket ticket
                }
                if (request.isForMainFrame()) {
                    openExternal(uri);
                }
                return true; // foreign pages never load inside the app
            }
            if (request.isForMainFrame()) {
                if (scheme.equals("mailto") || scheme.equals("tel")) {
                    openExternal(uri);
                }
                // Everything else (intent:, file:, content:, javascript:, ...) is refused.
            }
            return true;
        }

        @Override
        public void onPageStarted(WebView view, String url, android.graphics.Bitmap favicon) {
            if (ServerUrl.sameOrigin(serverOrigin, url)) {
                loadFailed = false;
                pageProgress.setProgress(5);
                pageProgress.setVisibility(View.VISIBLE);
            }
        }

        @Override
        public void onPageFinished(WebView view, String url) {
            if (!ServerUrl.sameOrigin(serverOrigin, url) || loadFailed) {
                return;
            }
            pageReady = true;
            pageOrigin = serverOrigin;
            connectPanel.setVisibility(View.GONE);
            connectSpinner.setVisibility(View.GONE);
            pageProgress.setVisibility(View.GONE);
            menuButton.setVisibility(View.VISIBLE);
            view.requestFocus();
            injectPageShims();
        }

        @Override
        public void onPageCommitVisible(WebView view, String url) {
            // Apply the phone-width stylesheet as soon as the document commits to avoid a flash
            // of the un-fitted desktop layout; the injection is idempotent.
            if (ServerUrl.sameOrigin(serverOrigin, url)) {
                injectPageShims();
            }
        }

        @Override
        public void onReceivedError(WebView view, WebResourceRequest request,
                                    WebResourceError error) {
            if (!request.isForMainFrame()) {
                return;
            }
            String url = request.getUrl() == null ? null : request.getUrl().toString();
            if (!ServerUrl.sameOrigin(serverOrigin, url)) {
                return;
            }
            String detail = error.getDescription() == null
                    ? "Connection error" : error.getDescription().toString();
            showLoadError(getString(R.string.lost_connection,
                    ServerUrl.displayHostPort(serverOrigin), detail));
        }

        @Override
        public void onReceivedHttpError(WebView view, WebResourceRequest request,
                                        WebResourceResponse errorResponse) {
            if (!request.isForMainFrame() || errorResponse == null
                    || errorResponse.getStatusCode() < 400) {
                return;
            }
            String url = request.getUrl() == null ? null : request.getUrl().toString();
            if (!ServerUrl.sameOrigin(serverOrigin, url)) {
                return;
            }
            String reason = errorResponse.getReasonPhrase() == null
                    ? "" : errorResponse.getReasonPhrase();
            showLoadError(getString(R.string.http_error,
                    errorResponse.getStatusCode(), reason));
        }

        @Override
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            if (destroyed) {
                return true;
            }
            Log.w(TAG, "WebView renderer gone (crashed=" + (detail != null && detail.didCrash()) + ")");
            Toast.makeText(MainActivity.this, R.string.renderer_gone, Toast.LENGTH_SHORT).show();
            ViewGroup parent = (ViewGroup) view.getParent();
            if (parent != null) {
                parent.removeView(view);
            }
            view.destroy();
            webView = null;
            recreate();
            return true;
        }
    }

    private class SpencetronChrome extends WebChromeClient {

        @Override
        public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> callback,
                                         FileChooserParams params) {
            if (filePathCallback != null) {
                filePathCallback.onReceiveValue(null);
                filePathCallback = null;
            }
            filePathCallback = callback;
            Intent intent = buildFileChooserIntent(params);
            try {
                startActivityForResult(Intent.createChooser(intent, getString(R.string.choose_file)),
                        REQ_FILE);
            } catch (ActivityNotFoundException e) {
                filePathCallback = null;
                callback.onReceiveValue(null);
                Toast.makeText(MainActivity.this, R.string.no_file_picker, Toast.LENGTH_SHORT).show();
            }
            return true;
        }

        @Override
        public void onProgressChanged(WebView view, int newProgress) {
            if (pageProgress.getVisibility() == View.VISIBLE) {
                pageProgress.setProgress(newProgress);
                if (newProgress >= 100 && pageReady) {
                    pageProgress.setVisibility(View.GONE);
                }
            }
        }

        @Override
        public void onPermissionRequest(PermissionRequest request) {
            request.deny(); // the grid needs no camera or microphone
        }

        @Override
        public void onGeolocationPermissionsShowPrompt(String origin,
                                                       GeolocationPermissions.Callback callback) {
            callback.invoke(origin, false, false);
        }

        @Override
        public boolean onConsoleMessage(ConsoleMessage message) {
            if ((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0) {
                Log.d(TAG, message.message() + " (line " + message.lineNumber() + ")");
            }
            return true;
        }
    }

    /**
     * The grid's file pickers are plain {@code <input type=file>} elements: image attachments
     * (image/*), brain files (.md/.txt/.zip, where providers often report generic MIME types) and
     * the Files tab upload (any file, several at once). Images-only pickers get the image filter;
     * every other picker opens {@code *}{@code /*} so markdown and zip files are never greyed out.
     */
    private Intent buildFileChooserIntent(WebChromeClient.FileChooserParams params) {
        Intent intent = new Intent(Intent.ACTION_GET_CONTENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        boolean multiple = params != null
                && params.getMode() == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE;
        intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, multiple);
        boolean imagesOnly = false;
        if (params != null && params.getAcceptTypes() != null) {
            boolean any = false;
            boolean allImages = true;
            for (String raw : params.getAcceptTypes()) {
                if (raw == null) {
                    continue;
                }
                for (String part : raw.split(",")) {
                    String token = part.trim().toLowerCase(Locale.ROOT);
                    if (token.isEmpty()) {
                        continue;
                    }
                    any = true;
                    if (!token.startsWith("image/")) {
                        allImages = false;
                    }
                }
            }
            imagesOnly = any && allImages;
        }
        intent.setType(imagesOnly ? "image/*" : "*/*");
        return intent;
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        if (requestCode != REQ_FILE) {
            super.onActivityResult(requestCode, resultCode, data);
            return;
        }
        ValueCallback<Uri[]> callback = filePathCallback;
        filePathCallback = null;
        if (callback == null) {
            return;
        }
        Uri[] result = null;
        if (resultCode == RESULT_OK && data != null) {
            ClipData clip = data.getClipData();
            if (clip != null && clip.getItemCount() > 0) {
                List<Uri> uris = new ArrayList<>();
                for (int i = 0; i < clip.getItemCount(); i++) {
                    Uri uri = clip.getItemAt(i).getUri();
                    if (uri != null) {
                        uris.add(uri);
                    }
                }
                if (!uris.isEmpty()) {
                    result = uris.toArray(new Uri[0]);
                }
            } else if (data.getData() != null) {
                result = new Uri[]{data.getData()};
            }
        }
        callback.onReceiveValue(result);
    }

    /**
     * Injects the phone-width stylesheet and the clipboard shim into the SPENCETRON page. Called
     * from onPageCommitVisible and onPageFinished (both idempotent); only ever runs for the
     * configured server origin.
     *
     * The server sends {@code Content-Security-Policy: default-src 'self'}, which blocks inline
     * <style> elements (verified on the real grid). Constructed stylesheets adopted through
     * {@code document.adoptedStyleSheets} and {@code CSSStyleSheet.insertRule()} are CSSOM
     * operations, are not blocked by CSP, and come after the page's own stylesheets in cascade
     * order. Inline <style> is kept only as a last resort for pages without that CSP.
     */
    private void injectPageShims() {
        if (webView == null || destroyed || serverOrigin == null) {
            return;
        }
        String phone = JSONObject.quote(PHONE_CSS);
        String narrow = JSONObject.quote(NARROW_CSS);
        String js = "(function(){"
                + "var ok=window.__spencetronCssOk;"
                + "var full=" + phone + "+'\\n'+" + narrow + ";"
                + "if(!ok){try{"
                + "if(typeof CSSStyleSheet==='function'&&'adoptedStyleSheets' in document"
                + "&&typeof CSSStyleSheet.prototype.replaceSync==='function'){"
                + "var s=new CSSStyleSheet();s.replaceSync(full);"
                + "document.adoptedStyleSheets=document.adoptedStyleSheets.concat([s]);"
                + "window.__spencetronCssOk=true;}}catch(e){}}"
                + "if(!window.__spencetronCssOk){try{"
                + "var rules=[" + phone + "," + narrow + "];"
                + "for(var i=document.styleSheets.length-1;i>=0&&!window.__spencetronCssOk;i--){"
                + "var ss=document.styleSheets[i];var added=0;"
                + "try{for(var j=0;j<rules.length;j++){ss.insertRule(rules[j],ss.cssRules.length);added++;}"
                + "if(added===rules.length){window.__spencetronCssOk=true;}"
                + "else{for(var k=0;k<added;k++){ss.deleteRule(ss.cssRules.length-1);}}}catch(e2){"
                + "for(var k2=0;k2<added;k2++){try{ss.deleteRule(ss.cssRules.length-1);}catch(e3){}}}}}catch(e){}}"
                + "if(!window.__spencetronCssOk){try{"
                + "if(!document.getElementById('spencetron-android-css')){"
                + "var st=document.createElement('style');st.id='spencetron-android-css';"
                + "st.textContent=full;"
                + "(document.head||document.documentElement).appendChild(st);}}catch(e){}}"
                + "try{"
                + "if(!navigator.clipboard||typeof navigator.clipboard.readText!=='function'){"
                + "Object.defineProperty(navigator,'clipboard',{configurable:true,value:{"
                + "readText:function(){return Promise.resolve(String(SpencetronAndroid.getClipboardText()||''));}"
                + "}});}"
                + "}catch(e){}})();";
        webView.evaluateJavascript(js, null);
    }

    private void openExternal(Uri uri) {
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (ActivityNotFoundException | SecurityException e) {
            Toast.makeText(this, R.string.no_browser, Toast.LENGTH_SHORT).show();
        }
    }

    // -- downloads ------------------------------------------------------------------------------

    private void onDownloadRequested(String url, String userAgent, String contentDisposition,
                                     String mimetype, long contentLength) {
        String scheme = Uri.parse(url).getScheme();
        scheme = scheme == null ? "" : scheme.toLowerCase(Locale.ROOT);
        if (!scheme.equals("http") && !scheme.equals("https")) {
            Toast.makeText(this, R.string.download_unsupported, Toast.LENGTH_SHORT).show();
            return;
        }
        String fileName = URLUtil.guessFileName(url, contentDisposition, mimetype);
        if (fileName == null || fileName.trim().isEmpty()) {
            fileName = fileNameFromQuery(url);
        }
        if (fileName == null || fileName.trim().isEmpty()) {
            fileName = "spencetron-download";
        }
        fileName = fileName.replace('/', '_').replace('\\', '_').trim();
        if (fileName.isEmpty() || fileName.equals(".") || fileName.equals("..")) {
            fileName = "spencetron-download";
        }
        PendingDownload download = new PendingDownload(url, userAgent, fileName, mimetype);
        if (Build.VERSION.SDK_INT < 29
                && checkSelfPermission(android.Manifest.permission.WRITE_EXTERNAL_STORAGE)
                != PackageManager.PERMISSION_GRANTED) {
            pendingDownload = download;
            requestPermissions(new String[]{android.Manifest.permission.WRITE_EXTERNAL_STORAGE},
                    REQ_STORAGE);
            return;
        }
        enqueueDownload(download);
    }

    /** The grid's file URLs are /api/bots/&lt;id&gt;/file?path=/home/.../name; fall back to its basename. */
    private static String fileNameFromQuery(String url) {
        try {
            String path = Uri.parse(url).getQueryParameter("path");
            if (path == null || path.isEmpty()) {
                return null;
            }
            int cut = path.lastIndexOf('/');
            return cut >= 0 ? path.substring(cut + 1) : path;
        } catch (RuntimeException e) {
            return null;
        }
    }

    private void enqueueDownload(PendingDownload download) {
        try {
            DownloadManager dm = (DownloadManager) getSystemService(Context.DOWNLOAD_SERVICE);
            if (dm == null) {
                Toast.makeText(this, R.string.download_failed, Toast.LENGTH_SHORT).show();
                return;
            }
            DownloadManager.Request request = new DownloadManager.Request(Uri.parse(download.url));
            String cookies = CookieManager.getInstance().getCookie(download.url);
            if (cookies != null && !cookies.isEmpty()) {
                request.addRequestHeader("Cookie", cookies);
            }
            if (download.userAgent != null && !download.userAgent.isEmpty()) {
                request.addRequestHeader("User-Agent", download.userAgent);
            }
            if (download.mimeType != null && !download.mimeType.isEmpty()) {
                request.setMimeType(download.mimeType);
            }
            request.setTitle(download.fileName);
            request.setDescription("SPENCETRON");
            request.setNotificationVisibility(
                    DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            request.setAllowedOverMetered(true);
            request.setAllowedOverRoaming(true);
            try {
                request.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS,
                        "Spencetron/" + download.fileName);
            } catch (IllegalStateException e) {
                request.setDestinationInExternalFilesDir(MainActivity.this,
                        Environment.DIRECTORY_DOWNLOADS, download.fileName);
            }
            trackedDownloadId = dm.enqueue(request);
            trackedDownloadName = download.fileName;
            Toast.makeText(this, getString(R.string.download_starting, download.fileName),
                    Toast.LENGTH_SHORT).show();
        } catch (RuntimeException e) {
            Log.w(TAG, "download failed", e);
            Toast.makeText(this, R.string.download_failed, Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_STORAGE) {
            return;
        }
        PendingDownload download = pendingDownload;
        pendingDownload = null;
        if (download != null && grantResults.length > 0
                && grantResults[0] == PackageManager.PERMISSION_GRANTED) {
            enqueueDownload(download);
        } else {
            Toast.makeText(this, R.string.download_permission_needed, Toast.LENGTH_SHORT).show();
        }
    }

    // The three-argument registerReceiver(receiver, filter, flags) overload only exists on API 33+.
    // The SDK_INT guard below uses it there and the classic two-argument call on Android 8-12.
    @SuppressLint("UnspecifiedRegisterReceiverFlag")
    private void registerDownloadReceiver() {
        downloadReceiver = new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                long id = intent.getLongExtra(DownloadManager.EXTRA_DOWNLOAD_ID, -1);
                if (id == -1 || id != trackedDownloadId) {
                    return;
                }
                int status = -1;
                DownloadManager dm =
                        (DownloadManager) context.getSystemService(Context.DOWNLOAD_SERVICE);
                if (dm != null) {
                    Cursor cursor = null;
                    try {
                        cursor = dm.query(new DownloadManager.Query().setFilterById(id));
                        if (cursor != null && cursor.moveToFirst()) {
                            int index = cursor.getColumnIndex(DownloadManager.COLUMN_STATUS);
                            if (index >= 0) {
                                status = cursor.getInt(index);
                            }
                        }
                    } catch (RuntimeException ignored) {
                        // status stays unknown
                    } finally {
                        if (cursor != null) {
                            cursor.close();
                        }
                    }
                }
                if (status == DownloadManager.STATUS_SUCCESSFUL) {
                    Toast.makeText(context, getString(R.string.download_complete,
                            trackedDownloadName == null ? "" : trackedDownloadName),
                            Toast.LENGTH_LONG).show();
                } else if (status == DownloadManager.STATUS_FAILED) {
                    Toast.makeText(context, R.string.download_failed, Toast.LENGTH_LONG).show();
                }
                trackedDownloadId = -1;
                trackedDownloadName = null;
            }
        };
        IntentFilter filter = new IntentFilter(DownloadManager.ACTION_DOWNLOAD_COMPLETE);
        if (Build.VERSION.SDK_INT >= 33) {
            registerReceiver(downloadReceiver, filter, Context.RECEIVER_EXPORTED);
        } else {
            registerReceiver(downloadReceiver, filter);
        }
        receiverRegistered = true;
    }

    // -- clipboard bridge -----------------------------------------------------------------------

    /**
     * Called on the WebView's JavaBridge thread by {@link ClipboardBridge}; the clipboard is read
     * on the main thread, where Android's ClipboardManager expects to be used.
     */
    String readClipboardText() {
        final String[] result = {""};
        final CountDownLatch latch = new CountDownLatch(1);
        runOnUiThread(() -> {
            try {
                ClipboardManager clipboard =
                        (ClipboardManager) getSystemService(Context.CLIPBOARD_SERVICE);
                if (clipboard != null && clipboard.hasPrimaryClip()) {
                    ClipData clip = clipboard.getPrimaryClip();
                    if (clip != null && clip.getItemCount() > 0) {
                        CharSequence text = clip.getItemAt(0).coerceToText(this);
                        if (text != null) {
                            result[0] = text.toString();
                        }
                    }
                }
            } catch (RuntimeException e) {
                // Clipboard not accessible right now: the page's dialog stays empty.
            } finally {
                latch.countDown();
            }
        });
        if (Looper.myLooper() != Looper.getMainLooper()) {
            try {
                latch.await(1500, TimeUnit.MILLISECONDS);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        return result[0];
    }

    // -- menu -----------------------------------------------------------------------------------

    private void showMenu() {
        String[] items = {
                getString(R.string.menu_reload),
                getString(R.string.menu_change_server),
                getString(R.string.menu_open_browser),
                getString(R.string.menu_clear_data),
                getString(R.string.menu_about),
                getString(R.string.menu_exit),
        };
        new AlertDialog.Builder(this)
                .setItems(items, (dialog, which) -> {
                    switch (which) {
                        case 0:
                            reloadPage();
                            break;
                        case 1:
                            showServerChooser();
                            break;
                        case 2:
                            if (serverOrigin != null) {
                                openExternal(Uri.parse(ServerUrl.baseUrl(serverOrigin)));
                            }
                            break;
                        case 3:
                            confirmClearData();
                            break;
                        case 4:
                            showAbout();
                            break;
                        case 5:
                            finish();
                            break;
                        default:
                            break;
                    }
                })
                .show();
    }

    private void reloadPage() {
        if (probing) {
            return;
        }
        if (pageReady && webView != null) {
            loadFailed = false;
            pageProgress.setProgress(5);
            pageProgress.setVisibility(View.VISIBLE);
            webView.reload();
        } else if (serverOrigin != null) {
            connectTo(serverOrigin);
        }
    }

    private void confirmClearData() {
        new AlertDialog.Builder(this)
                .setTitle(R.string.clear_data_title)
                .setMessage(R.string.clear_data_message)
                .setNegativeButton(R.string.cancel, null)
                .setPositiveButton(R.string.clear, (dialog, which) -> clearSiteData())
                .show();
    }

    private void clearSiteData() {
        if (webView == null) {
            return;
        }
        webView.clearCache(true);
        webView.clearHistory();
        webView.clearFormData();
        pageOrigin = null;
        WebStorage.getInstance().deleteAllData();
        CookieManager cookies = CookieManager.getInstance();
        cookies.removeAllCookies(status -> {
            cookies.flush();
            if (!destroyed) {
                mainHandler.post(() -> {
                    if (destroyed) {
                        return;
                    }
                    Toast.makeText(MainActivity.this, R.string.cleared_data, Toast.LENGTH_SHORT).show();
                    if (serverOrigin != null) {
                        connectTo(serverOrigin);
                    }
                });
            }
        });
    }

    private void showAbout() {
        String version;
        try {
            version = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (PackageManager.NameNotFoundException e) {
            version = "1.0";
        }
        if (version == null) {
            version = "1.0";
        }
        new AlertDialog.Builder(this)
                .setTitle(R.string.about_title)
                .setMessage(getString(R.string.about_message, version))
                .setPositiveButton(R.string.ok, null)
                .show();
    }

    // -- lifecycle ------------------------------------------------------------------------------

    @Override
    public void onBackPressed() {
        if (connectPanel.getVisibility() == View.VISIBLE) {
            if (probing) {
                return; // a probe is in flight; ignore back taps while connecting
            }
            if (pageOrigin != null) {
                cancelServerChange();
                return;
            }
            super.onBackPressed();
            return;
        }
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
            return;
        }
        long now = SystemClock.uptimeMillis();
        if (now - lastBackPress < 2000) {
            super.onBackPressed();
            return;
        }
        lastBackPress = now;
        Toast.makeText(this, R.string.press_back_again, Toast.LENGTH_SHORT).show();
    }

    @Override
    protected void onPause() {
        CookieManager.getInstance().flush();
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        if (filePathCallback != null) {
            filePathCallback.onReceiveValue(null);
            filePathCallback = null;
        }
        if (ioExecutor != null) {
            ioExecutor.shutdownNow();
        }
        if (receiverRegistered && downloadReceiver != null) {
            try {
                unregisterReceiver(downloadReceiver);
            } catch (IllegalArgumentException ignored) {
                // already unregistered
            }
            receiverRegistered = false;
        }
        if (webView != null) {
            ViewGroup parent = (ViewGroup) webView.getParent();
            if (parent != null) {
                parent.removeView(webView);
            }
            webView.destroy();
            webView = null;
        }
        super.onDestroy();
    }
}
