package dev.androidfleet.console;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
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
import android.widget.ProgressBar;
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
    private EditText server, token, name, modelUrl, model, key, haWebhook;
    private NsdManager nsd;
    private NsdManager.DiscoveryListener discovery;
    private TextView status;
    private TextView pageHeading;
    private TextView[] navItems;
    private ScrollView[] pages;
    private LinearLayout taskList;
    private TextView taskSummary;
    private SharedPreferences prefs;
    private String deviceId;
    private boolean checking = false;
    private boolean loadingJobs = false;
    private volatile boolean mdnsScanning = false;
    private long lastAutoDiscoveryAt;
    private String lastNodeState = "";
    private String lastNodeTask = "";
    private int haHeartbeatTick = 0;
    private final Runnable refresh = new Runnable() {
        @Override public void run() { checkStatus(); refreshJobs(); handler.postDelayed(this, 10000); }
    };

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        prefs = getSharedPreferences("fleet", MODE_PRIVATE);
        deviceId = prefs.getString("id", UUID.randomUUID().toString());
        prefs.edit().putString("id", deviceId).apply();
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(BG);
        LinearLayout topBar = new LinearLayout(this);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(22), dp(10), dp(22), dp(8));
        topBar.setBackgroundColor(BG);
        LinearLayout headingCopy = new LinearLayout(this);
        headingCopy.setOrientation(LinearLayout.VERTICAL);
        TextView brand = new TextView(this);
        brand.setText("POCKETFLEET"); brand.setTextSize(10); brand.setTextColor(ACCENT);
        brand.setTypeface(null, Typeface.BOLD); brand.setIncludeFontPadding(false);
        pageHeading = new TextView(this);
        pageHeading.setTextSize(20); pageHeading.setTextColor(TEXT);
        pageHeading.setTypeface(null, Typeface.BOLD); pageHeading.setIncludeFontPadding(false);
        headingCopy.addView(brand);
        LinearLayout.LayoutParams headingParams = new LinearLayout.LayoutParams(-1, -2);
        headingParams.topMargin = dp(3);
        headingCopy.addView(pageHeading, headingParams);
        topBar.addView(headingCopy, new LinearLayout.LayoutParams(0, -2, 1));
        root.addView(topBar, new LinearLayout.LayoutParams(-1, -2));
        FrameLayout pageHost = new FrameLayout(this);
        root.addView(pageHost, new LinearLayout.LayoutParams(-1, 0, 1));
        int contentWidth = Math.min(dp(720), getResources().getDisplayMetrics().widthPixels - dp(36));
        pages = new ScrollView[3];
        LinearLayout[] bodies = new LinearLayout[3];
        for (int i = 0; i < pages.length; i++) {
            ScrollView scroll = new ScrollView(this);
            scroll.setFillViewport(true); scroll.setClipToPadding(false); scroll.setBackgroundColor(BG);
            pages[i] = scroll;
            pageHost.addView(scroll, new FrameLayout.LayoutParams(-1, -1));
            FrameLayout page = new FrameLayout(this);
            scroll.addView(page, new ScrollView.LayoutParams(-1, -2));
            LinearLayout body = new LinearLayout(this);
            body.setOrientation(LinearLayout.VERTICAL);
            body.setPadding(0, dp(10), 0, dp(26));
            bodies[i] = body;
            FrameLayout.LayoutParams bodyParams = new FrameLayout.LayoutParams(contentWidth, -2, Gravity.TOP | Gravity.CENTER_HORIZONTAL);
            page.addView(body, bodyParams);
            if (i > 0) scroll.setVisibility(View.GONE);
        }
        LinearLayout navigation = new LinearLayout(this);
        navigation.setOrientation(LinearLayout.HORIZONTAL);
        navigation.setPadding(dp(12), dp(7), dp(12), dp(7));
        navigation.setBackground(rounded(Color.rgb(12, 20, 34), 18, Color.rgb(31, 43, 62), 1));
        LinearLayout.LayoutParams navParams = new LinearLayout.LayoutParams(-1, -2);
        navParams.setMargins(dp(14), dp(4), dp(14), dp(8));
        root.addView(navigation, navParams);
        navItems = new TextView[3];
        String[] navLabels = {"连接设置", "节点控制", "任务中心"};
        for (int i = 0; i < navItems.length; i++) {
            final int pageIndex = i;
            TextView item = new TextView(this);
            item.setText(navLabels[i]); item.setTextSize(13); item.setGravity(Gravity.CENTER);
            item.setTypeface(null, Typeface.BOLD); item.setIncludeFontPadding(false);
            item.setPadding(dp(5), dp(12), dp(5), dp(12));
            LinearLayout.LayoutParams itemParams = new LinearLayout.LayoutParams(0, -2, 1);
            itemParams.setMargins(dp(3), 0, dp(3), 0);
            navigation.addView(item, itemParams);
            navItems[i] = item;
            item.setOnClickListener(v -> switchPage(pageIndex));
        }
        switchPage(0);
        LinearLayout body = bodies[0];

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
        // 主操作前移：首页即可一键启停，无需进二级页
        LinearLayout heroActions = new LinearLayout(this);
        heroActions.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams heroButtonParams = new LinearLayout.LayoutParams(0, dp(46), 1);
        heroButtonParams.setMargins(dp(2), dp(16), dp(2), 0);
        Button startMain = new Button(this);
        startMain.setText("启动节点"); startMain.setAllCaps(false); startMain.setTextColor(Color.rgb(10, 22, 40));
        startMain.setTextSize(14); startMain.setTypeface(null, Typeface.BOLD); startMain.setMinHeight(dp(1));
        startMain.setBackground(rounded(ACCENT, 13, 0, 0));
        startMain.setOnClickListener(v -> startWorker());
        heroActions.addView(startMain, heroButtonParams);
        Button stopMain = new Button(this);
        stopMain.setText("停止"); stopMain.setAllCaps(false); stopMain.setTextColor(TEXT);
        stopMain.setTextSize(14); stopMain.setMinHeight(dp(1));
        stopMain.setBackground(rounded(Color.rgb(25, 37, 55), 13, Color.rgb(48, 66, 91), 1));
        stopMain.setOnClickListener(v -> stopWorker());
        heroActions.addView(stopMain, heroButtonParams);
        hero.addView(heroActions, new LinearLayout.LayoutParams(-1, -2));
        text(hero, "启动后节点在后台自动运行，无需打开任何终端界面。", 11, MUTED).setPadding(dp(2), dp(10), 0, 0);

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
        section(setup, "02", "首次配置（一次性）", "一条命令自动装好运行环境，全程不需要打开终端。", false);
        text(setup, "点「复制配置命令」→ 点「授权执行」→ 点「启动节点」。命令会经系统接口在后台执行安装，然后自动拉起节点；只有排查问题时才需要打开 Termux 看日志。", 13, Color.rgb(194, 205, 221));
        LinearLayout setupActions = new LinearLayout(this);
        setupActions.setOrientation(LinearLayout.HORIZONTAL);
        button(setupActions, "复制配置命令", true, false, v -> {
            ((ClipboardManager)getSystemService(CLIPBOARD_SERVICE)).setPrimaryClip(ClipData.newPlainText("PocketFleet setup", SETUP));
            status.setText("已复制。在 Termux 里长按粘贴执行一次即可（等安装完成后回到本页启动节点）。");
        });
        button(setupActions, "授权执行", false, false, v -> requestPermissions(new String[]{PERMISSION}, 1));
        setup.addView(setupActions, new LinearLayout.LayoutParams(-1, -2));
        text(setup, "排查问题时：Termux 内运行 cat ~/.android-fleet/worker.log 可看节点日志。", 11, MUTED);

        body = bodies[1];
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

        LinearLayout haCard = card(body, false);
        section(haCard, "04", "Home Assistant 状态上报", "节点状态（在线 / 执行任务中 / 离线）变化时推送到 HA，可在仪表盘看到每台手机。", false);
        haWebhook = field(haCard, "HA webhook 地址 · 可选", "http://192.168.x.x:8123/api/webhook/<id>", "ha_webhook", false);
        button(haCard, "发送测试事件", false, false, v -> {
            if (saveHa()) pushHa("online", "手动测试");
        });
        body = bodies[2];
        LinearLayout jobs = card(body, false);
        LinearLayout jobsHeading = new LinearLayout(this);
        jobsHeading.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout jobsTitle = new LinearLayout(this);
        jobsTitle.setOrientation(LinearLayout.VERTICAL);
        TextView jobsLabel = text(jobsTitle, "任务进度", 18, TEXT);
        jobsLabel.setTypeface(null, Typeface.BOLD);
        taskSummary = text(jobsTitle, "连接电脑后显示最近任务", 12, MUTED);
        jobsHeading.addView(jobsTitle, new LinearLayout.LayoutParams(0, -2, 1));
        Button reload = new Button(this);
        reload.setText("刷新"); reload.setAllCaps(false); reload.setTextColor(ACCENT);
        reload.setTextSize(13); reload.setMinHeight(dp(40));
        reload.setBackground(rounded(Color.rgb(25, 37, 55), 12, Color.rgb(48, 66, 91), 1));
        reload.setOnClickListener(v -> refreshJobs());
        jobsHeading.addView(reload, new LinearLayout.LayoutParams(-2, dp(40)));
        jobs.addView(jobsHeading, new LinearLayout.LayoutParams(-1, -2));
        taskList = new LinearLayout(this);
        taskList.setOrientation(LinearLayout.VERTICAL);
        taskList.setPadding(0, dp(10), 0, 0);
        jobs.addView(taskList, new LinearLayout.LayoutParams(-1, -2));
        TextView privacy = text(bodies[1], "仅在可信局域网或 USB 隧道使用 HTTP。每台手机同时执行 1 个任务，结果由电脑端下载。", 11, MUTED);
        privacy.setGravity(Gravity.CENTER);
        privacy.setPadding(dp(12), dp(4), dp(12), dp(4));
        setContentView(root);
        // Keep controls clear of status/navigation bars on Android 15+.
        root.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        if (value(server).isEmpty()) handler.postDelayed(this::discoverComputer, 300);
    }

    private int dp(float value) { return (int)(value * getResources().getDisplayMetrics().density + 0.5f); }
    private void switchPage(int selected) {
        if (pages == null) return;
        String[] titles = {"连接设置", "节点控制", "任务中心"};
        for (int i = 0; i < pages.length; i++) {
            pages[i].setVisibility(i == selected ? View.VISIBLE : View.GONE);
            navItems[i].setTextColor(i == selected ? TEXT : MUTED);
            navItems[i].setBackground(i == selected
                    ? rounded(Color.rgb(28, 47, 70), 13, Color.rgb(46, 75, 109), 1)
                    : rounded(Color.TRANSPARENT, 13, Color.TRANSPARENT, 0));
        }
        pageHeading.setText(titles[selected]);
        if (selected == 2) refreshJobs();
        if (selected == 1) checkStatus();
    }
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
            String nodeState = "pc_fail";
            String stateTask = "";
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
                nodeState = "not_running";
                for (int i = 0; i < devices.length(); i++) {
                    JSONObject d = devices.getJSONObject(i);
                    if (!deviceId.equals(d.optString("id"))) continue;
                    JSONObject info = d.optJSONObject("info");
                    String busy = info == null ? "" : info.optString("busy", "");
                    boolean running = !busy.isEmpty() && !busy.equals("null");
                    if (d.optBoolean("online")) {
                        if (running) { nodeState = "busy"; stateTask = busy; message = "执行任务中"; }
                        else { nodeState = "online"; message = "在线 · 等待任务"; }
                    } else { nodeState = "offline"; message = "节点离线（40 秒无心跳）"; }
                    if (info != null) message = message + "\nPython " + info.optString("python") + " · ffmpeg " + (info.optBoolean("ffmpeg") ? "可用" : "未安装") +
                            " · Agent " + (info.optBoolean("agent") ? "已配置" : "未配置") + "\n可用空间 " + info.optInt("free_mb") + " MB" +
                            " · C/C++ " + (info.optBoolean("clang++") ? "可用" : "未安装") +
                            " · Rust " + (info.optBoolean("rustc") ? "可用" : "未安装") +
                            " · CMake " + (info.optBoolean("cmake") ? "可用" : "未安装") +
                            " · Cargo " + (info.optBoolean("cargo") ? "可用" : "未安装") +
                            " · 节点 " + info.optString("worker_version", "0.1.0") + "\n可执行任务：" + (info.optJSONArray("tasks") == null ? "3 类（请更新 APK）" : info.optJSONArray("tasks").length() + " 类");
                    break;
                }
            } catch (Exception e) {
                message = rediscoverAfterNetworkFailure(address, e)
                        ? "电脑地址当前不可达，正在通过 mDNS 重新查找…"
                        : "电脑连接失败：" + e.getMessage() + "\n检查电脑 mDNS 地址、令牌设置、防火墙和网络。";
            }
            finally { if (connection != null) connection.disconnect(); }
            final String result = message;
            final String finalState = nodeState;
            final String finalTask = stateTask;
            handler.post(() -> {
                checking = false;
                if (!isDestroyed()) status.setText(result);
                // HA 状态上报：状态变化立即推，无变化每 30 轮（约 5 分钟）心跳一次；电脑不可达时跳过
                if (!finalState.equals("pc_fail")) {
                    boolean changed = !finalState.equals(lastNodeState) || !finalTask.equals(lastNodeTask);
                    haHeartbeatTick++;
                    if (changed || haHeartbeatTick >= 30) {
                        haHeartbeatTick = 0;
                        lastNodeState = finalState;
                        lastNodeTask = finalTask;
                        pushHa(finalState, finalTask);
                    }
                }
            });
        });
    }
    private boolean saveHa() {
        String url = value(haWebhook).trim();
        prefs.edit().putString("ha_webhook", url).apply();
        if (!url.isEmpty() && !url.startsWith("http")) {
            status.setText("HA webhook 地址要以 http:// 或 https:// 开头");
            return false;
        }
        return true;
    }
    /** 把节点状态推给 Home Assistant webhook（pocketfleet 集成），失败静默 */
    private void pushHa(String state, String task) {
        String url = prefs.getString("ha_webhook", "");
        if (url == null || url.trim().isEmpty()) return;
        String device = value(name).isEmpty() ? deviceId : value(name);
        executor.execute(() -> {
            HttpURLConnection connection = null;
            try {
                JSONObject payload = new JSONObject()
                        .put("type", "fleet_node")
                        .put("device", device)
                        .put("node_state", state)
                        .put("task", task == null || task.isEmpty() ? JSONObject.NULL : task);
                connection = (HttpURLConnection)new URL(url.trim()).openConnection();
                connection.setConnectTimeout(4000); connection.setReadTimeout(4000);
                connection.setRequestMethod("POST");
                connection.setRequestProperty("Content-Type", "application/json");
                connection.setDoOutput(true);
                connection.getOutputStream().write(payload.toString().getBytes("UTF-8"));
                connection.getResponseCode();
            } catch (Exception e) {
                // 上报失败不影响节点运行
            }
            finally { if (connection != null) connection.disconnect(); }
        });
    }
    private JSONObject getJson(String address, String path, String credential) throws Exception {
        HttpURLConnection connection = null;
        try {
            connection = (HttpURLConnection)new URL(address + path).openConnection();
            connection.setConnectTimeout(5000); connection.setReadTimeout(8000);
            if (!credential.isEmpty()) connection.setRequestProperty("Authorization", "Bearer " + credential);
            if (connection.getResponseCode() != 200) throw new Exception("HTTP " + connection.getResponseCode());
            ByteArrayOutputStream output = new ByteArrayOutputStream();
            try (InputStream input = connection.getInputStream()) {
                byte[] buffer = new byte[4096]; int count;
                while ((count = input.read(buffer)) != -1) {
                    output.write(buffer, 0, count);
                    if (output.size() > 2 * 1024 * 1024) throw new Exception("任务列表过大");
                }
            }
            return new JSONObject().put("data", new JSONArray(output.toString("UTF-8")));
        } finally { if (connection != null) connection.disconnect(); }
    }
    private void refreshJobs() {
        if (loadingJobs || taskList == null || server == null || value(server).isEmpty()) return;
        loadingJobs = true;
        String address = value(server), credential = value(token);
        executor.execute(() -> {
            JSONArray jobs = null;
            String error = null;
            try { jobs = getJson(address, "/api/jobs", credential).getJSONArray("data"); }
            catch (Exception e) { error = e.getMessage(); }
            final JSONArray result = jobs;
            final String failure = error;
            handler.post(() -> {
                loadingJobs = false;
                if (isDestroyed() || taskList == null) return;
                if (result == null) {
                    taskSummary.setText("读取任务失败 · " + (failure == null ? "连接错误" : failure));
                    return;
                }
                renderJobs(result);
            });
        });
    }
    private void renderJobs(JSONArray jobs) {
        taskList.removeAllViews();
        int running = 0, queued = 0;
        int count = Math.min(jobs.length(), 30);
        for (int i = 0; i < count; i++) {
            JSONObject job = jobs.optJSONObject(i);
            if (job == null) continue;
            if ("running".equals(job.optString("state"))) running++;
            if ("queued".equals(job.optString("state"))) queued++;
        }
        taskSummary.setText(jobs.length() + " 条最近任务  ·  " + running + " 执行中  ·  " + queued + " 排队中");
        if (jobs.length() == 0) {
            TextView empty = text(taskList, "还没有任务。任务提交到电脑后会显示在这里。", 13, MUTED);
            empty.setPadding(dp(4), dp(10), dp(4), dp(10));
            return;
        }
        for (int i = 0; i < count; i++) {
            JSONObject job = jobs.optJSONObject(i);
            if (job != null) addJobCard(job);
        }
    }
    private void addJobCard(JSONObject job) {
        String state = job.optString("state", "unknown");
        int stateColor = "done".equals(state) ? Color.rgb(74, 222, 128) :
                "failed".equals(state) ? Color.rgb(248, 113, 113) :
                "running".equals(state) ? ACCENT : Color.rgb(251, 191, 36);
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setPadding(dp(14), dp(13), dp(14), dp(12));
        card.setBackground(rounded(Color.rgb(11, 19, 33), 15, Color.rgb(36, 50, 70), 1));
        LinearLayout.LayoutParams cardParams = new LinearLayout.LayoutParams(-1, -2);
        cardParams.bottomMargin = dp(9);
        taskList.addView(card, cardParams);
        LinearLayout titleRow = new LinearLayout(this);
        titleRow.setGravity(Gravity.CENTER_VERTICAL);
        TextView kind = inlineText(titleRow, taskKind(job.optString("kind")), 15, TEXT);
        kind.setTypeface(null, Typeface.BOLD);
        TextView pill = inlineText(titleRow, stateLabel(state), 11, stateColor);
        pill.setGravity(Gravity.CENTER);
        pill.setPadding(dp(9), dp(5), dp(9), dp(5));
        pill.setBackground(rounded(Color.rgb(24, 37, 55), 99, stateColor, 1));
        LinearLayout.LayoutParams pillParams = new LinearLayout.LayoutParams(-2, -2);
        pillParams.leftMargin = dp(8);
        pill.setLayoutParams(pillParams);
        card.addView(titleRow, new LinearLayout.LayoutParams(-1, -2));
        String operation = job.optString("operation", "");
        String typeLine = operation.isEmpty() ? "任务类别：" + taskKind(job.optString("kind", "unknown"))
                : "操作：" + operationLabel(operation) + "  ·  类别：" + taskKind(job.optString("kind", "unknown"));
        TextView meta = text(card, typeLine, 12, MUTED);
        meta.setPadding(0, dp(7), 0, dp(3));
        ProgressBar progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setProgressTintList(ColorStateList.valueOf(stateColor));
        progress.setProgressBackgroundTintList(ColorStateList.valueOf(Color.rgb(37, 50, 68)));
        progress.setIndeterminate("running".equals(state));
        if ("done".equals(state) || "failed".equals(state)) progress.setProgress(100);
        else progress.setProgress(0);
        LinearLayout.LayoutParams progressParams = new LinearLayout.LayoutParams(-1, dp(5));
        progressParams.topMargin = dp(6); progressParams.bottomMargin = dp(7);
        card.addView(progress, progressParams);
        String duration = durationLabel(job);
        String device = job.optString("device", "");
        String id = job.optString("id", "");
        TextView foot = text(card, duration + (device.isEmpty() ? "" : "  ·  设备 " + shortId(device)) +
                (id.isEmpty() ? "" : "  ·  #" + shortId(id)), 11, Color.rgb(171, 185, 204));
        foot.setPadding(0, dp(2), 0, 0);
        card.setOnClickListener(v -> showJobDetails(job));
        card.setClickable(true);
        card.setForeground(new RippleDrawable(ColorStateList.valueOf(Color.rgb(70, 91, 118)), null, null));
    }
    private String taskKind(String kind) {
        switch (kind) {
            case "compile": return "安卓原生编译";
            case "ffmpeg": return "音视频转换";
            case "organize": return "文档分类与正文";
            case "agent": return "文档 Agent";
            case "checksum": return "文件校验";
            case "dedupe": return "文件去重";
            case "table": return "表格数据转换";
            case "text": return "批量文本处理";
            case "logs": return "日志统计";
            case "archive": return "压缩与解压";
            case "image": return "批量图片处理";
            case "media_info": return "媒体信息";
            case "subtitle": return "字幕处理";
            case "ocr": return "扫描件 OCR";
            case "system_info": return "设备报告";
            default: return kind.isEmpty() ? "未知任务" : kind;
        }
    }
    private String operationLabel(String operation) {
        switch (operation) {
            case "cargo": return "Cargo / Rust 工程";
            case "cmake": return "CMake 工程";
            case "cpp": return "C++ 单文件";
            case "c": return "C 单文件";
            case "rust": return "Rust 单文件";
            default: return operation;
        }
    }
    private String stateLabel(String state) {
        switch (state) {
            case "queued": return "排队中";
            case "running": return "执行中";
            case "done": return "已完成";
            case "failed": return "失败";
            default: return "未知状态";
        }
    }
    private String durationLabel(JSONObject job) {
        String state = job.optString("state", "");
        double run = job.optDouble("elapsed_seconds", -1);
        double wall = job.optDouble("wall_seconds", -1);
        if ("queued".equals(state)) return "排队 " + formatDuration(wall);
        if ("running".equals(state)) return "已运行 " + formatDuration(run);
        if (run >= 0) return "运行 " + formatDuration(run) + (wall >= 0 ? "  ·  总计 " + formatDuration(wall) : "");
        return wall >= 0 ? "总耗时 " + formatDuration(wall) : "耗时未记录";
    }
    private String formatDuration(double seconds) {
        long total = Math.max(0, (long)seconds);
        long hours = total / 3600, minutes = (total % 3600) / 60, secs = total % 60;
        if (hours > 0) return hours + "小时 " + minutes + "分";
        if (minutes > 0) return minutes + "分 " + secs + "秒";
        return secs + "秒";
    }
    private String shortId(String id) { return id.length() <= 8 ? id : id.substring(0, 8); }
    private void showJobDetails(JSONObject job) {
        String operation = job.optString("operation", "");
        String device = job.optString("device", "");
        StringBuilder details = new StringBuilder();
        details.append("状态：").append(stateLabel(job.optString("state", "")))
                .append("\n任务类型：").append(taskKind(job.optString("kind", "")));
        if (!operation.isEmpty()) details.append("\n编译操作：").append(operationLabel(operation));
        details.append("\n进度：").append("running".equals(job.optString("state"))
                ? "Worker 正在执行（任务暂未提供百分比）" : stateLabel(job.optString("state", "")));
        details.append("\n耗时：").append(durationLabel(job));
        details.append("\n创建时间：").append(formatTimestamp(job.optDouble("created", 0)));
        if (device.isEmpty()) details.append("\n执行设备：等待分配");
        else details.append("\n执行设备：").append(device);
        String target = job.optString("target", "");
        if (!target.isEmpty()) details.append("\n指定设备：").append(target);
        String id = job.optString("id", "");
        if (!id.isEmpty()) details.append("\n任务 ID：").append(id);
        JSONObject result = job.optJSONObject("result");
        if (result != null) {
            String summary = result.optString("summary", result.optString("error", ""));
            if (!summary.isEmpty()) details.append("\n\n结果：\n").append(summary);
        }
        new AlertDialog.Builder(this).setTitle(taskKind(job.optString("kind", "任务详情")))
                .setMessage(details.toString()).setPositiveButton("关闭", null).show();
    }
    private String formatTimestamp(double timestamp) {
        if (timestamp <= 0) return "未记录";
        java.text.SimpleDateFormat format = new java.text.SimpleDateFormat("yyyy-MM-dd HH:mm:ss", java.util.Locale.getDefault());
        return format.format(new java.util.Date((long)(timestamp * 1000)));
    }
    @Override protected void onResume() { super.onResume(); handler.post(refresh); }
    @Override protected void onPause() { handler.removeCallbacks(refresh); super.onPause(); }
    @Override protected void onDestroy() { handler.removeCallbacksAndMessages(null); stopDiscovery(); executor.shutdownNow(); super.onDestroy(); }
}
