package dev.androidfleet.console;

import android.Manifest;
import android.app.Activity;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.ComponentName;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.Context;
import android.content.pm.PackageManager;
import android.content.res.ColorStateList;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.view.Gravity;
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputType;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity {
    private static final int BG = Color.rgb(8, 13, 24);
    private static final int CARD = Color.rgb(17, 26, 42);
    private static final int FIELD = Color.rgb(11, 19, 33);
    private static final int ACCENT = Color.rgb(96, 165, 250);
    private static final int TEXT = Color.rgb(241, 245, 249);
    private static final int MUTED = Color.rgb(148, 163, 184);
    private static final String PERMISSION = "com.termux.permission.RUN_COMMAND";
    private static final String SETUP = "pkg update && pkg install python ffmpeg poppler tesseract tesseract-data-eng tesseract-data-chi_sim -y\nmkdir -p ~/.termux\ngrep -q '^allow-external-apps=true$' ~/.termux/termux.properties 2>/dev/null || printf '\\nallow-external-apps=true\\n' >> ~/.termux/termux.properties\ntermux-reload-settings\n";
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private EditText server, token, name, modelUrl, model, key;
    private NsdManager nsd;
    private NsdManager.DiscoveryListener discovery;
    private TextView status;
    private SharedPreferences prefs;
    private String deviceId;
    private boolean checking = false;
    private volatile boolean mdnsScanning = false;
    private long lastAutoDiscoveryAt;
    private final Runnable refresh = new Runnable() {
        @Override public void run() { checkStatus(); handler.postDelayed(this, 10000); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        prefs = getSharedPreferences("fleet", MODE_PRIVATE);
        deviceId = prefs.getString("id", UUID.randomUUID().toString());
        prefs.edit().putString("id", deviceId).apply();
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setClipToPadding(false);
        scroll.setBackgroundColor(BG);
        FrameLayout page = new FrameLayout(this);
        scroll.addView(page, new ScrollView.LayoutParams(-1, -2));
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(0, dp(24), 0, dp(36));
        int contentWidth = Math.min(dp(720), getResources().getDisplayMetrics().widthPixels - dp(36));
        FrameLayout.LayoutParams bodyParams = new FrameLayout.LayoutParams(contentWidth, -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL);
        page.addView(body, bodyParams);

        LinearLayout hero = card(body, true);
        TextView eyebrow = text(hero, "POCKETFLEET  /  MOBILE WORKERS", 11, ACCENT);
        eyebrow.setTypeface(null, Typeface.BOLD);
        TextView title = text(hero, "PocketFleet", 31, TEXT);
        title.setTypeface(null, Typeface.BOLD);
        text(hero, "把闲置手机变成你的 Python 工作节点", 15, Color.rgb(194, 205, 221));
        LinearLayout statusPill = new LinearLayout(this);
        statusPill.setGravity(Gravity.CENTER_VERTICAL);
        statusPill.setPadding(dp(12), dp(5), dp(14), dp(5));
        statusPill.setBackground(rounded(Color.rgb(22, 38, 58), 99, 0, 0));
        TextView dot = inlineText(statusPill, "●", 10, ACCENT);
        dot.setPadding(0, 0, dp(8), 0);
        status = inlineText(statusPill, "尚未检查连接", 13, Color.rgb(191, 219, 254));
        status.setPadding(0, dp(1), 0, dp(1));
        LinearLayout.LayoutParams pillParams = new LinearLayout.LayoutParams(-2, -2);
        pillParams.topMargin = dp(18);
        hero.addView(statusPill, pillParams);

        LinearLayout connection = card(body, false);
        section(connection, "01", "连接电脑", "同一局域网下自动查找，或填写电脑的 mDNS 地址。", true);
        server = field(connection, "电脑地址", "自动发现后会填入，例如 http://192.168.x.x:8765", "server", false);
        button(connection, "搜索电脑 · mDNS", true, false, v -> discoverComputer());
        token = field(connection, "配对令牌 · 可选", "电脑开启无令牌连接时留空", "token", true);
        name = field(connection, "设备名称", "方便在电脑列表中识别这台设备", "name", false);
        if (name.getText().length() == 0) name.setText(android.os.Build.MODEL);
        TextView id = text(connection, "设备 ID  ·  " + deviceId, 11, MUTED);
        id.setPadding(0, dp(8), 0, 0);
        button(connection, "保存并检查连接", false, false, v -> { if (save()) checkStatus(); });

        LinearLayout setup = card(body, false);
        section(setup, "02", "准备运行环境", "首次使用需要安装并初始化 Termux。", false);
        text(setup, "复制准备命令，在 Termux 中粘贴运行。完成后回来授权并启动节点。", 13, Color.rgb(194, 205, 221));
        button(setup, "复制 Termux 准备命令", true, false, v -> {
            ((ClipboardManager)getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("Termux setup", SETUP));
            status.setText("已复制。请打开 Termux，长按粘贴执行，等待安装完成。");
        });
        LinearLayout setupActions = new LinearLayout(this);
        setupActions.setOrientation(LinearLayout.HORIZONTAL);
        button(setupActions, "打开 Termux", false, false, v -> {
            Intent launch = getPackageManager().getLaunchIntentForPackage("com.termux");
            if (launch == null) status.setText("请先安装 Termux，详见项目 README。");
            else startActivity(launch);
        });
        button(setupActions, "授权执行", false, false, v -> requestPermissions(new String[]{PERMISSION}, 1));
        setup.addView(setupActions, new LinearLayout.LayoutParams(-1, -2));

        LinearLayout agent = card(body, false);
        section(agent, "03", "Agent 模型", "可选配置。普通文件整理和媒体任务无需填写。", false);
        text(agent, "使用支持工具调用的 Chat Completions 接口。Agent 任务文档会发送到你配置的模型服务。", 13, Color.rgb(194, 205, 221));
        modelUrl = field(agent, "API 基础地址", "例如 https://api.openai.com/v1", "modelUrl", false);
        model = field(agent, "模型名称", "填写服务商提供的模型 ID", "model", false);
        key = field(agent, "API Key", "仅保存在手机私有目录", "key", true);

        LinearLayout actions = card(body, false);
        text(actions, "节点控制", 16, TEXT).setTypeface(null, Typeface.BOLD);
        LinearLayout workerActions = new LinearLayout(this);
        workerActions.setOrientation(LinearLayout.HORIZONTAL);
        button(workerActions, "启动节点", true, false, v -> startWorker());
        button(workerActions, "停止", false, true, v -> stopWorker());
        actions.addView(workerActions, new LinearLayout.LayoutParams(-1, -2));
        text(actions, "状态约每 10 秒刷新。请允许 Termux 后台运行并关闭电池优化。修改配置后先停止，再重新启动。", 12, MUTED);
        TextView privacy = text(body, "仅在可信局域网或 USB 隧道使用 HTTP。每台手机同时执行 1 个任务，结果由电脑端下载。", 11, MUTED);
        privacy.setGravity(Gravity.CENTER);
        privacy.setPadding(dp(12), dp(4), dp(12), dp(4));
        setContentView(scroll);
        // Keep controls clear of status/navigation bars on Android 15+.
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        if (value(server).isEmpty()) handler.postDelayed(this::discoverComputer, 300);
    }

    private int dp(float value) { return (int)(value * getResources().getDisplayMetrics().density + 0.5f); }
    private GradientDrawable rounded(int color, int radius, int strokeColor, int strokeWidth) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(radius));
        if (strokeWidth > 0) shape.setStroke(dp(strokeWidth), strokeColor);
        return shape;
    }
    private LinearLayout card(LinearLayout parent, boolean hero) {
        LinearLayout view = new LinearLayout(this);
        view.setOrientation(LinearLayout.VERTICAL);
        view.setPadding(dp(20), dp(18), dp(20), dp(18));
        if (hero) {
            GradientDrawable gradient = new GradientDrawable(GradientDrawable.Orientation.TL_BR,
                    new int[]{Color.rgb(20, 43, 72), Color.rgb(17, 26, 42)});
            gradient.setCornerRadius(dp(24));
            gradient.setStroke(dp(1), Color.rgb(37, 62, 92));
            view.setBackground(gradient);
        } else {
            view.setBackground(rounded(CARD, 20, Color.rgb(31, 43, 62), 1));
        }
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.bottomMargin = dp(14);
        parent.addView(view, params);
        return view;
    }
    private void section(LinearLayout parent, String number, String title, String description, boolean firstFieldSoon) {
        LinearLayout heading = new LinearLayout(this);
        heading.setGravity(Gravity.CENTER_VERTICAL);
        TextView badge = new TextView(this);
        badge.setText(number);
        badge.setTextSize(11);
        badge.setTextColor(ACCENT);
        badge.setIncludeFontPadding(false);
        badge.setTypeface(null, Typeface.BOLD);
        badge.setGravity(Gravity.CENTER);
        badge.setBackground(rounded(Color.rgb(27, 49, 75), 9, 0, 0));
        badge.setPadding(dp(8), dp(5), dp(8), dp(5));
        LinearLayout copy = new LinearLayout(this);
        copy.setOrientation(LinearLayout.VERTICAL);
        copy.setPadding(dp(12), 0, 0, 0);
        TextView headingText = text(copy, title, 17, TEXT);
        headingText.setTypeface(null, Typeface.BOLD);
        TextView sub = text(copy, description, 12, MUTED);
        sub.setPadding(0, dp(2), 0, 0);
        heading.addView(badge, new LinearLayout.LayoutParams(-2, -2));
        heading.addView(copy, new LinearLayout.LayoutParams(0, -2, 1));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.bottomMargin = dp(firstFieldSoon ? 14 : 10);
        parent.addView(heading, params);
    }
    private TextView text(LinearLayout body, String value, int size, int color) {
        TextView view = new TextView(this);
        view.setText(value); view.setTextSize(size); view.setTextColor(color);
        view.setIncludeFontPadding(false);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.bottomMargin = dp(5);
        body.addView(view, params);
        return view;
    }
    private TextView inlineText(LinearLayout body, String value, int size, int color) {
        TextView view = new TextView(this);
        view.setText(value); view.setTextSize(size); view.setTextColor(color);
        view.setIncludeFontPadding(false);
        body.addView(view, new LinearLayout.LayoutParams(-2, -2));
        return view;
    }
    private EditText field(LinearLayout body, String label, String hint, String pref, boolean secret) {
        TextView labelView = text(body, label, 12, Color.rgb(203, 213, 225));
        labelView.setTypeface(null, Typeface.BOLD);
        labelView.setPadding(dp(2), dp(7), 0, dp(3));
        EditText view = new EditText(this);
        view.setHint(hint); view.setTextSize(14); view.setSingleLine(true);
        view.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_PASSWORD : InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD));
        view.setText(prefs.getString(pref, ""));
        view.setTextColor(TEXT); view.setHintTextColor(Color.rgb(104, 120, 141));
        view.setPadding(dp(14), 0, dp(14), 0);
        view.setBackground(rounded(FIELD, 12, Color.rgb(43, 58, 80), 1));
        view.setMinHeight(dp(52));
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(-1, -2);
        params.bottomMargin = dp(6);
        body.addView(view, params);
        return view;
    }
    private void button(LinearLayout body, String label, boolean primary, boolean danger, View.OnClickListener listener) {
        Button view = new Button(this);
        view.setText(label);
        view.setAllCaps(false);
        view.setTextSize(14);
        view.setTypeface(null, Typeface.BOLD);
        view.setTextColor(danger ? Color.rgb(252, 165, 165) : (primary ? Color.rgb(7, 17, 31) : TEXT));
        view.setMinHeight(dp(50));
        view.setPadding(dp(14), 0, dp(14), 0);
        GradientDrawable shape = rounded(primary ? ACCENT : (danger ? Color.rgb(45, 26, 34) : Color.rgb(25, 37, 55)),
                14, primary ? 0 : (danger ? Color.rgb(115, 53, 62) : Color.rgb(48, 66, 91)), primary ? 0 : 1);
        view.setBackground(new RippleDrawable(ColorStateList.valueOf(Color.rgb(122, 177, 235)), shape, null));
        view.setElevation(0);
        view.setOnClickListener(listener);
        boolean horizontal = body.getOrientation() == LinearLayout.HORIZONTAL;
        LinearLayout.LayoutParams params = horizontal
                ? new LinearLayout.LayoutParams(0, -2, 1)
                : new LinearLayout.LayoutParams(-1, -2);
        if (horizontal) params.setMargins(dp(4), dp(5), dp(4), dp(5));
        else { params.topMargin = dp(8); params.bottomMargin = dp(4); }
        body.addView(view, params);
    }
    private String value(EditText field) { return field.getText().toString().trim(); }
    private boolean save() {
        try {
            URL url = new URL(value(server));
            if (!(url.getProtocol().equals("http") || url.getProtocol().equals("https")) || url.getHost().isEmpty() || !url.getPath().isEmpty() || url.getUserInfo() != null || url.getQuery() != null)
                throw new Exception();
        } catch (Exception e) { status.setText("请填写有效电脑地址（例如 http://my-pc.local:8765，不带末尾斜杠）。"); return false; }
        prefs.edit().putString("server", value(server)).putString("token", value(token))
                .putString("name", value(name)).putString("modelUrl", value(modelUrl))
                .putString("model", value(model)).putString("key", value(key)).apply();
        return true;
    }
    private void discoverComputer() {
        if (mdnsScanning) { status.setText("正在通过 mDNS 查找电脑，请稍候…"); return; }
        nsd = (NsdManager)getSystemService(Context.NSD_SERVICE);
        mdnsScanning = true;
        discovery = new NsdManager.DiscoveryListener() {
            @Override public void onDiscoveryStarted(String type) { handler.post(() -> status.setText("正在通过 mDNS 查找 PocketFleet 电脑服务…")); }
            @Override public void onServiceFound(NsdServiceInfo service) {
                if (service.getServiceType() == null || !service.getServiceType().toLowerCase().startsWith("_pocketfleet._tcp")) return;
                nsd.resolveService(service, new NsdManager.ResolveListener() {
                    @Override public void onResolveFailed(NsdServiceInfo item, int error) { }
                    @Override public void onServiceResolved(NsdServiceInfo item) {
                        String host = item.getHost() == null ? "" : item.getHost().getHostAddress();
                        String address = host.contains(":") ? "http://[" + host + "]:" + item.getPort() : "http://" + host + ":" + item.getPort();
                        handler.post(() -> {
                            if (server != null && !isDestroyed()) { server.setText(address); status.setText("已通过 mDNS 找到电脑：" + address + (value(token).isEmpty() ? "\n如果电脑启用了令牌认证，请填写配对令牌。" : "")); }
                            stopDiscovery();
                        });
                    }
                });
            }
            @Override public void onServiceLost(NsdServiceInfo service) { }
            @Override public void onDiscoveryStopped(String type) { }
            @Override public void onStartDiscoveryFailed(String type, int error) { stopDiscovery(); handler.post(() -> status.setText("mDNS 查找失败，请确认电脑管理端已启动且两台设备处于同一局域网。")); }
            @Override public void onStopDiscoveryFailed(String type, int error) { }
        };
        nsd.discoverServices("_pocketfleet._tcp.", NsdManager.PROTOCOL_DNS_SD, discovery);
        handler.postDelayed(() -> { if (discovery != null) { stopDiscovery(); status.setText("暂未发现电脑。请让 Windows 防火墙允许管理端通过专用网络，并确认路由器未隔离设备；也可填写电脑名.local。 "); } }, 20000);
    }
    private void stopDiscovery() {
        if (nsd != null && discovery != null) try { nsd.stopServiceDiscovery(discovery); } catch (Exception ignored) { }
        discovery = null;
        mdnsScanning = false;
    }
    private boolean rediscoverAfterNetworkFailure(String address, Exception error) {
        if (!(error instanceof java.net.UnknownHostException || error instanceof java.net.ConnectException ||
                error instanceof java.net.SocketTimeoutException || error instanceof java.net.NoRouteToHostException ||
                error instanceof java.net.SocketException)) return false;
        try { if (!"http".equalsIgnoreCase(new URL(address).getProtocol())) return false; }
        catch (Exception ignored) { return false; }
        if (mdnsScanning) return true;
        long now = SystemClock.elapsedRealtime();
        if (lastAutoDiscoveryAt != 0 && now - lastAutoDiscoveryAt < 30000) return false;
        lastAutoDiscoveryAt = now;
        handler.post(() -> {
            if (!isFinishing() && !isDestroyed() && !mdnsScanning) {
                status.setText("电脑地址当前不可达，正在通过 mDNS 重新查找…");
                discoverComputer();
            }
        });
        return true;
    }
    private String b64(byte[] data) { return android.util.Base64.encodeToString(data, android.util.Base64.NO_WRAP); }
    private String b64(String data) { return b64(data.getBytes(StandardCharsets.UTF_8)); }
    private void command(String script) {
        if (checkSelfPermission(PERMISSION) != PackageManager.PERMISSION_GRANTED) {
            status.setText("请先点击授权 Termux 执行权限，并允许请求。");
            requestPermissions(new String[]{PERMISSION}, 1); return;
        }
        try {
            Intent intent = new Intent("com.termux.RUN_COMMAND");
            intent.setComponent(new ComponentName("com.termux", "com.termux.app.RunCommandService"));
            intent.putExtra("com.termux.RUN_COMMAND_PATH", "/data/data/com.termux/files/usr/bin/bash");
            intent.putExtra("com.termux.RUN_COMMAND_ARGUMENTS", new String[]{"-lc", script});
            intent.putExtra("com.termux.RUN_COMMAND_BACKGROUND", true);
            intent.putExtra("com.termux.RUN_COMMAND_WORKDIR", "/data/data/com.termux/files/home");
            startService(intent);
            status.setText("已发送命令；请等待节点心跳。失败时检查 Termux 环境与 ~/.android-fleet/worker.log。");
        } catch (Exception e) { status.setText("无法调用 Termux：" + e.getClass().getSimpleName() + "。请检查安装、授权和 allow-external-apps 配置。"); }
    }
    private void startWorker() {
        if (!save()) return;
        try {
            StringBuilder install = new StringBuilder();
            for (String filename : new String[]{"tasks.py", "worker.py"}) {
                try (InputStream input = getAssets().open(filename); ByteArrayOutputStream output = new ByteArrayOutputStream()) {
                    byte[] buffer = new byte[4096]; int count;
                    while ((count = input.read(buffer)) != -1) output.write(buffer, 0, count);
                    install.append("printf '%s' '").append(b64(output.toByteArray()))
                            .append("' | base64 -d > ~/.android-fleet/").append(filename).append("; ");
                }
            }
            JSONObject llm = new JSONObject().put("url", value(modelUrl).isEmpty() ? "https://api.openai.com/v1" : value(modelUrl))
                    .put("model", value(model)).put("key", value(key));
            JSONObject config = new JSONObject().put("id", deviceId).put("name", value(name))
                    .put("server", value(server)).put("token", value(token)).put("llm", llm);
            command("umask 077; mkdir -p ~/.android-fleet; " +
                    "command -v python >/dev/null || { echo 'Run pkg install python first' > ~/.android-fleet/worker.log; exit 1; }; " +
                    install.toString() +
                    "printf '%s' '" + b64(config.toString()) + "' | base64 -d > ~/.android-fleet/config.json; " +
                    "termux-wake-lock; exec python -u ~/.android-fleet/worker.py --config ~/.android-fleet/config.json >> ~/.android-fleet/worker.log 2>&1");
        } catch (Exception e) { status.setText("准备启动失败：" + e.getClass().getSimpleName()); }
    }
    private void stopWorker() {
        command("if test -f ~/.android-fleet/worker.pid; then p=$(cat ~/.android-fleet/worker.pid); " +
                "case $p in ''|*[!0-9]*) exit 1;; esac; " +
                "if tr '\\0' ' ' < /proc/$p/cmdline 2>/dev/null | grep -q '.android-fleet/worker.py'; then kill -TERM \"$p\"; fi; fi; termux-wake-unlock");
    }
    private void checkStatus() {
        if (checking || server == null || value(server).isEmpty()) return;
        checking = true;
        String address = value(server), credential = value(token);
        executor.execute(() -> {
            String message;
            HttpURLConnection connection = null;
            try {
                connection = (HttpURLConnection)new URL(address + "/api/devices").openConnection();
                connection.setConnectTimeout(5000); connection.setReadTimeout(5000);
                if (!credential.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + credential);
                if (connection.getResponseCode() != 200) throw new Exception("HTTP " + connection.getResponseCode());
                ByteArrayOutputStream output = new ByteArrayOutputStream();
                try (InputStream input = connection.getInputStream()) {
                    byte[] buffer = new byte[4096]; int count;
                    while ((count = input.read(buffer)) != -1) {
                        output.write(buffer, 0, count);
                        if (output.size() > 2 * 1024 * 1024) throw new Exception("设备列表过大");
                    }
                }
                JSONArray devices = new JSONArray(output.toString("UTF-8"));
                message = "电脑已连接 · 本机尚未上线，请启动节点";
                for (int i = 0; i < devices.length(); i++) {
                    JSONObject d = devices.getJSONObject(i);
                    if (!deviceId.equals(d.optString("id"))) continue;
                    JSONObject info = d.optJSONObject("info");
                    String busy = info == null ? "" : info.optString("busy", "");
                    boolean running = !busy.isEmpty() && !busy.equals("null");
                    message = (d.optBoolean("online") ? (running ? "执行任务中" : "在线 · 等待任务") : "节点离线（40 秒无心跳）") +
                            (info == null ? "" : "\nPython " + info.optString("python") + " · ffmpeg " + (info.optBoolean("ffmpeg") ? "可用" : "未安装") +
                            " · Agent " + (info.optBoolean("agent") ? "已配置" : "未配置") + "\n可用空间 " + info.optInt("free_mb") + " MB" +
                            " · C/C++ " + (info.optBoolean("clang++") ? "可用" : "未安装") +
                            " · Rust " + (info.optBoolean("rustc") ? "可用" : "未安装") +
                            " · CMake " + (info.optBoolean("cmake") ? "可用" : "未安装") +
                            " · Cargo " + (info.optBoolean("cargo") ? "可用" : "未安装") +
                            " · 节点 " + info.optString("worker_version", "0.1.0") + "\n可执行任务：" + (info.optJSONArray("tasks") == null ? "3 类（请更新 APK）" : info.optJSONArray("tasks").length() + " 类"));
                    break;
                }
            } catch (Exception e) {
                message = rediscoverAfterNetworkFailure(address, e)
                        ? "电脑地址当前不可达，正在通过 mDNS 重新查找…"
                        : "电脑连接失败：" + e.getMessage() + "\n检查电脑 mDNS 地址、令牌设置、防火墙和网络。";
            }
            finally { if (connection != null) connection.disconnect(); }
            final String result = message;
            handler.post(() -> { checking = false; if (!isDestroyed()) status.setText(result); });
        });
    }
    @Override protected void onResume() { super.onResume(); handler.post(refresh); }
    @Override protected void onPause() { handler.removeCallbacks(refresh); super.onPause(); }
    @Override protected void onDestroy() { handler.removeCallbacksAndMessages(null); stopDiscovery(); executor.shutdownNow(); super.onDestroy(); }
}
