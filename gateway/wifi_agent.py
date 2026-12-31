#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dimo-wifi-agent：宿主机 WiFi 配网执行器。

跑在 privileged + host network 的容器里，通过挂载宿主机的 dbus socket
调用宿主机的 NetworkManager(nmcli)，完成「扫描热点 / 连温控器热点 / 发配网帧 /
连回家庭 WiFi」四件事。gateway 后端通过 http://127.0.0.1:8611 转发调用。

协议（配网帧，与反编译 com.dimo.smart.heatpump 完全一致）：
  温控器进入配网模式后开 AP 热点，网关 10.10.100.254，TCP 端口 8899。
  发送：[4 字节大端 body 长度][UTF-8 JSON]
        body = {"ssid":"家庭WiFi名","pwd":"密码","code":"<32位hex>"}

接口：
  GET  /health     -> {"ok": true}
  GET  /scan       -> {"aps":[{ssid,signal,security,in_use}]}
  POST /provision  -> {"ssid":"家庭WiFi","pwd":"密码","ap_ssid":"温控器热点名(可选)","ap_pwd":"(可选)"}
                     返回分步骤结果，便于前端展示进度。
"""
import json
import os
import socket
import subprocess
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HOST = os.environ.get("DIMO_WIFI_AGENT_HOST", "127.0.0.1")
PORT = int(os.environ.get("DIMO_WIFI_AGENT_PORT", "8611"))
AP_GW = "10.10.100.254"
AP_PORT = 8899
# 温控器热点名特征前缀（逗号分隔）。汉枫 HF-LPT230 系列常见以 HF-LPT230 开头。
AP_SSID_PREFIXES = [p for p in os.environ.get("DIMO_AP_PREFIX", "HF-LPT230").split(",") if p]


def _sh(cmd, timeout=60):
    """跑 shell 命令，返回 (returncode, stdout, stderr)。"""
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except Exception as e:  # noqa: BLE001
        return -1, "", str(e)


def scan_wifi(rescan=False):
    flag = " rescan yes" if rescan else ""
    rc, out, err = _sh(f"nmcli -t -f IN-USE,SSID,SIGNAL,SECURITY dev wifi list{flag}")
    if rc != 0:
        return {"error": err or out or "scan failed", "aps": []}
    aps = []
    for line in out.splitlines():
        if not line:
            continue
        parts = line.split(":")
        if len(parts) < 3:
            continue
        in_use = parts[0] == "*"
        signal = parts[-2]
        security = parts[-1]
        ssid = ":".join(parts[1:-2])
        aps.append({
            "ssid": ssid,
            "signal": int(signal) if signal.isdigit() else 0,
            "security": security,
            "in_use": in_use,
        })
    # 按信号强度降序
    aps.sort(key=lambda a: a["signal"], reverse=True)
    return {"aps": aps}


def connect_wifi(ssid, pwd=None, timeout=45):
    """连一个 WiFi。open 热点 pwd 传 None。"""
    if pwd:
        cmd = f"nmcli dev wifi connect '{ssid}' password '{pwd}'"
    else:
        cmd = f"nmcli dev wifi connect '{ssid}'"
    return _sh(cmd, timeout=timeout)


def send_frame(ssid, pwd):
    """向温控器 AP 发送配网帧，返回 (ok, reply_text)。"""
    code = uuid.uuid4().hex
    body = json.dumps(
        {"ssid": ssid, "pwd": pwd, "code": code},
        ensure_ascii=False, separators=(",", ":"),
    ).encode("utf-8")
    frame = len(body).to_bytes(4, "big") + body
    with socket.create_connection((AP_GW, AP_PORT), timeout=10) as s:
        s.sendall(frame)
        s.settimeout(5)
        try:
            return True, s.recv(4096).decode("utf-8", "replace")
        except socket.timeout:
            return True, ""


def provision(body):
    home_ssid = str(body.get("ssid") or "").strip()
    home_pwd = str(body.get("pwd") or "")
    ap_ssid = str(body.get("ap_ssid") or "").strip()
    ap_pwd = body.get("ap_pwd") or None
    steps = []

    if not home_ssid:
        return {"ok": False, "error": "缺少家庭 WiFi 名 ssid", "steps": steps}

    # 1. 定位温控器热点
    if not ap_ssid:
        scan = scan_wifi(rescan=True)
        aps = scan.get("aps", [])
        for ap in aps:
            for pfx in AP_SSID_PREFIXES:
                if ap["ssid"].startswith(pfx):
                    ap_ssid = ap["ssid"]
                    break
            if ap_ssid:
                break
        if not ap_ssid:
            return {"ok": False,
                    "error": "未找到温控器热点，请确认温控器已进入配网模式（开热点）",
                    "steps": steps, "scan": scan}
        steps.append({"stage": "locate_ap", "ok": True, "detail": f"自动识别温控器热点: {ap_ssid}"})
    else:
        steps.append({"stage": "locate_ap", "ok": True, "detail": f"使用指定热点: {ap_ssid}"})

    # 2. 连温控器热点
    rc, out, err = connect_wifi(ap_ssid, ap_pwd)
    if rc != 0:
        steps.append({"stage": "connect_ap", "ok": False, "detail": err or out})
        return {"ok": False, "error": f"连接温控器热点失败: {err or out}",
                "ap_ssid": ap_ssid, "steps": steps}
    steps.append({"stage": "connect_ap", "ok": True, "detail": f"已连上 {ap_ssid}"})

    # 3. 等网络就绪后发配网帧
    time.sleep(3)
    try:
        ok, reply = send_frame(home_ssid, home_pwd)
    except OSError as e:
        steps.append({"stage": "send_frame", "ok": False, "detail": str(e)})
        return {"ok": False, "error": f"发送配网帧失败: {e}", "ap_ssid": ap_ssid, "steps": steps}
    steps.append({"stage": "send_frame", "ok": ok,
                  "detail": f"已发送家庭 WiFi 配置 (reply={reply[:80] or '无回包'})"})

    # 4. 连回家庭 WiFi
    rc, out, err = connect_wifi(home_ssid, home_pwd or None)
    if rc != 0:
        steps.append({"stage": "reconnect_home", "ok": False, "detail": err or out})
    else:
        steps.append({"stage": "reconnect_home", "ok": True, "detail": f"已连回家庭 WiFi {home_ssid}"})

    return {"ok": ok, "ap_ssid": ap_ssid, "home_ssid": home_ssid, "steps": steps}


def _resp(h, obj, code=200):
    b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    h.send_response(code)
    h.send_header("Content-Type", "application/json; charset=utf-8")
    h.send_header("Content-Length", str(len(b)))
    h.end_headers()
    h.wfile.write(b)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _body(self):
        n = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(n) if n else b"{}"
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {}

    def do_GET(self):
        path = urlparse(self.path).path.strip("/")
        if path == "health":
            return _resp(self, {"ok": True})
        if path == "scan":
            return _resp(self, scan_wifi(rescan="rescan" in self.path))
        return _resp(self, {"error": "not found"}, 404)

    def do_POST(self):
        path = urlparse(self.path).path.strip("/")
        if path != "provision":
            return _resp(self, {"error": "not found"}, 404)
        body = self._body()
        return _resp(self, provision(body))


if __name__ == "__main__":
    print(f"[wifi-agent] listening on {HOST}:{PORT}, AP prefixes={AP_SSID_PREFIXES}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
