package com.dimo.app;

import android.content.Context;
import android.content.SharedPreferences;

/**
 * 配置存储：内网/外网地址、当前生效地址、token、设备 MAC、是否自动切换。
 */
public class Config {

    private static final String SP = "dimo_cfg";
    private static final String K_LAN = "lan_url";
    private static final String K_WAN = "wan_url";
    private static final String K_ACTIVE = "active_url";   // 当前生效地址
    private static final String K_IS_WAN = "is_wan";       // 当前是否在用外网
    private static final String K_TOKEN = "token";
    private static final String K_MAC = "mac";
    private static final String K_AUTO = "auto_switch";
    private static final String K_USER = "user";

    public static final String DEFAULT_LAN = "http://192.168.1.100:8610";
    public static final String DEFAULT_MAC = "AABBCCDDEEFF";

    private final SharedPreferences sp;

    public Config(Context ctx) {
        sp = ctx.getApplicationContext().getSharedPreferences(SP, Context.MODE_PRIVATE);
    }

    public String lanUrl() { return sp.getString(K_LAN, DEFAULT_LAN); }
    public void setLanUrl(String v) { sp.edit().putString(K_LAN, v).apply(); }

    public String wanUrl() { return sp.getString(K_WAN, ""); }
    public void setWanUrl(String v) { sp.edit().putString(K_WAN, v).apply(); }

    public String activeUrl() { return sp.getString(K_ACTIVE, lanUrl()); }
    public void setActiveUrl(String v) { sp.edit().putString(K_ACTIVE, v).apply(); }

    public boolean isWan() { return sp.getBoolean(K_IS_WAN, false); }
    public void setWan(boolean v) { sp.edit().putBoolean(K_IS_WAN, v).apply(); }

    public String token() { return sp.getString(K_TOKEN, ""); }
    public void setToken(String v) { sp.edit().putString(K_TOKEN, v).apply(); }

    public String mac() { return sp.getString(K_MAC, DEFAULT_MAC); }
    public void setMac(String v) { sp.edit().putString(K_MAC, v).apply(); }

    public boolean autoSwitch() { return sp.getBoolean(K_AUTO, true); }
    public void setAutoSwitch(boolean v) { sp.edit().putBoolean(K_AUTO, v).apply(); }

    public String user() { return sp.getString(K_USER, "admin"); }
    public void setUser(String v) { sp.edit().putString(K_USER, v).apply(); }
}
