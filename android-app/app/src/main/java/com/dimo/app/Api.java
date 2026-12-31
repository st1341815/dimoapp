package com.dimo.app;

import android.content.Context;

import java.io.IOException;

/**
 * 双地址客户端：内网优先，失败自动切外网；外网也不通就报错。
 *
 * 切换策略（可被设置页的「自动切换」开关关闭）：
 *   1. 先试当前 activeUrl（上次成功的地址）
 *   2. 失败则依次试 lan、wan（顺序：active → lan → wan）
 *   3. 成功的地址写回 activeUrl，并记录 isWan 供 UI 显示徽标
 *
 * 线程：所有方法阻塞，必须在后台线程调用。
 */
public class Api {

    public static final int TIMEOUT = 6000;

    private final Config cfg;

    public Api(Context ctx) {
        this.cfg = new Config(ctx);
    }

    public Config config() { return cfg; }

    /** 探测地址是否可达（/api/health 不需要 token） */
    public boolean ping(String baseUrl) {
        if (baseUrl == null || baseUrl.trim().isEmpty()) return false;
        try {
            Http.Resp r = Http.get(trim(baseUrl) + "/api/health", null, 3000);
            return r.ok();
        } catch (IOException e) {
            return false;
        }
    }

    /** 尝试所有候选地址，返回第一个 ping 通的；都不通则返回 null */
    public String pickBase() {
        String[] cands = candidates();
        for (String u : cands) {
            if (ping(u)) {
                cfg.setActiveUrl(trim(u));
                cfg.setWan(trim(u).equals(trim(cfg.wanUrl())) && !trim(cfg.wanUrl()).isEmpty());
                return trim(u);
            }
        }
        return null;
    }

    private String[] candidates() {
        String active = trim(cfg.activeUrl());
        String lan = trim(cfg.lanUrl());
        String wan = trim(cfg.wanUrl());
        java.util.LinkedHashSet<String> set = new java.util.LinkedHashSet<String>();
        if (!active.isEmpty()) set.add(active);
        if (!lan.isEmpty()) set.add(lan);
        if (!wan.isEmpty()) set.add(wan);
        return set.toArray(new String[0]);
    }

    private static String trim(String s) {
        if (s == null) return "";
        s = s.trim();
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    /** 带自动切换的请求：返回响应，或抛 IOException */
    public Http.Resp request(String method, String path, String jsonBody) throws IOException {
        String base = cfg.activeUrl();
        String[] cands = candidates();
        IOException last = null;
        for (String u : cands) {
            String url = trim(u) + path;
            try {
                Http.Resp r;
                if ("POST".equals(method)) r = Http.post(url, jsonBody, cfg.token(), TIMEOUT);
                else if ("DELETE".equals(method)) r = Http.delete(url, cfg.token(), TIMEOUT);
                else r = Http.get(url, cfg.token(), TIMEOUT);
                // 成功后更新 active
                if (!trim(u).equals(trim(cfg.activeUrl()))) {
                    cfg.setActiveUrl(trim(u));
                    cfg.setWan(trim(u).equals(trim(cfg.wanUrl())) && !trim(cfg.wanUrl()).isEmpty());
                }
                return r;
            } catch (IOException e) {
                last = e;
                // 自动切换：试下一个候选地址
            }
        }
        throw last != null ? last : new IOException("no reachable server");
    }

    // ---- 业务接口 ----

    public Http.Resp login(String user, String pwd) throws IOException {
        String json = "{\"username\":" + q(user) + ",\"password\":" + q(pwd) + "}";
        return request("POST", "/api/login", json);
    }

    public Http.Resp device() throws IOException {
        return request("GET", "/api/devices/" + cfg.mac(), null);
    }

    public Http.Resp control(String paramsJson) throws IOException {
        return request("POST", "/api/devices/" + cfg.mac() + "/control", paramsJson);
    }

    public Http.Resp history() throws IOException {
        return request("GET", "/api/history/" + cfg.mac(), null);
    }

    public Http.Resp schedules() throws IOException {
        return request("GET", "/api/schedules", null);
    }

    public Http.Resp addSchedule(String json) throws IOException {
        return request("POST", "/api/schedules", json);
    }

    public Http.Resp deleteSchedule(String id) throws IOException {
        return request("DELETE", "/api/schedules/" + id, null);
    }

    public Http.Resp toggleSchedule(String id) throws IOException {
        return request("POST", "/api/schedules/" + id + "/toggle", null);
    }

    /** JSON 字符串字面量转义 */
    public static String q(String s) {
        if (s == null) return "\"\"";
        StringBuilder sb = new StringBuilder("\"");
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default:
                    if (c < 0x20) sb.append(String.format("\\u%04x", (int) c));
                    else sb.append(c);
            }
        }
        return sb.append("\"").toString();
    }
}
