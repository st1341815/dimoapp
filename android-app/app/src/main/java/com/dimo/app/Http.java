package com.dimo.app;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * 极简 HTTP 客户端：只用 HttpURLConnection（零依赖），同步阻塞，需在后台线程调用。
 */
public class Http {

    public static class Resp {
        public int code;
        public String body;
        public Resp(int c, String b) { code = c; body = b; }
        public boolean ok() { return code >= 200 && code < 300; }
    }

    public static Resp get(String url, String token, int timeoutMs) throws IOException {
        return request("GET", url, null, token, timeoutMs);
    }

    public static Resp post(String url, String json, String token, int timeoutMs) throws IOException {
        return request("POST", url, json, token, timeoutMs);
    }

    public static Resp delete(String url, String token, int timeoutMs) throws IOException {
        return request("DELETE", url, null, token, timeoutMs);
    }

    private static Resp request(String method, String urlStr, String json, String token, int timeoutMs)
            throws IOException {
        HttpURLConnection conn = null;
        try {
            URL url = new URL(urlStr);
            conn = (HttpURLConnection) url.openConnection();
            conn.setRequestMethod(method);
            conn.setConnectTimeout(timeoutMs);
            conn.setReadTimeout(timeoutMs);
            conn.setUseCaches(false);
            if (token != null && !token.isEmpty()) {
                conn.setRequestProperty("Authorization", "Bearer " + token);
            }
            if (json != null) {
                conn.setDoOutput(true);
                conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                byte[] data = json.getBytes(StandardCharsets.UTF_8);
                conn.setFixedLengthStreamingMode(data.length);
                try (OutputStream os = conn.getOutputStream()) {
                    os.write(data);
                    os.flush();
                }
            }
            int code = conn.getResponseCode();
            InputStream is = code >= 400 ? conn.getErrorStream() : conn.getInputStream();
            String body = readAll(is);
            return new Resp(code, body);
        } finally {
            if (conn != null) conn.disconnect();
        }
    }

    private static String readAll(InputStream is) throws IOException {
        if (is == null) return "";
        StringBuilder sb = new StringBuilder();
        try (BufferedReader br = new BufferedReader(
                new InputStreamReader(is, StandardCharsets.UTF_8))) {
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
        }
        return sb.toString();
    }
}
