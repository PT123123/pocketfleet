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
import android.net.nsd.NsdManager;
import android.net.nsd.NsdServiceInfo;
import android.graphics.Color;
import android.graphics.Typeface;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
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
    private final Runnable refresh = new Runnable() {
        @Override public void run() { checkStatus(); handler.postDelayed(this, 10000); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(Color.rgb(11, 17, 32));
        getWindow().setNavigationBarColor(Color.rgb(11, 17, 32));
        prefs = getSharedPreferences("fleet", MODE_PRIVATE);
        deviceId = prefs.getString("id", UUID.randomUUID().toString());
        prefs.edit().putString("id", deviceId).apply();
        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);
        body.setPadding(28, 24, 28, 36);
        body.setBackgroundColor(Color.rgb(11, 17, 32));
        scroll.addView(body);
        text(body, "POCKETFLEET / MOBILE WORKERS", 12, Color.rgb(96, 165, 250));
        TextView title = text(body, "PocketFleet", 30, Color.rgb(241, 245, 249));
        title.setTypeface(null, Typeface.BOLD);
        text(body, "把闲置手机变成你的 Python 工作节点", 15, Color.rgb(203, 213, 225));
        status = text(body, "尚未检查连接", 16, Color.rgb(96, 165, 250));
        text(body, "01  连接电脑", 19, Color.rgb(241, 245, 249));
        server = field(body, "电脑 mDNS 地址，例如 http://my-pc.local:8765", "server", false);
        button(body, "自动发现电脑（mDNS）", v -> discoverComputer());
        token = field(body, "配对令牌（电脑允许无令牌时可留空）", "token", true);
        name = field(body, "设备名称", "name", false);
        if (name.getText().length() == 0) name.setText(android.os.Build.MODEL);
        text(body, "设备 ID：" + deviceId, 12, Color.rgb(148, 163, 184));
        button(body, "保存配置 · 检查连接", v -> { if (save()) checkStatus(); });
        text(body, "02  准备运行环境（首次一次）", 19, Color.rgb(241, 245, 249));
        text(body, "安装官方 Termux（F-Droid / 官方 GitHub 版），打开它完成初始化。复制下面的准备命令，在 Termux 中粘贴执行。完成后返回这里授权并启动。", 14, Color.rgb(203, 213, 225));
        button(body, "复制 Termux 准备命令", v -> {
            ((ClipboardManager)getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("Termux setup", SETUP));
            status.setText("已复制。请打开 Termux，长按粘贴执行，等待安装完成。");
        });
        button(body, "打开 Termux", v -> {
            Intent launch = getPackageManager().getLaunchIntentForPackage("com.termux");
            if (launch == null) status.setText("请先安装 Termux，详见项目 README。");
            else startActivity(launch);
        });
        button(body, "授权 Termux 执行权限", v -> requestPermissions(new String[]{PERMISSION}, 1));
        text(body, "03  Agent 模型（可选）", 19, Color.rgb(241, 245, 249));
        text(body, "文档分类和 ffmpeg 无需填写。Agent 使用支持工具调用的 Chat Completions 接口；文档内容会发往你填写的模型服务。", 14, Color.rgb(203, 213, 225));
        modelUrl = field(body, "API 基础地址，例如 https://api.openai.com/v1", "modelUrl", false);
        model = field(body, "模型名称", "model", false);
        key = field(body, "API Key（仅存手机私有目录）", "key", true);
        button(body, "启动节点", v -> startWorker());
        button(body, "停止节点", v -> stopWorker());
        text(body, "启动后状态最多约 10 秒刷新。请保持 Termux 运行，并在系统中允许后台运行、关闭电池优化。修改配置后先停止再启动。", 13, Color.rgb(203, 213, 225));
        text(body, "仅在可信局域网或 USB 隧道使用 HTTP。每台手机同时执行 1 个任务；结果由电脑端下载。", 13, Color.rgb(148, 163, 184));
        setContentView(scroll);
        // Keep controls clear of status/navigation bars on Android 15+.
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
    }

    private TextView text(LinearLayout body, String value, int size, int color) {
        TextView view = new TextView(this);
        view.setText(value); view.setTextSize(size); view.setTextColor(color);
        view.setPadding(0, 12, 0, 12); body.addView(view); return view;
    }
    private EditText field(LinearLayout body, String hint, String pref, boolean secret) {
        EditText view = new EditText(this);
        view.setHint(hint); view.setTextSize(14); view.setSingleLine(true);
        view.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_PASSWORD : InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD));
        view.setText(prefs.getString(pref, ""));
        view.setTextColor(Color.rgb(241, 245, 249)); view.setHintTextColor(Color.rgb(148, 163, 184));
        body.addView(view); return view;
    }
    private void button(LinearLayout body, String label, View.OnClickListener listener) {
        Button view = new Button(this); view.setText(label); view.setAllCaps(false);
        view.setOnClickListener(listener); body.addView(view);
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
        if (discovery != null) { status.setText("正在通过 mDNS 查找电脑，请稍候…"); return; }
        nsd = (NsdManager)getSystemService(Context.NSD_SERVICE);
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
                            " · 节点 " + info.optString("worker_version", "0.1.0") + "\n可执行任务：" + (info.optJSONArray("tasks") == null ? "3 类（请更新 APK）" : info.optJSONArray("tasks").length() + " 类"));
                    break;
                }
            } catch (Exception e) { message = "电脑连接失败：" + e.getMessage() + "\n检查电脑 mDNS 地址、令牌设置、防火墙和网络。"; }
            finally { if (connection != null) connection.disconnect(); }
            final String result = message;
            handler.post(() -> { checking = false; if (!isDestroyed()) status.setText(result); });
        });
    }
    @Override protected void onResume() { super.onResume(); handler.post(refresh); }
    @Override protected void onPause() { handler.removeCallbacks(refresh); super.onPause(); }
    @Override protected void onDestroy() { stopDiscovery(); executor.shutdownNow(); super.onDestroy(); }
}
