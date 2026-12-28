package io.github.j0e9.agentbridge;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.net.http.SslCertificate;
import android.net.http.SslError;
import android.os.Build;
import android.os.Bundle;
import android.provider.DocumentsContract;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.SslErrorHandler;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import com.google.zxing.integration.android.IntentIntegrator;
import com.google.zxing.integration.android.IntentResult;

import java.io.ByteArrayInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.FilterOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.security.cert.CertificateException;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;

/** Connects to Agent Bridge on the computer and shows its page. */
public class MainActivity extends Activity {
    private static final String SCHEME = "agentbridge";
    private static final int FILES = 7, SAVE = 8;

    private Computer computer;
    private FrameLayout root;
    private WebView web;          // null unless the chat is on screen
    private String address = "";  // the computer's address the chat uses
    private int attempt = 0;      // answers of older attempts are ignored
    private boolean away = false, inFront = false;
    private boolean getting = false; // an app to install is on its way
    private String saving;  // the file on the computer the user is choosing a place for
    private ValueCallback<Uri[]> chosen;  // waits for the files the user is choosing

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        computer = new Computer(this);
        root = new FrameLayout(this);
        root.setBackgroundColor(getColor(R.color.panel));
        setContentView(root);
        fitBars();
        if (!fromLink(getIntent())) {
            if (computer.paired()) connect(); else showPairing("", "", "");
        }
    }

    /** Keeps the page clear of the status bar, the navigation bar and the keyboard. */
    private void fitBars() {
        if (Build.VERSION.SDK_INT < 30) return; // older versions do this themselves
        getWindow().setDecorFitsSystemWindows(false);
        root.setOnApplyWindowInsetsListener((v, insets) -> {
            android.graphics.Insets i = insets.getInsets(WindowInsets.Type.systemBars()
                    | WindowInsets.Type.displayCutout() | WindowInsets.Type.ime());
            v.setPadding(i.left, i.top, i.right, i.bottom);
            return WindowInsets.CONSUMED;
        });
        boolean light = Color.luminance(getColor(R.color.panel)) > 0.5;
        int both = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
        root.post(() -> {
            WindowInsetsController c = root.getWindowInsetsController();
            if (c != null) c.setSystemBarsAppearance(light ? both : 0, both);
        });
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        fromLink(intent);
    }

    /** A scanned code only fills in the form: a web page could open such a link too. */
    private boolean fromLink(Intent intent) {
        Uri link = intent.getData();
        if (link == null || (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return false;
        return fill(link.toString(), computer.paired()
                ? "This phone is already connected. Tap Connect to use this computer instead." : "Tap Connect to continue.");
    }

    private boolean fill(String text, String message) {
        Uri link = Uri.parse(text);
        if (!SCHEME.equals(link.getScheme()) || !"pair".equals(link.getHost()) || link.isOpaque()) return false;
        String a = link.getQueryParameter("a"), c = link.getQueryParameter("c");
        showPairing(a == null ? "" : a, c == null ? "" : c, message, R.color.muted);
        return true;
    }

    // ---- Connecting

    private void pair(String addresses, String code) {
        int mine = ++attempt;
        showMessage("Connecting...", null);
        String phone = Build.MODEL.startsWith(Build.MANUFACTURER) ? Build.MODEL : Build.MANUFACTURER + " " + Build.MODEL;
        new Thread(() -> {
            try {
                String found = computer.pair(addresses, code, phone);
                runOnUiThread(() -> { if (mine == attempt) showChat(found); });
            } catch (IOException e) {
                runOnUiThread(() -> { if (mine == attempt) showPairing(addresses, code, e.getMessage()); });
            }
        }).start();
    }

    private void connect() {
        int mine = ++attempt;
        if (web == null) showMessage("Connecting to your computer...", null);
        new Thread(() -> {
            try {
                String found = computer.find();
                runOnUiThread(() -> {
                    if (mine == attempt && !(web != null && found.equals(address))) showChat(found);
                });
            } catch (Computer.NotPaired e) {
                runOnUiThread(() -> {
                    if (mine != attempt) return;
                    String last = computer.addresses();
                    computer.forget();
                    showPairing(last, "", e.getMessage());
                });
            } catch (IOException e) {
                runOnUiThread(() -> { if (mine == attempt) showMessage(null, e.getMessage()); });
            }
        }).start();
    }

    @Override
    protected void onStop() {
        super.onStop();
        inFront = false;
        away = chosen == null && saving == null; // choosing files covers this screen for a moment
        if (web != null) web.onPause();
    }

    @Override
    protected void onStart() {
        super.onStart();
        inFront = true;
        if (web != null) web.onResume();
        if (away && web != null) connect(); // the phone or the computer may have changed networks
        away = false;
    }

    // ---- The chat

    private void showChat(String at) {
        address = at;
        String url = "https://" + at + "/", pin = computer.fingerprint();
        CookieManager cookies = CookieManager.getInstance();
        cookies.removeAllCookies(null);
        web = new WebView(this);
        web.setBackgroundColor(getColor(R.color.bg));
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true); // remembers the last opened project
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        s.setUserAgentString(s.getUserAgentString() + " AgentBridge/3"); // tells the page: 1 can attach files, 2 save them, 3 install apps
        web.setWebChromeClient(new WebChromeClient() { // also shows the page's confirm and prompt boxes
            @Override public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> answer, FileChooserParams wanted) {
                give(null);
                chosen = answer;
                Intent pick = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("*/*").putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try { startActivityForResult(pick, FILES); } catch (ActivityNotFoundException e) { give(null); }
                return true;
            }
        });
        web.setDownloadListener((from, agent, disposition, type, size) -> {
            Uri file = Uri.parse(from);
            String path = file.getEncodedPath();
            if (!at.equals(file.getEncodedAuthority()) || path == null || !path.startsWith("/api/projects/")) return;
            if (file.getQueryParameterNames().contains("install")) { install(path + "?save", file.getLastPathSegment(), size); return; }
            saving = path + "?save";
            try {
                startActivityForResult(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType(type == null || type.isEmpty() ? "application/octet-stream" : type)
                        .putExtra(Intent.EXTRA_TITLE, file.getLastPathSegment()), SAVE);
            } catch (ActivityNotFoundException e) {
                saving = null;
                Toast.makeText(this, "This phone has no app to save files with.", Toast.LENGTH_LONG).show();
            }
        });
        web.setWebViewClient(new WebViewClient() {
            @Override public void onReceivedSslError(WebView v, SslErrorHandler handler, SslError error) {
                // The computer made its own certificate, so Android can't vouch for it. We can: it must be the paired one.
                if (Computer.same(pin, fingerprint(error.getCertificate()))) handler.proceed(); else handler.cancel();
            }
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                Uri to = request.getUrl();
                if (SCHEME.equals(to.getScheme())) { // the page lost the computer
                    if (v == web) { closeChat(); connect(); }
                } else if (at.equals(to.getAuthority())) {
                    return false;
                } else if (request.hasGesture() && ("https".equals(to.getScheme()) || "http".equals(to.getScheme()))) {
                    try { startActivity(new Intent(Intent.ACTION_VIEW, to)); } catch (ActivityNotFoundException ignored) { }
                }
                return true;
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame() && v == web) { closeChat(); showMessage(null, "Can't reach your computer."); }
            }
            @Override public void onReceivedHttpError(WebView v, WebResourceRequest request, WebResourceResponse r) {
                if (request.isForMainFrame() && v == web) { closeChat(); connect(); }
            }
            @Override public boolean onRenderProcessGone(WebView v, RenderProcessGoneDetail detail) {
                if (v == web) { closeChat(); connect(); }
                return true;
            }
        });
        show(web);
        cookies.setCookie(url, Computer.COOKIE + "=" + computer.token() + "; Path=/; Secure; HttpOnly; SameSite=Strict",
                ok -> { if (web != null) web.loadUrl(url); });
    }

    /** Hands the chosen files to the page; null when nothing was chosen. */
    private void give(Uri[] files) {
        ValueCallback<Uri[]> to = chosen;
        chosen = null;
        if (to != null) to.onReceiveValue(files);
    }

    /** Copies a file from the computer to the place the user chose. */
    private void save(String path, Uri to) {
        String from = address;
        Toast.makeText(this, "Saving...", Toast.LENGTH_SHORT).show();
        new Thread(() -> {
            String problem = null;
            try (OutputStream out = getContentResolver().openOutputStream(to)) {
                if (out == null) throw new IOException("This place can't be written to.");
                computer.download(from, path, out);
            } catch (IOException | RuntimeException e) {
                problem = e.getMessage() == null ? "The connection was lost." : e.getMessage();
            }
            if (problem != null) { // don't leave half a file behind
                try { DocumentsContract.deleteDocument(getContentResolver(), to); } catch (IOException | RuntimeException ignored) { }
            }
            String failed = problem;
            runOnUiThread(() -> saved(to, failed));
        }).start();
    }

    private void saved(Uri file, String problem) {
        if (isFinishing() || isDestroyed()) return;
        AlertDialog.Builder box = new AlertDialog.Builder(this).setNegativeButton("Close", null);
        if (problem != null) { box.setTitle("Couldn't save the file").setMessage(problem).show(); return; }
        box.setTitle("Saved").setPositiveButton("Open", (d, w) -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW).setDataAndType(file, getContentResolver().getType(file))
                        .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
            } catch (ActivityNotFoundException e) {
                Toast.makeText(this, "This phone has no app to open this file.", Toast.LENGTH_LONG).show();
            }
        }).show();
    }

    /** Gets an app the AIs built and hands it to Android, which asks the user before it installs anything. */
    private void install(String path, String name, long size) {
        if (getting) return;
        getting = true;
        String from = address;
        AtomicBoolean stop = new AtomicBoolean();
        AlertDialog box = new AlertDialog.Builder(this).setTitle("Getting " + name).setMessage("Starting...")
                .setCancelable(false).setNegativeButton("Cancel", (d, w) -> stop.set(true)).show();
        box.getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        File app = new File(getCacheDir(), "apps/app.apk"); // one at a time, so old ones don't fill the phone
        new Thread(() -> {
            String problem = null;
            app.getParentFile().mkdirs();
            try (OutputStream out = new FilterOutputStream(new FileOutputStream(app)) {
                private long done, told;
                @Override public void write(byte[] b, int at, int n) throws IOException {
                    if (stop.get()) throw new IOException("Cancelled.");
                    out.write(b, at, n);
                    done += n;
                    if (done - told < 300_000) return;
                    told = done;
                    String now = size > 0 ? done * 100 / size + "% of " + mb(size) : mb(done);
                    runOnUiThread(() -> box.setMessage(now));
                }
            }) {
                computer.download(from, path, out);
            } catch (IOException | RuntimeException e) {
                problem = e.getMessage() == null ? "The connection was lost." : e.getMessage();
            }
            if (problem == null && getPackageManager().getPackageArchiveInfo(app.getPath(), 0) == null)
                problem = "Android can't read this app. It may be damaged, or made for a newer Android.";
            if (problem != null) app.delete();
            String failed = problem;
            runOnUiThread(() -> {
                getting = false;
                if (isFinishing() || isDestroyed()) return;
                box.dismiss();
                if (stop.get()) app.delete();
                else if (failed != null) new AlertDialog.Builder(this).setTitle("Couldn't get the app").setMessage(failed)
                        .setNegativeButton("Close", null).show();
                else if (inFront) openInstaller(app);
                else new AlertDialog.Builder(this).setTitle(name + " is ready") // Android lets only the app in front open a screen
                        .setNegativeButton("Close", null).setPositiveButton("Install", (d, w) -> openInstaller(app)).show();
            });
        }).start();
    }

    private void openInstaller(File app) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW)
                    .setDataAndType(FileProvider.getUriForFile(this, getPackageName() + ".apps", app), "application/vnd.android.package-archive")
                    .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION));
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "This phone doesn't allow installing apps.", Toast.LENGTH_LONG).show();
        }
    }

    private static String mb(long bytes) { return String.format(Locale.ROOT, "%.1f MB", bytes / 1048576.0); }

    private static Uri[] filesIn(Intent data) {
        if (data == null) return null;
        ClipData many = data.getClipData();
        if (many == null) return data.getData() == null ? null : new Uri[]{data.getData()};
        Uri[] files = new Uri[many.getItemCount()];
        for (int i = 0; i < files.length; i++) files[i] = many.getItemAt(i).getUri();
        return files;
    }

    private void closeChat() {
        give(null);
        WebView old = web;
        web = null;
        root.removeAllViews();
        if (old != null) old.post(old::destroy);
    }

    private static String fingerprint(SslCertificate certificate) {
        byte[] der = SslCertificate.saveState(certificate).getByteArray("x509-certificate");
        if (der == null) return "";
        try {
            return Computer.fingerprintOf((X509Certificate) CertificateFactory.getInstance("X.509")
                    .generateCertificate(new ByteArrayInputStream(der)));
        } catch (CertificateException e) {
            return "";
        }
    }

    @Override
    @SuppressWarnings("deprecation") // the replacement needs Android 13
    public void onBackPressed() {
        if (web == null) { super.onBackPressed(); return; }
        web.evaluateJavascript("window.closeMenu ? closeMenu() : false", closed -> {
            if (!"true".equals(closed)) moveTaskToBack(true);
        });
    }

    // ---- The other screens

    private void showPairing(String addresses, String code, String problem) {
        showPairing(addresses, code, problem, R.color.error);
    }

    private void showPairing(String addresses, String code, String message, int color) {
        attempt++;
        LinearLayout page = page();
        page.addView(text("Connect to your computer", 22, R.color.text, true));
        page.addView(text("1. Open Agent Bridge on your computer.\n2. Under Phone, click Connect a phone.\n"
                + "3. Scan the code it shows.", 15, R.color.muted, false));
        page.addView(button("Scan the code", true, v -> new IntentIntegrator(this)
                .setDesiredBarcodeFormats(IntentIntegrator.QR_CODE).setBeepEnabled(false).setOrientationLocked(false)
                .setPrompt("Point at the code on your computer").initiateScan()));
        page.addView(text("Or type it in", 13, R.color.muted, false));
        EditText where = field("Address, e.g. 192.168.1.20", addresses,
                InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        EditText what = field("Code", code, InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
        page.addView(where);
        page.addView(what);
        page.addView(button("Connect", false, v -> {
            getSystemService(InputMethodManager.class).hideSoftInputFromWindow(v.getWindowToken(), 0);
            pair(where.getText().toString(), what.getText().toString());
        }));
        if (message != null && !message.isEmpty()) page.addView(text(message, 14, color, false));
    }

    /** Shows progress, or a problem with ways out. */
    private void showMessage(String progress, String problem) {
        LinearLayout page = page();
        page.addView(text(problem == null ? progress : problem, 16, R.color.text, false));
        if (problem == null) return;
        page.addView(button("Try again", true, v -> connect()));
        page.addView(button("Change address", false, v -> {
            EditText where = field("Address, e.g. 192.168.1.20", computer.addresses(),
                    InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
            new AlertDialog.Builder(this).setTitle("Computer's address").setView(where)
                    .setNegativeButton("Cancel", null)
                    .setPositiveButton("Connect", (d, w) -> {
                        computer.setAddresses(where.getText().toString());
                        connect();
                    }).show();
        }));
        page.addView(button("Connect to another computer", false, v -> showPairing("", "", "")));
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        if (request == FILES) { give(result == RESULT_OK ? filesIn(data) : null); return; }
        if (request == SAVE) {
            String path = saving;
            saving = null;
            if (result == RESULT_OK && path != null && data != null && data.getData() != null) save(path, data.getData());
            return;
        }
        IntentResult scan = IntentIntegrator.parseActivityResult(request, result, data);
        if (scan == null) { super.onActivityResult(request, result, data); return; }
        if (scan.getContents() == null) return; // cancelled
        Uri link = Uri.parse(scan.getContents());
        if (fill(scan.getContents(), "")) pair(link.getQueryParameter("a") + "", link.getQueryParameter("c") + "");
        else showPairing("", "", "That code isn't from Agent Bridge.");
    }

    // ---- Building the screens

    private void show(View view) {
        root.removeAllViews();
        root.addView(view, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
    }

    private LinearLayout page() {
        if (web != null) closeChat();
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setGravity(Gravity.CENTER_VERTICAL);
        page.setPadding(dp(24), dp(24), dp(24), dp(24));
        ImageView logo = new ImageView(this);
        logo.setImageResource(R.mipmap.ic_launcher);
        page.addView(logo, new LinearLayout.LayoutParams(dp(72), dp(72)));
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(getColor(R.color.bg));
        scroll.addView(page);
        show(scroll);
        return page;
    }

    private TextView text(String text, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setText(text);
        t.setTextSize(size);
        t.setTextColor(getColor(color));
        t.setLineSpacing(0, 1.25f);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        return spaced(t);
    }

    private Button button(String text, boolean main, View.OnClickListener click) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setTextSize(16);
        b.setMinHeight(dp(52));
        b.setStateListAnimator(null);
        b.setTextColor(getColor(main ? R.color.bg : R.color.text));
        b.setBackground(box(main ? R.color.text : R.color.panel));
        b.setOnClickListener(click);
        return spaced(b);
    }

    private EditText field(String hint, String value, int type) {
        EditText e = new EditText(this);
        e.setHint(hint);
        e.setInputType(type);
        e.setText(value);
        e.setTextColor(getColor(R.color.text));
        e.setHintTextColor(getColor(R.color.muted));
        e.setPadding(dp(14), dp(14), dp(14), dp(14));
        e.setBackground(box(R.color.panel));
        return spaced(e);
    }

    private GradientDrawable box(int color) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(getColor(color));
        d.setCornerRadius(dp(10));
        d.setStroke(dp(1), getColor(R.color.line));
        return d;
    }

    private <T extends View> T spaced(T view) {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        p.topMargin = dp(14);
        view.setLayoutParams(p);
        return view;
    }

    private int dp(int n) { return Math.round(n * getResources().getDisplayMetrics().density); }
}
