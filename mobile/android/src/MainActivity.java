package cn.interviewcopilot.mobile;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.text.InputType;
import android.view.WindowManager;
import android.webkit.*;
import android.widget.EditText;
import android.widget.FrameLayout;
import org.json.JSONObject;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.TimeUnit;
import okhttp3.Call;
import okhttp3.OkHttpClient;

public final class MainActivity extends Activity {
    private static final String ORIGIN = "https://appassets.androidplatform.net/";
    private final OkHttpClient client = new OkHttpClient.Builder()
            .connectTimeout(10, TimeUnit.SECONDS).readTimeout(45, TimeUnit.SECONDS)
            .followRedirects(false).followSslRedirects(false).retryOnConnectionFailure(false).build();
    private WebView view;
    private Vault vault;
    private Listening mic;
    private Call generation;
    private int generationId, micId;
    private boolean visible, permissionPending;
    private String exportText;

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        vault = new Vault(this);
        view = new WebView(this);
        view.setBackgroundColor(0xfff5f7f4);
        WebSettings settings = view.getSettings();
        settings.setAllowContentAccess(false);
        settings.setAllowFileAccess(false);
        settings.setJavaScriptEnabled(true);
        settings.setTextZoom(100);
        view.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onJsConfirm(WebView browser, String url, String message, JsResult result) {
                new AlertDialog.Builder(MainActivity.this).setTitle("面试伴航").setMessage(message)
                        .setPositiveButton("确定", (d, which) -> result.confirm())
                        .setNegativeButton("取消", (d, which) -> result.cancel())
                        .setOnCancelListener(d -> result.cancel()).show();
                return true;
            }
        });
        view.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                return true;
            }
            @Override public WebResourceResponse shouldInterceptRequest(WebView v, WebResourceRequest req) {
                String url = req.getUrl().toString();
                if (url.startsWith(ORIGIN)) {
                    String path = url.substring(ORIGIN.length());
                    String type = null;
                    switch (path) {
                        case "index.html": type = "text/html"; break;
                        case "app.js": type = "application/javascript"; break;
                        case "app.css": type = "text/css"; break;
                        case "flight.svg": type = "image/svg+xml"; break;
                    }
                    if (type != null) try {
                        return new WebResourceResponse(type, "UTF-8", getAssets().open(path));
                    } catch (IOException ignored) {}
                }
                return new WebResourceResponse("text/plain", "UTF-8", null);
            }
        });
        view.addJavascriptInterface(new Bridge(), "Phone");
        FrameLayout container = new FrameLayout(this);
        container.addView(view);
        setContentView(container);
        if (android.os.Build.VERSION.SDK_INT >= 35) {
            container.setOnApplyWindowInsetsListener((v, insets) -> {
                android.graphics.Insets bars = insets.getInsets(android.view.WindowInsets.Type.systemBars()
                        | android.view.WindowInsets.Type.displayCutout() | android.view.WindowInsets.Type.ime());
                v.setPadding(bars.left, bars.top, bars.right, bars.bottom);
                return android.view.WindowInsets.CONSUMED;
            });
        }
        view.loadUrl(ORIGIN + "index.html");
    }

    private void emit(String event, String value) {
        if (!isDestroyed()) view.evaluateJavascript("window.receive && receive(" +
                JSONObject.quote(event) + "," + JSONObject.quote(value) + ")", null);
    }

    private final class Bridge {
        @JavascriptInterface public String state() {
            try { return vault.read("state"); } catch (Exception e) { return "locked"; }
        }
        @JavascriptInterface public boolean store(String json) {
            try { vault.save("state", json); return true; } catch (Exception e) { return false; }
        }
        @JavascriptInterface public boolean configured(String name) {
            return vault.has(name);
        }
        @JavascriptInterface public void editKey(String name) {
            if (name.equals("deep") || name.equals("qwen")) runOnUiThread(() -> keyDialog(name));
        }
        @JavascriptInterface public void ask(String model, String messages) {
            runOnUiThread(() -> {
                cancelAnswer();
                int id = generationId;
                try {
                    String key = vault.read("deep");
                    if (key.isEmpty()) throw new IllegalStateException();
                    generation = Answer.start(client, key, model, messages, (kind, text) ->
                        runOnUiThread(() -> { if (id == generationId) emit(kind, text); }));
                } catch (Exception e) { emit("error", "请检查 DeepSeek 密钥和模型名称。"); }
            });
        }
        @JavascriptInterface public void cancel() { runOnUiThread(MainActivity.this::cancelAnswer); }
        @JavascriptInterface public void listen(boolean on) {
            runOnUiThread(() -> {
                if (!on) { stopMic(); return; }
                if (!visible || mic != null || permissionPending) return;
                if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
                    permissionPending = true;
                    requestPermissions(new String[]{Manifest.permission.RECORD_AUDIO}, 7);
                } else startMic();
            });
        }
        @JavascriptInterface public void copy(String text) {
            runOnUiThread(() -> {
                getSystemService(ClipboardManager.class).setPrimaryClip(ClipData.newPlainText("面试伴航", text));
                emit("notice", "已复制到剪贴板");
            });
        }
        @JavascriptInterface public void exportMarkdown(String text) {
            runOnUiThread(() -> {
                exportText = text;
                choose(new Intent(Intent.ACTION_CREATE_DOCUMENT).setType("text/markdown")
                        .putExtra(Intent.EXTRA_TITLE, "面试复盘.md"), 2);
            });
        }
        @JavascriptInterface public void importResume() {
            runOnUiThread(() -> choose(new Intent(Intent.ACTION_OPEN_DOCUMENT).setType("*/*")
                    .putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"text/*",
                        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}), 1));
        }
    }

    private void choose(Intent intent, int code) {
        try { startActivityForResult(intent.addCategory(Intent.CATEGORY_OPENABLE), code); }
        catch (Exception e) { emit("notice", "未找到系统文件选择器。"); }
    }

    @Override protected void onActivityResult(int code, int result, Intent data) {
        super.onActivityResult(code, result, data);
        String markdown = exportText;
        exportText = null;
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        new Thread(() -> {
            try {
                if (code == 1) {
                    String text;
                    try (InputStream in = getContentResolver().openInputStream(data.getData())) {
                        text = Resume.read(in);
                    }
                    runOnUiThread(() -> emit("resume", text));
                } else if (code == 2) {
                    try (OutputStream out = getContentResolver().openOutputStream(data.getData(), "wt")) {
                        out.write(markdown.getBytes(StandardCharsets.UTF_8));
                    }
                    runOnUiThread(() -> emit("notice", "已导出 Markdown"));
                }
            } catch (Exception e) {
                runOnUiThread(() -> emit("notice", code == 1
                        ? "请使用 5 MB 以内的 UTF-8 文本或 DOCX 文件。" : "导出失败，请重新选择位置。"));
            }
        }, "documents").start();
    }

    private void keyDialog(String name) {
        EditText input = new EditText(this);
        input.setSingleLine();
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        input.setImportantForAutofill(EditText.IMPORTANT_FOR_AUTOFILL_NO);
        input.setHint("粘贴 API Key");
        AlertDialog.Builder builder = new AlertDialog.Builder(this)
                .setTitle(name.equals("deep") ? "DeepSeek" : "百炼 · 北京地域")
                .setView(input).setPositiveButton("保存", null).setNegativeButton("取消", null);
        if (vault.has(name)) builder.setNeutralButton("删除密钥", (dialog, which) -> saveKey(name, ""));
        AlertDialog dialog = builder.create();
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
            String value = input.getText().toString().trim();
            if (!value.matches("[!-~]{1,512}")) { input.setError("请输入有效的 API Key"); return; }
            saveKey(name, value);
            dialog.dismiss();
        });
    }

    private void saveKey(String name, String value) {
        try {
            vault.save(name, value);
            emit("keys", value.isEmpty() ? "密钥已删除" : "密钥已加密保存");
        } catch (Exception e) { emit("notice", "系统密钥库不可用，保存失败。"); }
    }

    @Override public void onRequestPermissionsResult(int code, String[] permissions, int[] results) {
        super.onRequestPermissionsResult(code,permissions,results);
        if (code != 7 || !permissionPending) return;
        permissionPending = false;
        if (visible && results.length > 0 && results[0] == PackageManager.PERMISSION_GRANTED) startMic();
        else emit("stopped", "未获得录音权限，可在系统设置中允许使用麦克风。");
    }

    private void startMic() {
        int id = ++micId;
        try {
            String key = vault.read("qwen");
            if (key.isEmpty()) throw new IllegalStateException();
            mic = new Listening(client, key, (kind, text) -> runOnUiThread(() -> {
                if (id != micId) return;
                if (kind.equals("stopped")) {
                    micId++;
                    mic = null;
                    getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
                }
                emit(kind, text);
            }));
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } catch (Exception e) { emit("stopped", "请重新设置百炼密钥。"); }
    }

    private void stopMic() {
        permissionPending = false;
        if (mic != null) mic.stop("");
        else emit("stopped", "");
    }

    private void cancelAnswer() {
        generationId++;
        if (generation != null) generation.cancel();
        generation = null;
    }

    @Override protected void onStart() { super.onStart(); visible = true; }
    @Override protected void onStop() {
        visible = false;
        if (mic != null || permissionPending) stopMic();
        super.onStop();
    }
    @Override protected void onDestroy() {
        cancelAnswer();
        stopMic();
        view.destroy();
        super.onDestroy();
    }
    @Override public void onBackPressed() {
        view.evaluateJavascript("window.goBack && goBack()", result -> {
            if (!"true".equals(result)) moveTaskToBack(true);
        });
    }
}
