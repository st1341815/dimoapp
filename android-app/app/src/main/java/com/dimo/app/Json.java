package com.dimo.app;

/**
 * 极简 JSON 工具（只做解析，不引三方库）。
 * 用法：JSONObject o = JSON.parseObj(s); o.str("a"); o.opt("b");
 * 只实现我们需要的：解析对象/数组/字符串/数字/布尔/null。
 */
public class Json {

    public static class JSONException extends RuntimeException {
        public JSONException(String m) { super(m); }
    }

    /** 通用解析入口：返回 Map<String,Object> / List<Object> / String / Double / Boolean / null */
    public static Object parse(String s) {
        if (s == null) return null;
        Parser p = new Parser(s);
        p.skipWs();
        Object v = p.value();
        return v;
    }

    public static JObj obj(String s) {
        Object v = parse(s);
        if (v instanceof JObj) return (JObj) v;
        return new JObj(new java.util.LinkedHashMap<String, Object>());
    }

    public static java.util.List<Object> arr(String s) {
        Object v = parse(s);
        if (v instanceof java.util.List) {
            @SuppressWarnings("unchecked")
            java.util.List<Object> l = (java.util.List<Object>) v;
            return l;
        }
        return new java.util.ArrayList<Object>();
    }

    /** 对象包装：提供类型安全的取值 */
    public static class JObj {
        public final java.util.Map<String, Object> m;
        public JObj(java.util.Map<String, Object> m) { this.m = m; }

        public boolean has(String k) { return m.containsKey(k); }

        public Object get(String k) { return m.get(k); }

        public String str(String k) {
            Object v = m.get(k);
            if (v == null) return null;
            if (v instanceof String) return (String) v;
            if (v instanceof Double) {
                double d = (Double) v;
                if (d == Math.floor(d) && !Double.isInfinite(d)) return String.valueOf((long) d);
                return String.valueOf(d);
            }
            return String.valueOf(v);
        }

        public double num(String k, double def) {
            Object v = m.get(k);
            if (v instanceof Double) return (Double) v;
            if (v instanceof String) {
                try { return Double.parseDouble((String) v); } catch (Exception e) { return def; }
            }
            return def;
        }

        public boolean bool(String k, boolean def) {
            Object v = m.get(k);
            if (v instanceof Boolean) return (Boolean) v;
            return def;
        }

        public JObj sub(String k) {
            Object v = m.get(k);
            if (v instanceof JObj) return (JObj) v;
            return new JObj(new java.util.LinkedHashMap<String, Object>());
        }

        public java.util.List<Object> list(String k) {
            Object v = m.get(k);
            if (v instanceof java.util.List) {
                @SuppressWarnings("unchecked")
                java.util.List<Object> l = (java.util.List<Object>) v;
                return l;
            }
            return new java.util.ArrayList<Object>();
        }
    }

    private static class Parser {
        final String s;
        int i = 0;
        Parser(String s) { this.s = s; }

        void skipWs() {
            while (i < s.length()) {
                char c = s.charAt(i);
                if (c == ' ' || c == '\n' || c == '\r' || c == '\t') i++;
                else break;
            }
        }

        Object value() {
            skipWs();
            if (i >= s.length()) return null;
            char c = s.charAt(i);
            if (c == '{') return object();
            if (c == '[') return array();
            if (c == '"') return string();
            if (c == 't' || c == 'f') return bool();
            if (c == 'n') { i += 4; return null; }
            return number();
        }

        Object object() {
            java.util.Map<String, Object> m = new java.util.LinkedHashMap<String, Object>();
            i++; // {
            skipWs();
            if (i < s.length() && s.charAt(i) == '}') { i++; return new JObj(m); }
            while (i < s.length()) {
                skipWs();
                String k = string();
                skipWs();
                if (i < s.length() && s.charAt(i) == ':') i++;
                Object v = value();
                m.put(k, v);
                skipWs();
                if (i < s.length() && s.charAt(i) == ',') { i++; continue; }
                if (i < s.length() && s.charAt(i) == '}') { i++; break; }
                break;
            }
            return new JObj(m);
        }

        Object array() {
            java.util.List<Object> l = new java.util.ArrayList<Object>();
            i++; // [
            skipWs();
            if (i < s.length() && s.charAt(i) == ']') { i++; return l; }
            while (i < s.length()) {
                l.add(value());
                skipWs();
                if (i < s.length() && s.charAt(i) == ',') { i++; continue; }
                if (i < s.length() && s.charAt(i) == ']') { i++; break; }
                break;
            }
            return l;
        }

        String string() {
            StringBuilder sb = new StringBuilder();
            i++; // "
            while (i < s.length()) {
                char c = s.charAt(i++);
                if (c == '"') break;
                if (c == '\\') {
                    if (i >= s.length()) break;
                    char e = s.charAt(i++);
                    switch (e) {
                        case 'n': sb.append('\n'); break;
                        case 't': sb.append('\t'); break;
                        case 'r': sb.append('\r'); break;
                        case 'b': sb.append('\b'); break;
                        case 'f': sb.append('\f'); break;
                        case 'u':
                            if (i + 4 <= s.length()) {
                                String hex = s.substring(i, i + 4);
                                i += 4;
                                try { sb.append((char) Integer.parseInt(hex, 16)); }
                                catch (Exception ex) { }
                            }
                            break;
                        default: sb.append(e);
                    }
                } else {
                    sb.append(c);
                }
            }
            return sb.toString();
        }

        Object bool() {
            if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
            i += 5;
            return Boolean.FALSE;
        }

        Object number() {
            int start = i;
            while (i < s.length()) {
                char c = s.charAt(i);
                if ((c >= '0' && c <= '9') || c == '-' || c == '+' || c == '.' || c == 'e' || c == 'E') i++;
                else break;
            }
            String t = s.substring(start, i);
            try { return Double.valueOf(t); } catch (Exception e) { return null; }
        }
    }
}
