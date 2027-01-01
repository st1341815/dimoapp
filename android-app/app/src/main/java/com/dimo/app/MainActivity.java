package com.dimo.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.app.TimePickerDialog;
import android.content.res.ColorStateList;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.Gravity;
import android.view.View;
import android.widget.AdapterView;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 主界面：登录 → 控制 / 监控 / 设置（含内外网切换）。
 * 全部网络请求在单线程 executor 上跑，回调切回主线程。
 */
public class MainActivity extends Activity {

    private Api api;
    private Config cfg;
    private final Handler ui = new Handler(Looper.getMainLooper());
    private final ExecutorService net = Executors.newSingleThreadExecutor();

    // 页面
    private View pageLogin, pageMain, pageCtrl, pageMon, pageParams, pageSet;
    private Button tabCtrl, tabMon, tabParams, tabSet;
    private TextView netBadge;

    // 登录
    private EditText etUser, etPass;
    private TextView tvLoginMsg;

    // 控制
    private TextView tvStatus, tvOnoff, tvMode, tvTempOut, tvTempIn, tvCtrlMsg;
    private Spinner spMode, spTemp;
    private Button btnOn;
    private Button btnOff;
    private Button btnAdjustTemp;
    private Button btnMute;
    // 设备实时状态（调温按钮可用性 + 当前设定温度）
    private int devOnoff = -1;      // 1=开机 0=关机 -1=未知
    private int devMode = -1;       // 1=制冷 2=制热
    private double devTempAir = Double.NaN;   // 制冷设定 temp_air
    private double devTempAir2 = Double.NaN;  // 制热设定 temp_air2
    private double devTempOut = Double.NaN;   // 出水温度（旋钮上方小字用）
    private int devFunctionAdd = 0;           // 附加功能位掩码；bit4(值16)=静音

    // 定时任务
    private Spinner spSchedAction, spSchedMode, spSchedTemp;
    private EditText etSchedTime, etSchedLabel;
    private LinearLayout schedList;
    private TextView tvSchedMsg;

    // 监控
    private ChartView chartTemp, chartPower;
    private TextView tvMonMsg;
    private long rangeSec = 3600;   // 默认 1 小时
    private List<Json.JObj> histPts = new ArrayList<Json.JObj>();

    // 参数
    private LinearLayout paramsList;
    private TextView tvParamMsg, tvPIn, tvPOut, tvPBox, tvPFreeze, tvPFault;

    // 设置
    private EditText etLan, etWan, etMac;
    private CheckBox cbAuto;
    private TextView tvSetMsg;

    private static final int[] TEMP_CODES_COLOR = {
            0xFF38bdf8, 0xFFf472b6, 0xFFa78bfa, 0xFFfb923c,
            0xFFfacc15, 0xFF4ade80, 0xFF2dd4bf, 0xFFf87171
    };
    private static final String[] TEMP_CODES = {
            "param4", "param5", "param6", "param7", "param3", "param29", "param30", "param33"
    };
    private static final String[] TEMP_NAMES = {
            "出水", "排气", "吸气", "盘管", "环温", "水箱", "回水", "低压饱和"
    };

    // 主机运行参数 param1-35 元数据（与网页端 PARAM_META 一致）
    private static final int[] P_CODES = {
            1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20,
            21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35
    };
    private static final String[] P_NAMES = {
            "压缩机运行频率", "电子膨胀阀开度EEV-1", "环境温度", "出水温度", "排气温度", "吸气温度",
            "盘管温度", "膨胀阀出口温度", "水泵状态", "四通阀状态", "风机状态", "电磁三通阀",
            "电磁二通阀", "管道电加热", "水箱电加热", "交流输入电流", "输入电压", "回油状态",
            "高压2状态", "底盘加热带", "直流母线电压", "压缩机电流", "PFC温度", "IPM温度",
            "直流风机转速-1", "直流风机转速-2", "经济器进口温度", "经济器出口温度", "水箱/室内温度",
            "回水温度", "辅助膨胀阀开度EEV-2", "直流水泵输出", "低压饱和温度", "压缩机加热带", "板换加热带"
    };
    private static final String[] P_UNITS = {
            "Hz", "步", "℃", "℃", "℃", "℃", "℃", "℃", "", "", "", "", "", "", "",
            "A", "V", "", "", "", "V", "A", "℃", "℃", "rpm", "rpm", "℃", "℃", "℃",
            "℃", "步", "%", "℃", "", ""
    };
    private static final double[] P_SCALES = {
            1, 5, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1,
            1, 10, 1, 1, 1, 5, 1, 1, 1, 15, 15, 1, 1, 1,
            1, 5, 1, 1, 1, 1
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        cfg = new Config(this);
        api = new Api(this);

        bindViews();
        wireEvents();
        initCharts();

        // 已登录过则直接进主界面
        if (cfg.token() != null && !cfg.token().isEmpty()) {
            showMain();
            refreshAll();
        } else {
            showLogin();
        }
    }

    private void bindViews() {
        pageLogin = findViewById(R.id.pageLogin);
        pageMain = findViewById(R.id.pageMain);
        pageCtrl = findViewById(R.id.pageCtrl);
        pageMon = findViewById(R.id.pageMon);
        pageParams = findViewById(R.id.pageParams);
        pageSet = findViewById(R.id.pageSet);
        tabCtrl = findViewById(R.id.tabCtrl);
        tabMon = findViewById(R.id.tabMon);
        tabParams = findViewById(R.id.tabParams);
        tabSet = findViewById(R.id.tabSet);
        netBadge = findViewById(R.id.netBadge);

        etUser = findViewById(R.id.etUser);
        etPass = findViewById(R.id.etPass);
        tvLoginMsg = findViewById(R.id.tvLoginMsg);

        tvStatus = findViewById(R.id.tvStatus);
        tvOnoff = findViewById(R.id.tvOnoff);
        tvMode = findViewById(R.id.tvMode);
        tvTempOut = findViewById(R.id.tvTempOut);
        tvTempIn = findViewById(R.id.tvTempIn);
        tvCtrlMsg = findViewById(R.id.tvCtrlMsg);
        spMode = findViewById(R.id.spMode);
        spTemp = findViewById(R.id.spTemp);
        btnOn = findViewById(R.id.btnOn);
        btnOff = findViewById(R.id.btnOff);
        btnAdjustTemp = findViewById(R.id.btnAdjustTemp);
        btnMute = findViewById(R.id.btnMute);

        spSchedAction = findViewById(R.id.spSchedAction);
        etSchedTime = findViewById(R.id.etSchedTime);
        spSchedMode = findViewById(R.id.spSchedMode);
        spSchedTemp = findViewById(R.id.spSchedTemp);
        etSchedLabel = findViewById(R.id.etSchedLabel);
        schedList = findViewById(R.id.schedList);
        tvSchedMsg = findViewById(R.id.tvSchedMsg);

        chartTemp = findViewById(R.id.chartTemp);
        chartPower = findViewById(R.id.chartPower);
        tvMonMsg = findViewById(R.id.tvMonMsg);

        paramsList = findViewById(R.id.paramsList);
        tvParamMsg = findViewById(R.id.tvParamMsg);
        tvPIn = findViewById(R.id.tvPIn);
        tvPOut = findViewById(R.id.tvPOut);
        tvPBox = findViewById(R.id.tvPBox);
        tvPFreeze = findViewById(R.id.tvPFreeze);
        tvPFault = findViewById(R.id.tvPFault);

        etLan = findViewById(R.id.etLan);
        etWan = findViewById(R.id.etWan);
        etMac = findViewById(R.id.etMac);
        cbAuto = findViewById(R.id.cbAuto);
        tvSetMsg = findViewById(R.id.tvSetMsg);
    }

    private void wireEvents() {
        findViewById(R.id.btnLogin).setOnClickListener(v -> doLogin());
        findViewById(R.id.btnGoSettings).setOnClickListener(v -> {
            showMain();
            switchTab("set");
        });

        tabCtrl.setOnClickListener(v -> switchTab("ctrl"));
        tabMon.setOnClickListener(v -> switchTab("mon"));
        tabParams.setOnClickListener(v -> switchTab("params"));
        tabSet.setOnClickListener(v -> switchTab("set"));

        btnOn.setOnClickListener(v -> powerOn());
        btnAdjustTemp.setOnClickListener(v -> openTempAdjust());
        btnMute.setOnClickListener(v -> toggleMute());
        btnOff.setOnClickListener(v -> powerOff());

        spMode.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                onPowerModeChange();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        spTemp.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                updatePowerState();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });

        spSchedAction.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                onSchedActionChange();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        spSchedMode.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener() {
            @Override public void onItemSelected(AdapterView<?> parent, View view, int position, long id) {
                fillSchedTempSpinner();
            }
            @Override public void onNothingSelected(AdapterView<?> parent) { }
        });
        etSchedTime.setOnClickListener(v -> pickSchedTime());
        findViewById(R.id.btnAddSched).setOnClickListener(v -> addSched());

        // 监控时间范围
        findViewById(R.id.btnR1h).setOnClickListener(v -> setRange(3600));
        findViewById(R.id.btnR6h).setOnClickListener(v -> setRange(21600));
        findViewById(R.id.btnR12h).setOnClickListener(v -> setRange(43200));
        findViewById(R.id.btnR24h).setOnClickListener(v -> setRange(86400));
        updateRangeButtons();

        // 设置
        findViewById(R.id.btnSaveCfg).setOnClickListener(v -> saveCfg());
        findViewById(R.id.btnLogout).setOnClickListener(v -> doLogout());

        // 初始化下拉（设置 adapter 会触发 onItemSelected，联动填充水温/显示状态）
        fillModeSpinner();
        fillSchedActionSpinner();
        fillSchedModeSpinner();
        updatePowerState();
        updateAdjustBtn();
        updateMuteBtn();
    }

    private void initCharts() {
        List<ChartView.Line> tl = new ArrayList<ChartView.Line>();
        for (int i = 0; i < TEMP_CODES.length; i++) {
            tl.add(new ChartView.Line(TEMP_CODES[i], TEMP_NAMES[i], TEMP_CODES_COLOR[i]));
        }
        chartTemp.setLines(tl);
        chartTemp.setUnit("℃");
        chartTemp.setEmptyText("数据不足，等待设备上报…");

        List<ChartView.Line> pl = new ArrayList<ChartView.Line>();
        pl.add(new ChartView.Line("power", "主机功率", 0xFFf59e0b));
        pl.add(new ChartView.Line("power_comp", "压缩机功率(估)", 0xFFef4444));
        chartPower.setLines(pl);
        chartPower.setZeroBased(true);
        chartPower.setKwDisplay(true);
        chartPower.setEmptyText("数据不足，等待设备运行…");
    }

    // ================= 登录 =================

    private void showLogin() {
        pageLogin.setVisibility(View.VISIBLE);
        pageMain.setVisibility(View.GONE);
    }

    private void showMain() {
        pageLogin.setVisibility(View.GONE);
        pageMain.setVisibility(View.VISIBLE);
        updateNetBadge();
    }

    private void doLogin() {
        final String u = etUser.getText().toString().trim();
        final String p = etPass.getText().toString();
        tvLoginMsg.setText("连接中…");
        tvLoginMsg.setTextColor(0xFF94a3b8);
        net.execute(() -> {
            try {
                // 先挑一个可达的地址
                String base = api.pickBase();
                if (base == null) {
                    ui.post(() -> {
                        tvLoginMsg.setText("内网和外网地址都连不上，请检查设置");
                        tvLoginMsg.setTextColor(0xFFef4444);
                    });
                    return;
                }
                Http.Resp r = api.login(u, p);
                Json.JObj o = Json.obj(r.body);
                final String tok = o.str("token");
                if (r.ok() && tok != null) {
                    cfg.setToken(tok);
                    cfg.setUser(u);
                    ui.post(() -> {
                        tvLoginMsg.setText("");
                        showMain();
                        refreshAll();
                    });
                } else {
                    final String err = o.str("error");
                    ui.post(() -> {
                        tvLoginMsg.setText(err != null ? err : ("登录失败 " + r.code));
                        tvLoginMsg.setTextColor(0xFFef4444);
                    });
                }
            } catch (Exception e) {
                ui.post(() -> {
                    tvLoginMsg.setText("网络错误：" + e.getMessage());
                    tvLoginMsg.setTextColor(0xFFef4444);
                });
            }
        });
    }

    private void doLogout() {
        cfg.setToken("");
        showLogin();
    }

    // ================= 标签页 =================

    private void switchTab(String name) {
        pageCtrl.setVisibility("ctrl".equals(name) ? View.VISIBLE : View.GONE);
        pageMon.setVisibility("mon".equals(name) ? View.VISIBLE : View.GONE);
        pageParams.setVisibility("params".equals(name) ? View.VISIBLE : View.GONE);
        pageSet.setVisibility("set".equals(name) ? View.VISIBLE : View.GONE);
        tabCtrl.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                "ctrl".equals(name) ? 0xFF16a34a : 0xFF1e293b));
        tabMon.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                "mon".equals(name) ? 0xFF16a34a : 0xFF1e293b));
        tabParams.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                "params".equals(name) ? 0xFF16a34a : 0xFF1e293b));
        tabSet.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                "set".equals(name) ? 0xFF16a34a : 0xFF1e293b));
        if ("mon".equals(name)) loadHistory();
        if ("params".equals(name)) refreshParams();
        if ("set".equals(name)) fillSettings();
        if ("ctrl".equals(name)) loadSched();
    }

    private void updateNetBadge() {
        boolean wan = cfg.isWan();
        netBadge.setText(wan ? "外网" : "内网");
        netBadge.setTextColor(wan ? 0xFFf59e0b : 0xFF22c55e);
    }

    // ================= 刷新 =================

    private void refreshAll() {
        refreshDevice();
        loadSched();
    }

    private void refreshDevice() {
        net.execute(() -> {
            try {
                Http.Resp r = api.device();
                if (r.code == 401) { ui.post(this::showLogin); return; }
                if (!r.ok()) return;
                Json.JObj d = Json.obj(r.body);
                Json.JObj st = d.sub("state");
                Json.JObj hp = d.sub("host_params");
                boolean online = d.bool("online", false);
                String onoff = st.num("onoff", -1) == 1 ? "开机"
                        : (st.num("onoff", -1) == 0 ? "关机" : "--");
                double md = st.num("mode", -1);
                String mode = md == 1 ? "制冷" : (md == 2 ? "制热" : "--");
                double tOut = hp.has("temp_out") ? hp.num("temp_out", 0)
                        : hp.num("param4", Double.NaN);
                double tIn = hp.has("temp_in") ? hp.num("temp_in", 0)
                        : hp.num("param30", Double.NaN);
                final int onoffV = (int) Math.round(st.num("onoff", -1));
                final int modeV = (int) Math.round(md);
                final double tAir = st.num("temp_air", Double.NaN);
                final double tAir2 = st.num("temp_air2", Double.NaN);
                final int fnAdd = (int) Math.round(st.num("functionadd", 0));
                ui.post(() -> {
                    tvStatus.setText("设备状态：" + (online ? "在线" : "离线"));
                    tvOnoff.setText(onoff);
                    tvMode.setText(mode);
                    tvTempOut.setText(fmtTemp(tOut));
                    tvTempIn.setText(fmtTemp(tIn));
                    devOnoff = onoffV;
                    devMode = modeV;
                    devTempAir = tAir;
                    devTempAir2 = tAir2;
                    devTempOut = tOut;
                    devFunctionAdd = fnAdd;
                    updatePowerState();
                    updateAdjustBtn();
                    updateMuteBtn();
                    updateNetBadge();
                });
            } catch (Exception ignored) {
            }
        });
    }

    private String fmtTemp(double v) {
        if (Double.isNaN(v)) return "--";
        return String.valueOf(Math.round(v)) + "℃";
    }

    // ================= 控制 =================

    private void control(String paramsJson) {
        tvCtrlMsg.setText("下发中…");
        tvCtrlMsg.setTextColor(0xFF94a3b8);
        net.execute(() -> {
            try {
                Http.Resp r = api.control(paramsJson);
                if (r.code == 401) { ui.post(this::showLogin); return; }
                Json.JObj o = Json.obj(r.body);
                final boolean ok = r.ok() && o.bool("ok", false);
                ui.post(() -> {
                    tvCtrlMsg.setText(ok ? "指令已下发" : ("失败：" + safe(o.str("error"))));
                    tvCtrlMsg.setTextColor(ok ? 0xFF22c55e : 0xFFef4444);
                    refreshDevice();
                });
            } catch (Exception e) {
                ui.post(() -> {
                    tvCtrlMsg.setText("网络错误：" + e.getMessage());
                    tvCtrlMsg.setTextColor(0xFFef4444);
                });
            }
        });
    }

    private void powerOn() {
        int mode = powerModeValue();
        int tempPos = spTemp.getSelectedItemPosition();
        if (tempPos <= 0) { Toast.makeText(this, "请先选择水温", Toast.LENGTH_SHORT).show(); return; }
        int lo = mode == 1 ? 7 : 25;
        int temp = lo + (tempPos - 1);
        String field = mode == 1 ? "temp_air" : "temp_air2";
        control("{\"onoff\":1,\"mode\":" + mode + ",\"" + field + "\":" + temp + "}");
    }

    /** 关机：设备已处于关机态时不下发，只提示 */
    private void powerOff() {
        if (devOnoff == 0) {
            Toast.makeText(this, "设备已关机", Toast.LENGTH_SHORT).show();
            return;
        }
        control("{\"onoff\":0}");
    }

    // ---- 调温：开机 + 制冷/制热模式下手动设定水温，立即下发 ----

    /** 调温按钮：未开机/模式不支持时置灰（仍可点击，点击给出提示） */
    private void updateAdjustBtn() {
        boolean ready = devOnoff == 1 && (devMode == 1 || devMode == 2);
        btnAdjustTemp.setAlpha(ready ? 1.0f : 0.5f);
        String label = "调温";
        if (devOnoff == 1 && devMode == 1 && !Double.isNaN(devTempAir)) {
            label = "调温 " + Math.round(devTempAir) + "℃";
        } else if (devOnoff == 1 && devMode == 2 && !Double.isNaN(devTempAir2)) {
            label = "调温 " + Math.round(devTempAir2) + "℃";
        }
        btnAdjustTemp.setText(label);
    }

    private void openTempAdjust() {
        if (devOnoff != 1) {
            Toast.makeText(this, "设备未开机，请先开机后再调温", Toast.LENGTH_SHORT).show();
            return;
        }
        if (devMode != 1 && devMode != 2) {
            Toast.makeText(this, "当前模式不支持调温", Toast.LENGTH_SHORT).show();
            return;
        }
        final int mode = devMode;
        final int lo = mode == 1 ? 7 : 25;
        final int hi = mode == 1 ? 24 : 55;
        final String field = mode == 1 ? "temp_air" : "temp_air2";
        double cur = mode == 1 ? devTempAir : devTempAir2;
        int curInt = Double.isNaN(cur) ? (lo + hi) / 2 : (int) Math.round(cur);
        if (curInt < lo) curInt = lo;
        if (curInt > hi) curInt = hi;

        // 原厂 App 样式的圆环旋钮
        final KnobView knob = new KnobView(this);
        knob.setRange(lo, hi);
        knob.setColors(mode == 1 ? 0xFF3590FF : 0xFFFFB268,
                mode == 1 ? 0xFFD1E8FF : 0xFFFECDCD);
        knob.setValue(curInt);
        knob.setTopText("出水温度 " + fmtTemp(devTempOut));

        int size = dp(240);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER_HORIZONTAL);
        box.setPadding(dp(16), dp(12), dp(16), 0);
        box.addView(knob, new LinearLayout.LayoutParams(size, size));

        String title = mode == 1 ? "调温（制冷）" : "调温（制热）";
        new AlertDialog.Builder(this)
                .setTitle(title)
                .setView(box)
                .setPositiveButton("立即生效", (d, w) ->
                        control("{\"" + field + "\":" + knob.getValue() + "}"))
                .setNegativeButton("取消", null)
                .show();
    }

    // ---- 静音：functionadd 位掩码，bit4(值 16) = 静音（实测固件，见 API-CONTRACT.md）----

    private static final int MUTE_BIT = 16;

    /** 静音按钮：未开机时置灰；静音中高亮为绿色 */
    private void updateMuteBtn() {
        boolean on = (devFunctionAdd & MUTE_BIT) != 0;
        boolean ready = devOnoff == 1;
        btnMute.setAlpha(ready ? 1.0f : 0.5f);
        btnMute.setText(on ? "取消静音" : "静音");
        btnMute.setBackgroundTintList(ColorStateList.valueOf(on ? 0xFF16A34A : 0xFF334155));
        btnMute.setTextColor(on ? 0xFFFFFFFF : 0xFFE2E8F0);
    }

    private void toggleMute() {
        if (devOnoff != 1) {
            Toast.makeText(this, "设备未开机，请先开机", Toast.LENGTH_SHORT).show();
            return;
        }
        // 读-改-写，避免覆盖 functionadd 上可能存在的其它位
        int next = devFunctionAdd ^ MUTE_BIT;
        control("{\"functionadd\":" + next + "}");
    }

    // ---- 下拉适配器（深色主题下保证文字可读）----
    private ArrayAdapter<String> spinnerAdapter(List<String> items) {
        ArrayAdapter<String> ad = new ArrayAdapter<String>(this,
                android.R.layout.simple_spinner_item, items) {
            @Override
            public View getView(int position, View convertView, android.view.ViewGroup parent) {
                View v = super.getView(position, convertView, parent);
                TextView tv = (TextView) v.findViewById(android.R.id.text1);
                tv.setTextColor(0xFFe2e8f0);
                return v;
            }
            @Override
            public View getDropDownView(int position, View convertView, android.view.ViewGroup parent) {
                View v = super.getDropDownView(position, convertView, parent);
                TextView tv = (TextView) v.findViewById(android.R.id.text1);
                tv.setTextColor(0xFFe2e8f0);
                tv.setBackgroundColor(0xFF1e293b);
                tv.setPadding(dp(10), dp(10), dp(10), dp(10));
                return v;
            }
        };
        ad.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item);
        return ad;
    }

    private void fillModeSpinner() {
        spMode.setAdapter(spinnerAdapter(java.util.Arrays.asList("制冷", "制热")));
        spMode.setSelection(0);
    }

    private void fillTempSelect(Spinner sp, int mode, boolean withPlaceholder) {
        int lo = mode == 1 ? 7 : 25;
        int hi = mode == 1 ? 24 : 55;
        List<String> items = new ArrayList<String>();
        if (withPlaceholder) items.add("选择水温");
        for (int t = lo; t <= hi; t++) items.add(t + "℃");
        sp.setAdapter(spinnerAdapter(items));
        if (withPlaceholder) {
            sp.setSelection(0);
        } else {
            int def = mode == 1 ? 16 : 40;
            sp.setSelection(def - lo);
        }
    }

    private int powerModeValue() {
        return spMode.getSelectedItemPosition() == 0 ? 1 : 2;
    }

    private void onPowerModeChange() {
        fillTempSelect(spTemp, powerModeValue(), true);
        updatePowerState();
    }

    private void updatePowerState() {
        int tempPos = spTemp.getSelectedItemPosition();
        boolean ready = tempPos > 0;   // 0 = 占位「选择水温」
        btnOn.setEnabled(ready);
        btnOn.setAlpha(ready ? 1.0f : 0.5f);
        // 已关机时关机键置灰，且不再下发指令；仍保留点击回调以便给出「已关机」提示，
        // 故这里只调 alpha 不用 setEnabled(false)（禁用会吞掉点击事件）
        btnOff.setAlpha(devOnoff == 0 ? 0.5f : 1.0f);
    }

    // ---- 定时任务 ----

    private void fillSchedActionSpinner() {
        spSchedAction.setAdapter(spinnerAdapter(java.util.Arrays.asList("开机", "关机")));
        spSchedAction.setSelection(0);
    }

    private void fillSchedModeSpinner() {
        // 与网页端一致：制热在前（默认制热）
        spSchedMode.setAdapter(spinnerAdapter(java.util.Arrays.asList("制热", "制冷")));
        spSchedMode.setSelection(0);
    }

    private void fillSchedTempSpinner() {
        fillTempSelect(spSchedTemp, schedModeValue(), false);
    }

    private int schedModeValue() {
        return spSchedMode.getSelectedItemPosition() == 0 ? 2 : 1;  // 0=制热 1=制冷
    }

    private void onSchedActionChange() {
        boolean on = spSchedAction.getSelectedItemPosition() == 0;
        int vis = on ? View.VISIBLE : View.GONE;
        spSchedMode.setVisibility(vis);
        spSchedTemp.setVisibility(vis);
    }

    private void loadSched() {
        net.execute(() -> {
            try {
                Http.Resp r = api.schedules();
                if (r.code == 401) { ui.post(this::showLogin); return; }
                if (!r.ok()) return;
                List<Object> arr = Json.arr(r.body);
                List<Json.JObj> list = new ArrayList<Json.JObj>();
                for (Object it : arr) if (it instanceof Json.JObj) list.add((Json.JObj) it);
                ui.post(() -> renderSched(list));
            } catch (Exception ignored) { }
        });
    }

    private void renderSched(List<Json.JObj> list) {
        schedList.removeAllViews();
        if (list.isEmpty()) {
            TextView t = new TextView(this);
            t.setText("暂无定时任务");
            t.setTextColor(0xFF64748b);
            t.setTextSize(13);
            schedList.addView(t);
            return;
        }
        for (Json.JObj s : list) {
            final String id = s.str("id");
            LinearLayout row = new LinearLayout(this);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER_VERTICAL);
            row.setPadding(0, dp(6), 0, dp(6));

            TextView tv = new TextView(this);
            tv.setText(schedDesc(s));
            tv.setTextColor(0xFFe2e8f0);
            tv.setTextSize(13);
            row.addView(tv, new LinearLayout.LayoutParams(0,
                    LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

            boolean enabled = s.bool("enabled", true);
            Button tg = new Button(this);
            tg.setText(enabled ? "停用" : "启用");
            tg.setTextSize(12);
            tg.setBackgroundTintList(android.content.res.ColorStateList.valueOf(
                    enabled ? 0xFFf59e0b : 0xFF16a34a));
            tg.setTextColor(0xFFFFFFFF);
            tg.setOnClickListener(v -> toggleSched(id));
            row.addView(tg, new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT));

            Button del = new Button(this);
            del.setText("删除");
            del.setTextSize(12);
            del.setBackgroundTintList(android.content.res.ColorStateList.valueOf(0xFFdc2626));
            del.setTextColor(0xFFFFFFFF);
            del.setOnClickListener(v -> delSched(id));
            row.addView(del, new LinearLayout.LayoutParams(
                    LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT));

            schedList.addView(row);
        }
    }

    private String schedDesc(Json.JObj s) {
        String label = s.str("label");
        String action = "on".equals(s.str("action")) ? "开机" : "关机";
        String time = s.str("time");
        String d = (label != null && !label.isEmpty() ? label : action) + " · " + time;
        double mode = s.num("mode", -1);
        if (mode == 1 || mode == 2) {
            d += " · " + (mode == 1 ? "制冷" : "制热");
            if (s.has("temp")) d += " " + Math.round(s.num("temp", 0)) + "℃";
        }
        return d;
    }

    private void pickSchedTime() {
        int h = 0, m = 0;
        String cur = etSchedTime.getText().toString().trim();
        if (cur.matches("\\d{1,2}:\\d{2}")) {
            String[] p = cur.split(":");
            h = Integer.parseInt(p[0]);
            m = Integer.parseInt(p[1]);
        }
        new TimePickerDialog(this, (tp, hh, mm) ->
                etSchedTime.setText(String.format(java.util.Locale.US, "%02d:%02d", hh, mm)),
                h, m, true).show();
    }

    private void addSched() {
        boolean on = spSchedAction.getSelectedItemPosition() == 0;
        String time = etSchedTime.getText().toString().trim();
        if (time.isEmpty()) { Toast.makeText(this, "请输入时间 HH:MM", Toast.LENGTH_SHORT).show(); return; }
        StringBuilder j = new StringBuilder();
        j.append("{\"action\":\"").append(on ? "on" : "off").append("\"");
        j.append(",\"time\":\"").append(time).append("\"");
        String mac = cfg.mac();
        j.append(",\"mac\":\"").append(mac == null ? "" : mac).append("\"");
        String label = etSchedLabel.getText().toString().trim();
        if (!label.isEmpty()) j.append(",\"label\":").append(Api.q(label));
        if (on) {
            int mode = schedModeValue();
            int lo = mode == 1 ? 7 : 25;
            int temp = lo + spSchedTemp.getSelectedItemPosition();
            j.append(",\"mode\":").append(mode);
            j.append(",\"temp\":").append(temp);
        }
        j.append("}");
        tvSchedMsg.setText("添加中…");
        tvSchedMsg.setTextColor(0xFF94a3b8);
        net.execute(() -> {
            try {
                Http.Resp r = api.addSchedule(j.toString());
                if (r.code == 401) { ui.post(this::showLogin); return; }
                Json.JObj o = Json.obj(r.body);
                final boolean ok = r.ok() && o.bool("ok", false);
                ui.post(() -> {
                    tvSchedMsg.setText(ok ? "已添加" : ("失败：" + safe(o.str("error"))));
                    tvSchedMsg.setTextColor(ok ? 0xFF22c55e : 0xFFef4444);
                    if (ok) { etSchedLabel.setText(""); loadSched(); }
                });
            } catch (Exception e) {
                ui.post(() -> {
                    tvSchedMsg.setText("网络错误：" + e.getMessage());
                    tvSchedMsg.setTextColor(0xFFef4444);
                });
            }
        });
    }

    private void delSched(String id) {
        net.execute(() -> {
            try {
                Http.Resp r = api.deleteSchedule(id);
                if (r.code == 401) { ui.post(this::showLogin); return; }
                ui.post(this::loadSched);
            } catch (Exception ignored) { }
        });
    }

    private void toggleSched(String id) {
        net.execute(() -> {
            try {
                Http.Resp r = api.toggleSchedule(id);
                if (r.code == 401) { ui.post(this::showLogin); return; }
                ui.post(this::loadSched);
            } catch (Exception ignored) { }
        });
    }

    // ================= 监控 =================

    private void setRange(long sec) {
        rangeSec = sec;
        updateRangeButtons();
        redrawCharts();
    }

    /** 按当前 rangeSec 切换时间范围按钮的高亮标签颜色 */
    private void updateRangeButtons() {
        int[] ids = {R.id.btnR1h, R.id.btnR6h, R.id.btnR12h, R.id.btnR24h};
        long[] secs = {3600, 21600, 43200, 86400};
        for (int i = 0; i < ids.length; i++) {
            Button b = findViewById(ids[i]);
            boolean on = (rangeSec == secs[i]);
            b.setBackgroundTintList(ColorStateList.valueOf(on ? 0xFF16A34A : 0xFF334155));
            b.setTextColor(on ? 0xFFFFFFFF : 0xFFE2E8F0);
        }
    }

    private void loadHistory() {
        net.execute(() -> {
            try {
                Http.Resp r = api.history();
                if (r.code == 401) { ui.post(this::showLogin); return; }
                if (!r.ok()) return;
                Json.JObj o = Json.obj(r.body);
                List<Object> list = o.list("points");
                List<Json.JObj> parsed = new ArrayList<Json.JObj>();
                for (Object it : list) {
                    if (it instanceof Json.JObj) parsed.add((Json.JObj) it);
                }
                ui.post(() -> {
                    histPts = parsed;
                    tvMonMsg.setText("共 " + parsed.size() + " 个采样点");
                    redrawCharts();
                });
            } catch (Exception ignored) {
            }
        });
    }

    private void redrawCharts() {
        long now = System.currentTimeMillis() / 1000;
        // 过滤时间范围
        List<Json.JObj> sel = new ArrayList<Json.JObj>();
        for (Json.JObj p : histPts) {
            double ts = p.num("ts", 0);
            if (rangeSec == 0 || (now - ts) <= rangeSec) sel.add(p);
        }

        // 温度图
        List<ChartView.Pt> tp = new ArrayList<ChartView.Pt>();
        for (Json.JObj p : sel) {
            double[] vals = new double[TEMP_CODES.length];
            for (int i = 0; i < TEMP_CODES.length; i++) {
                double v = p.num(TEMP_CODES[i], Double.NaN);
                if (v < -20) v = Double.NaN;   // 与网页端一致：低于 -20 视为无效
                vals[i] = v;
            }
            tp.add(new ChartView.Pt((long) p.num("ts", 0), vals));
        }
        chartTemp.setPoints(tp);

        // 功率图
        List<ChartView.Pt> pp = new ArrayList<ChartView.Pt>();
        for (Json.JObj p : sel) {
            double[] vals = new double[] {
                    p.num("power", Double.NaN),
                    p.num("power_comp", Double.NaN)
            };
            pp.add(new ChartView.Pt((long) p.num("ts", 0), vals));
        }
        chartPower.setPoints(pp);

        if (sel.size() < 2) {
            tvMonMsg.setText("该时间范围内数据不足（" + sel.size() + " 点）");
        } else {
            tvMonMsg.setText("当前范围 " + sel.size() + " 个采样点");
        }
    }

    // ================= 参数 =================

    private void refreshParams() {
        net.execute(() -> {
            try {
                Http.Resp r = api.device();
                if (r.code == 401) { ui.post(this::showLogin); return; }
                if (!r.ok()) return;
                Json.JObj d = Json.obj(r.body);
                Json.JObj hp = d.sub("host_params");
                ui.post(() -> renderParams(hp));
            } catch (Exception ignored) {
            }
        });
    }

    private void renderParams(Json.JObj hp) {
        tvPIn.setText("进水 " + tempVal(hp, "temp_in"));
        tvPOut.setText("出水 " + tempVal(hp, "temp_out"));
        tvPBox.setText("水箱 " + tempVal(hp, "temp_box"));
        tvPFreeze.setText("防冻 " + rawStr(hp, "protectfreeze"));
        tvPFault.setText("故障码 " + rawStr(hp, "device_fault"));

        paramsList.removeAllViews();
        int shown = 0;
        for (int i = 0; i < P_CODES.length; i++) {
            String key = "param" + P_CODES[i];
            if (!hp.has(key)) continue;
            double raw = hp.num(key, Double.NaN);
            if (Double.isNaN(raw)) continue;
            addParamRow(P_NAMES[i], fmtParam(i, raw));
            shown++;
        }
        if (shown == 0) {
            addParamRow("提示", "param1-35 未上报（设备上电初始化时上报一次）");
        }
        tvParamMsg.setText(shown > 0 ? "共 " + shown + " 项" : "等待设备上报…");
    }

    private void addParamRow(String name, String value) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(0, dp(7), 0, dp(7));
        paramsList.addView(row, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        TextView n = new TextView(this);
        n.setText(name);
        n.setTextColor(0xFF94a3b8);
        n.setTextSize(13);
        row.addView(n, new LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

        TextView v = new TextView(this);
        v.setText(value);
        v.setTextColor(0xFFe2e8f0);
        v.setTextSize(14);
        v.setGravity(Gravity.RIGHT);
        row.addView(v);
    }

    private String fmtParam(int idx, double raw) {
        int code = P_CODES[idx];
        if (hasEnum(code)) return enumText(code, (int) raw);
        if ("℃".equals(P_UNITS[idx]) && raw < -20) return "未接";
        long scaled = Math.round(raw * P_SCALES[idx]);
        return scaled + P_UNITS[idx];
    }

    private boolean hasEnum(int code) {
        return code == 9 || code == 10 || code == 11 || code == 12 || code == 13
                || code == 14 || code == 15 || code == 18 || code == 19 || code == 20
                || code == 34 || code == 35;
    }

    private String enumText(int code, int raw) {
        if (code == 11) {  // 风机状态
            return raw == 0 ? "关" : (raw == 1 ? "低风" : (raw == 2 ? "高风" : String.valueOf(raw)));
        }
        if (code == 18) {  // 回油状态
            return raw == 0 ? "正常" : (raw == 1 ? "回油" : String.valueOf(raw));
        }
        return raw == 0 ? "关" : (raw == 1 ? "开" : String.valueOf(raw));
    }

    private String tempVal(Json.JObj hp, String key) {
        if (!hp.has(key)) return "--";
        double v = hp.num(key, Double.NaN);
        if (Double.isNaN(v)) return "--";
        if (v < -20) return "未接";
        return String.valueOf(Math.round(v)) + "℃";
    }

    private String rawStr(Json.JObj hp, String key) {
        return hp.has(key) ? hp.str(key) : "--";
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    // ================= 设置 =================

    private void fillSettings() {
        etLan.setText(cfg.lanUrl());
        etWan.setText(cfg.wanUrl());
        etMac.setText(cfg.mac());
        cbAuto.setChecked(cfg.autoSwitch());
    }

    private void saveCfg() {
        String lan = etLan.getText().toString().trim();
        String wan = etWan.getText().toString().trim();
        String mac = etMac.getText().toString().trim();
        if (lan.isEmpty()) {
            tvSetMsg.setText("内网地址不能为空");
            tvSetMsg.setTextColor(0xFFef4444);
            return;
        }
        cfg.setLanUrl(lan);
        cfg.setWanUrl(wan);
        if (!mac.isEmpty()) cfg.setMac(mac.toUpperCase());
        cfg.setAutoSwitch(cbAuto.isChecked());
        // 保存后重新探测地址
        tvSetMsg.setText("保存中，探测地址…");
        tvSetMsg.setTextColor(0xFF94a3b8);
        net.execute(() -> {
            String base = api.pickBase();
            ui.post(() -> {
                if (base == null) {
                    tvSetMsg.setText("保存成功，但两个地址都连不上");
                    tvSetMsg.setTextColor(0xFFf59e0b);
                } else {
                    tvSetMsg.setText("保存成功，当前使用 " + base);
                    tvSetMsg.setTextColor(0xFF22c55e);
                }
                updateNetBadge();
            });
        });
    }

    private String safe(String s) { return s == null ? "未知错误" : s; }

    @Override
    protected void onDestroy() {
        super.onDestroy();
        net.shutdownNow();
    }
}
