#!/usr/bin/env python3
"""dimo-gateway：迪莫热泵本地网关（Phase 1 — 控制闭环）。

职责：
  1. MQTT client — 订阅设备上行 /{PK}/+/upraw/post，给心跳回 ack 保活（接管 responder.py）
  2. 协议编解码 — 上行 thing.event.post 解码；下行 thing.service.post 编码
  3. 状态缓存   — 内存 dict，以设备上行为唯一权威（single source of truth）
  4. REST API   — 查询设备/状态、下发控制（标准库 http.server，零额外依赖）

协议要点（已逆向）：
  下行 topic:  /{PK}/{MAC}/service/post
     payload:  {"id":"<8位数字>","version":"1.0","method":"thing.service.post","params":{...}}
     有效下行字段: onoff(0/1开关) mode(1制冷/2制热) temp_air temp_air2 temp_water functionadd
      注意: dmodel 是参数表里的恒0配置字段，不是运行模式，不要作为控制字段下发

已真机验证（2026-12-30，HF-LPT230）：
  onoff: {"onoff":1/0} 真实开关机有效
  mode : {"mode":1} 制冷 / {"mode":2} 制热 双向有效（设备只支持这两种，5/6/7 热水无效）
  temp_air : 制冷设定水温（范围 7-24℃）
  temp_air2: 制热设定水温（范围 25-55℃）
  temp_set / temp_water: 下发均不改变制冷温度，暂不可作设定字段
设备对下行会回报完整运行状态（实测下发 functionadd=0 触发 {"mode","onoff","temp_water",...} 回报），
可据此在重启后回填 state。
  上行 topic:  /{PK}/{MAC}/upraw/post
     payload:  {"id":"...","version":"1.0","method":"thing.event.post","params":{...}}
     三类 params:
       心跳    {"device_version":"LWC08-A.V01.01-03"}   -> 需回 ack，否则设备 42s 重连
       状态    {"mode":2,"onoff":0,"functionadd":0,"temp_air":7,...}
       参数表  {"dmodel":0,"drange":0,...,"paramnum":35,"unknow":0}

依赖：paho-mqtt（其余全标准库）
"""
import base64
import datetime
import json
import os
import random
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import paho.mqtt.client as mqtt

import notify  # 推送通知渠道（可插拔，见 notify.py）

# ---- 配置（可用环境变量覆盖） ----
PK = os.environ.get("DIMO_PK", "LWC080000")
BROKER_HOST = os.environ.get("DIMO_BROKER_HOST", "127.0.0.1")
BROKER_PORT = int(os.environ.get("DIMO_BROKER_PORT", "1883"))
# 设备失联兜底：MQTT 无上行但 HTTP 可达时，通过 HF-LPT230 Web 接口触发模块重启重连。
# DIMO_DEVICE_IP 可填 "192.168.1.132" 或 "AABBCCDDEEFF=192.168.1.132"；留空则按 MAC 从 ARP 表自动解析。
DEVICE_IPS = os.environ.get("DIMO_DEVICE_IP", "")
DEVICE_RECOVER_ENABLED = os.environ.get("DIMO_DEVICE_RECOVER", "1") == "1"
DEVICE_OFFLINE_TIMEOUT = int(os.environ.get("DIMO_DEVICE_OFFLINE_TIMEOUT", "180"))  # 秒
_recover_last = {}   # mac -> 上次尝试 HTTP 重启的时间戳（限流）
# 静默探活：设备固件在待机时会把周期上行节流（实测静默 70~390s），但应答式上行仍即时返回。
# 所以「N 秒没有任何上行」不等于掉线，先用无害查询探一次，有应答就刷新 last_seen_ts；
# 只有探活也没应答（连续失败）才继续走向离线判定。
PROBE_AFTER = int(os.environ.get("DIMO_PROBE_AFTER", "60"))      # 静默多久开始探活（秒）
PROBE_COOLDOWN = int(os.environ.get("DIMO_PROBE_COOLDOWN", "30"))  # 两次探活的最小间隔（秒）
PROBE_FAILS = int(os.environ.get("DIMO_PROBE_FAILS", "2"))       # 连续失败几次才不再刷新 last_seen_ts
_probe_state = {}    # mac -> {"last_try": ts, "fails": n}
# 离线判定前再确认设备 HTTP 是否可达：可达 = 模组和网络都在，只是 MQTT 上行没来，
# 这种情况不推送「掉线」（误报），只打日志。
OFFLINE_HTTP_CHECK = os.environ.get("DIMO_OFFLINE_HTTP_CHECK", "1") == "1"
# WiFi 配网 agent（privileged 容器，负责 nmcli 操作），gateway 通过 host network 的 127.0.0.1 转发调用
WIFI_AGENT = os.environ.get("DIMO_WIFI_AGENT", "http://127.0.0.1:8611")
HEARTBEAT_FIELD = "device_version"
TOPIC_UP = f"/{PK}/+/upraw/post"
TOPIC_DOWN_TMPL = f"/{PK}/{{mac}}/service/post"

_lock = threading.RLock()  # 可重入锁：_send 的 with _lock 内会再调 _get_dev（其内部也有锁）
devices = {}    # mac(upper) -> {state, online, last_seen, last_heartbeat}
last_ctrl = {}  # mac -> {at, params}

START_TS = time.time()


# ---- Home Assistant MQTT Discovery 配置 ----
HA_ENABLED = os.environ.get("DIMO_HA_ENABLED", "1") == "1"
HA_PREFIX = os.environ.get("DIMO_HA_PREFIX", "homeassistant")   # HA 的 discovery_prefix
HA_STATE_TMPL = "dimo/hp/{mac}/state"                           # 状态 JSON（retained）
HA_CMD_TMPL = "dimo/hp/{mac}/set/{field}"                       # HA -> gateway 命令
HA_CMD_TOPIC = "dimo/hp/+/set/#"                                # gateway 订阅的命令通配

# ---- Web 控制台登录鉴权 ----
AUTH_USER = os.environ.get("DIMO_USER", "admin")    # 默认账号，可用环境变量覆盖
AUTH_PASS = os.environ.get("DIMO_PASS", "changeme")  # 默认密码，可用环境变量覆盖
_sessions = {}        # token -> account（内存会话，网关重启后失效）
_auth_lock = threading.Lock()


# ================= MQTT 层 =================
def _new_id():
    return str(random.randint(10000000, 99999999))


def _now():
    """返回北京时间（固定 +8，不依赖容器时区）。"""
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=8)).strftime("%Y-%m-%d %H:%M:%S")


def _get_dev(mac):
    with _lock:
        return devices.setdefault(mac, {"state": {}, "online": False,
                                       "last_seen": "", "last_heartbeat": "",
                                       "param_table": {}, "host_params": {}})


def _touch(mac, online=True, field="last_seen"):
    d = _get_dev(mac)
    d[field] = _now()
    d["online"] = online
    d["last_seen_ts"] = time.time()   # 数值时间戳，离线看门狗用它算超时


# 参数表特征字段（设备「配置参数」，dmodel 恒 0，与开关/模式状态无关）
PARAM_TABLE_KEYS = {"paramnum", "tempmax1", "tempmin1", "tempdegree", "drange", "tempmax2", "tempmin2"}

# 主机运行参数特征字段（上电/重连初始化窗口一次性上报，稳态后不再报）
HOST_PARAM_KEYS = {f"param{i}" for i in range(1, 36)}                    # param1..35 主机参数
HOST_TEMP_KEYS = {"temp_in", "temp_out", "temp_box", "protectfreeze"}    # 水路温度 + 防冻
HOST_HISTORY_KEYS = {f"history{i}" for i in range(1, 21)} | {"device_fault"}  # 历史记录 + 故障码
HOST_RUN_KEYS = HOST_PARAM_KEYS | HOST_TEMP_KEYS | HOST_HISTORY_KEYS

# 类型归一化：设备固件对字段类型敏感（onoff 只认数字 1，字符串 "1" 开不了机）
INT_CODES = {"onoff", "mode", "functionadd", "dmodel", "drange", "tempdegree"}
NUM_CODES = {"temp_air", "temp_air2", "temp_water", "temp_in", "temp_out", "temp_set"}


def norm_val(code, val):
    if code in INT_CODES:
        try:
            return int(float(val))
        except Exception:
            return val
    if code in NUM_CODES:
        try:
            f = float(val)
            return int(f) if f == int(f) else f
        except Exception:
            return val
    return val


def _merge_state(mac, params):
    """运行状态上行是权威，合并进 state（参数表绝不回写 onoff/mode）。"""
    d = _get_dev(mac)
    d["state"].update(params)
    d["state"]["_ts"] = _now()
    d["online"] = True
    d["last_seen"] = _now()
    d["last_seen_ts"] = time.time()
    _publish_ha_state(mac)
    _persist()


def _save_params(mac, params):
    """参数表上行单独存快照，绝不污染运行状态。"""
    d = _get_dev(mac)
    d["param_table"] = params
    d["online"] = True
    d["last_seen"] = _now()
    d["last_seen_ts"] = time.time()


def _decode_i16(v):
    """int16 补码解码：0x8000~0xFFFF 视为负数（如 65506→-30）。"""
    if isinstance(v, int) and v > 32767:
        return v - 65536
    return v


def _save_host_params(mac, params):
    """主机运行参数上行（param1-35 / 水路温度 / 历史故障）单独存快照，int16 补码解码。

    与 _merge_state（运行状态）和 _save_params（配置参数表）三者分离，互不污染。
    """
    d = _get_dev(mac)
    hp = d.setdefault("host_params", {})
    decoded = {}
    for k, v in params.items():
        if k == "unknow":
            continue  # 冗余占位字段，丢弃
        val = _decode_i16(v)
        hp[k] = val
        decoded[k] = val
    hp["_ts"] = _now()
    d["online"] = True
    d["last_seen"] = _now()
    d["last_seen_ts"] = time.time()
    print(f"[gw] 主机参数上行 {mac}: {json.dumps(decoded, ensure_ascii=False)[:220]}", flush=True)
    _publish_ha_state(mac)
    _record_history(mac, decoded)
    _track_run(mac, decoded)
    _persist()


# ---- 温度历史序列（SQLite 持久化，跨重启长期保存，供「系统监控」页曲线与后续分析）----
HIST_INTERVAL = 60   # 历史采样间隔（秒）：同一设备两次采样至少隔 60 秒
TEMP_CODES = ["param3", "param4", "param5", "param6", "param7",
              "param23", "param24", "param27", "param28", "param29", "param30", "param33"]
POWER_FACTOR = 0.95   # 主机有功功率的功率因数假设（设备带 PFC，PF≈0.95）
COMP_RATIO = 0.90     # 压缩机功率 ≈ 主机功率 × 0.9（占比法近似）
hist_cur = {}      # mac -> 当前快照（合并最近值，保证曲线连续）
hist_last_ts = {}  # mac -> 上次落盘采样时间戳（时间闸用）
cur_voltage = 230.0   # 输入电压（param17×10），默认 230V


def _record_history(mac, hp):
    """把温度/功率字段合并进历史序列（每次主机参数上行追加一个采样点，落盘 SQLite）。"""
    global cur_voltage
    mac = mac.upper()
    cur = hist_cur.setdefault(mac, {})
    changed = False
    for code in TEMP_CODES:
        v = hp.get(code)
        if v is not None:
            cur[code] = v
            changed = True
    # 输入电压（param17 原始值×10），基本恒定，缓存供功率计算
    if hp.get("param17") is not None:
        cur_voltage = hp["param17"] * 10
    # 主机/压缩机功率（收到输入电流 param16 时计算）
    if hp.get("param16") is not None:
        p_host = cur_voltage * hp["param16"] * POWER_FACTOR
        cur["power"] = round(p_host, 1)
        cur["power_comp"] = round(p_host * COMP_RATIO, 1)
        changed = True
    if not changed:
        return
    now = time.time()
    # 时间闸：设备一次上报会拆成多条 MQTT 消息（param1-16 / 17-32 / 33-35），
    # 若每条都追加采样点，历史序列会混入 0.2s 级的密集点，曲线变成竖线+断崖。
    # 这里保证两次采样至少隔 HIST_INTERVAL 秒，期间的上报只更新 cur 快照。
    if now - hist_last_ts.get(mac, 0) < HIST_INTERVAL:
        return
    hist_last_ts[mac] = now
    _db_add_history(mac, now, dict(cur))


# ---- 压缩机/水泵 启停记录（SQLite 持久化，跨重启长期保存；active 态仍在内存）----
run_track = {}      # mac -> {"comp": {on,start,start_str}, "pump": {...}}（已完成的 run 落盘 runlog 表）


def _track_run(mac, hp):
    """检测 param1(压缩机频率)/param9(水泵状态) 的 0↔非0 跃变，记录启停区间。

    压缩机：param1>0 视为运行，param1==0 视为停止。
    水泵：  param9==1 视为运行，param9==0 视为停止。
    """
    mac = mac.upper()
    rec = run_track.setdefault(mac, {
        "comp": {"on": False, "start": None, "start_str": ""},
        "pump": {"on": False, "start": None, "start_str": ""},
    })
    now = time.time()
    now_str = _now()

    def _edge(key, dev_name, is_on):
        st = rec[key]
        if is_on and not st["on"]:
            st["on"] = True
            st["start"] = now
            st["start_str"] = now_str
        elif (not is_on) and st["on"]:
            st["on"] = False
            _db_add_runlog(mac, dev_name, st["start"], now,
                           st["start_str"], now_str, int(now - st["start"]))

    if "param1" in hp:
        _edge("comp", "压缩机", hp["param1"] > 0)
    if "param9" in hp:
        _edge("pump", "水泵", hp["param9"] == 1)


def _on_connect(client, userdata, flags, rc):
    print(f"[gw] mqtt connected rc={rc}", flush=True)
    client.subscribe(TOPIC_UP, qos=0)
    print(f"[gw] subscribed {TOPIC_UP}", flush=True)
    if HA_ENABLED:
        client.subscribe(HA_CMD_TOPIC, qos=0)
        print(f"[gw] subscribed {HA_CMD_TOPIC} (HA)", flush=True)


def _on_disconnect(client, userdata, rc):
    print(f"[gw] mqtt disconnected rc={rc}", flush=True)


def _on_message(client, userdata, msg):
    parts = [p for p in msg.topic.split("/") if p]
    # HA 命令 topic：dimo/hp/{mac}/set/{field}
    if HA_ENABLED and len(parts) == 5 and parts[0] == "dimo" and parts[1] == "hp" and parts[3] == "set":
        _handle_ha_command(parts, msg.payload)
        return
    if len(parts) < 3 or parts[-1] != "post":
        return
    mac = parts[1].upper()
    raw = msg.payload.decode("utf-8", "replace")
    try:
        j = json.loads(raw)
    except Exception:
        print(f"[gw] 非 JSON 上行 {msg.topic} {raw[:200]}", flush=True)
        return

    method = j.get("method")
    params = j.get("params") or {}

    if method == "thing.event.post":
        # 对所有上行回 ack（设备依赖 ack 维持上报；只回心跳会导致状态上报逐渐停止）
        ack = {"id": j.get("id"), "version": "1.0", "code": 200, "msg": "success"}
        client.publish(TOPIC_DOWN_TMPL.format(mac=mac), json.dumps(ack, ensure_ascii=False), qos=0)
        if set(params.keys()) == {HEARTBEAT_FIELD}:  # 心跳
            _touch(mac, field="last_heartbeat")
            return
        if set(params.keys()) & PARAM_TABLE_KEYS:
            _save_params(mac, params)  # 参数表 -> 只存快照，不回写状态
            print(f"[gw] 参数表上行 {mac}: {json.dumps(params, ensure_ascii=False)[:220]}", flush=True)
        elif set(params.keys()) & HOST_RUN_KEYS:
            _save_host_params(mac, params)  # 主机运行参数 -> 单独快照 + 补码解码
        else:
            _merge_state(mac, params)  # 运行状态
            print(f"[gw] 状态上行 {mac}: {json.dumps(params, ensure_ascii=False)[:220]}", flush=True)
        return

    if method == "thing.property.post":
        bind = params.get("bindKey") or params.get("bind_key")
        print(f"[gw] 配网上行 {mac} bindKey={bind}", flush=True)
        _touch(mac)
        return

    print(f"[gw] 其它上行 {mac} {method} {raw[:200]}", flush=True)


# 静音位适配：原厂 App 下发 functionadd=2 表示「开静音」，但本机固件实测静音位是 16
# （下发 2 设备忽略、回报仍为 0；下发 16 立即回报 16；下发 0 取消静音）。
# 协议翻译放在下行最后一步，App 侧保持原厂报文不变。
FUNCTIONADD_DOWN_MAP = {2: 16}


def _send(mac, params):
    params = {k: norm_val(k, v) for k, v in params.items()}  # 下发前归一化类型
    if "functionadd" in params:                              # 静音位翻译（2 → 16）
        params["functionadd"] = FUNCTIONADD_DOWN_MAP.get(params["functionadd"], params["functionadd"])
    payload = {"id": _new_id(), "version": "1.0", "method": "thing.service.post", "params": params}
    topic = TOPIC_DOWN_TMPL.format(mac=mac.upper())
    client.publish(topic, json.dumps(payload, ensure_ascii=False), qos=0)
    with _lock:
        last_ctrl[mac.upper()] = {"at": _now(), "params": params}
        # 乐观更新：设备不回运行状态（上行只有心跳+参数表），
        # 因此 state 以最后一次下发为准（与 main.py 一致）；设备罕见的
        # 运行状态上行会再校准覆盖。
        d = _get_dev(mac.upper())
        d["state"].update(params)
        d["state"]["_ts"] = _now()
    print(f"[gw] 下发 {mac} {topic} {json.dumps(payload, ensure_ascii=False)}", flush=True)
    _publish_ha_state(mac.upper())
    _persist()
    return payload


client = mqtt.Client(client_id="dimo-gateway")
client.on_connect = _on_connect
client.on_disconnect = _on_disconnect
client.on_message = _on_message


# ================= 设备失联兜底（MQTT 失联但 HTTP 可达 → 触发模块重启重连） =================
def _device_ip(mac):
    """返回设备 HTTP 地址（IP）。优先环境变量映射，其次 /proc/net/arp 按 MAC 解析。"""
    mac_u = mac.upper()
    for item in [x.strip() for x in DEVICE_IPS.split(",") if x.strip()]:
        if "=" in item:
            k, v = item.split("=", 1)
            if k.strip().upper() == mac_u:
                return v.strip()
        else:
            return item  # 单设备，直接返回
    try:
        want = ":".join(mac_u[i:i + 2] for i in range(0, 12, 2)).lower()
        for line in open("/proc/net/arp", encoding="utf-8", errors="replace"):
            parts = line.split()
            if len(parts) >= 4 and parts[3].lower() == want:
                return parts[0]
    except Exception:
        pass
    return None


def _device_reboot(ip, mac):
    """GET status.html 读当前 WiFi 配置，POST do_cmd.html 保持配置不变并触发重启。

    HF-LPT230 的 do_cmd.html 提交 WiFi 设置 + restart_time(毫秒) 会让模块重启；
    带上与当前相同的 SSID/密码即『只重启、不改配置』。
    """
    try:
        auth = "Basic " + base64.b64encode(b"admin:admin").decode()
        req = urllib.request.Request(f"http://{ip}/status.html", headers={"Authorization": auth})
        html = urllib.request.urlopen(req, timeout=3).read().decode("gb2312", "replace")
        m = re.search(r'sta_setting_ssid\s*=\s*"([^"]*)"', html)
        if not m:
            return False
        ssid = m.group(1)
        m = re.search(r'sta_setting_wpakey\s*=\s*"([^"]*)"', html)
        wpa = m.group(1) if m else ""
        data = urllib.parse.urlencode({
            "sta_setting_ssid": ssid,
            "sta_setting_wpakey": wpa,
            "wifi_mode": "STA",
            "restart_time": "2000",
        }).encode()
        req2 = urllib.request.Request(f"http://{ip}/do_cmd.html", data=data,
                                      headers={"Authorization": auth,
                                               "Content-Type": "application/x-www-form-urlencoded"})
        urllib.request.urlopen(req2, timeout=3)
        return True
    except Exception as e:
        print(f"[gw] 设备 {mac} HTTP 重启失败 {e}", flush=True)
        return False


def _device_recover_loop():
    """兜底：设备『MQTT 失联但 HTTP 可达』时，通过 Web 接口触发模块重启重连。

    温控器固件在 broker 重启后可能不再重连，此时 MQTT 侧已无法触达它；
    只能走 HF-LPT230 的 HTTP 配置接口触发一次模块重启，让其重连 WiFi + MQTT。
    """
    if not DEVICE_RECOVER_ENABLED:
        return
    time.sleep(30)  # 等首轮上报，避免刚启动就误判
    while True:
        try:
            for mac, d in list(devices.items()):
                if d.get("online"):
                    continue
                ip = _device_ip(mac)
                if not ip:
                    continue
                if time.time() - _recover_last.get(mac, 0) < 300:
                    continue  # 5 分钟内已尝试过，避免反复重启
                _recover_last[mac] = time.time()
                if _device_reboot(ip, mac):
                    print(f"[gw] 设备 {mac} MQTT 失联，已通过 HTTP({ip}) 触发重启重连", flush=True)
        except Exception as e:
            print(f"[gw] 设备恢复检查异常 {e}", flush=True)
        time.sleep(60)


# ================= 静默探活（固件待机节流时的应答式上行） =================
def _probe_device(mac):
    """发一条无害下行，看设备是否立刻应答。

    只发 functionadd（静音位）——它不影响 onoff/mode/设定温度，设备收到后会回一份
    完整运行状态（thing.event.post），这就是「还活着」的证据。
    设备对同一字段的重复下发无副作用，实测静默 70~390s 期间每次都能在 100~250ms 内应答。
    返回 True = 已发出探测（是否有应答由 _on_message 刷新 last_seen_ts 体现）。
    """
    try:
        _send(mac, {"functionadd": 0})
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[gw] 探活下发失败 {mac} {e}", flush=True)
        return False


def _http_reachable(ip, timeout=2):
    """TCP 探 80 端口：设备模组 Web 服务在 = 设备在网、网络通路正常。"""
    if not ip:
        return False
    import socket
    s = socket.socket()
    s.settimeout(timeout)
    try:
        s.connect((ip, 80))
        return True
    except Exception:  # noqa: BLE001
        return False
    finally:
        s.close()


def _probe_if_silent(mac, d, now):
    """静默超过 PROBE_AFTER 就探一次；返回 True = 探活已发出（本轮不要判离线）。

    设计：探活只是「多问一句」。只要设备回了任何上行，_on_message 就会刷新
    last_seen_ts，超时自然被重置，离线判定根本不会触发。
    连续 PROBE_FAILS 次都无应答 → 不再刷新，让离线判定接手。
    """
    st = _probe_state.setdefault(mac, {"last_try": 0, "fails": 0})
    ts = d.get("last_seen_ts") or 0
    if not ts:
        return False
    silent = now - ts
    if silent < PROBE_AFTER:
        st["fails"] = 0
        return False
    if now - st["last_try"] < PROBE_COOLDOWN:
        return True  # 冷却中，不重复下发，但本轮仍按「已探活」处理
    st["last_try"] = now
    before = ts
    ok = _probe_device(mac)
    if ok:
        # 给设备一点时间应答（应答是异步的，走 _on_message）
        time.sleep(0.5)
        if (d.get("last_seen_ts") or 0) > before:
            st["fails"] = 0
            print(f"[gw] 设备 {mac} 静默 {int(silent)}s 但探活有应答 → 在线（固件节流，不判离线）",
                  flush=True)
            return True
    st["fails"] += 1
    print(f"[gw] 设备 {mac} 静默 {int(silent)}s，探活第 {st['fails']} 次无应答", flush=True)
    return st["fails"] < PROBE_FAILS


# ================= 离线看门狗 + 推送通知 =================
def _offline_check_once():
    """扫一遍设备：超时未上报 → 探活 → 双通道确认 → 置离线并告警；已恢复 → 清告警状态。"""
    cfg = notify.get_config()
    timeout = cfg.get("offline_timeout", 180)
    now = time.time()
    for mac, d in list(devices.items()):
        ts = d.get("last_seen_ts") or 0
        if not d.get("online"):
            continue
        if ts and now - ts > timeout:
            # 第一道：静默先探活（固件待机会把周期上行节流到几分钟，但应答式上行正常）
            if _probe_if_silent(mac, d, now):
                continue
            # 第二道：探活也没应答 —— 看 HTTP 通不通。通 = 模组/网络在，只是 MQTT 上行没来，
            # 不是「掉线」，不推告警（避免误报），只记录。
            ip = _device_ip(mac)
            if OFFLINE_HTTP_CHECK and _http_reachable(ip):
                d["online"] = False
                d["offline_at"] = _now()
                print(f"[gw] 设备 {mac} 超时 {int(now - ts)}s 未上报，但 HTTP({ip}) 可达 "
                      f"→ 判定为上行静默（不推送告警）", flush=True)
                continue
            d["online"] = False
            d["offline_at"] = _now()
            print(f"[gw] 设备 {mac} 超时 {int(now - ts)}s 未上报且探活/HTTP 均不可达 → 判定离线",
                  flush=True)
            notify.alert_offline(mac, ts, timeout)
        elif notify.is_alerted(mac):
            notify.alert_online(mac)   # 之前告过警、现在又上线了 → 清标记 + 可选恢复通知


def _offline_watch_loop():
    """心跳/上报超时判定离线 → 触发推送；恢复在线 → 重置告警状态。

    判定：设备最后一次任意上行（心跳 / 状态 / 参数表 / 主机参数）距今超过
    notify 配置的 offline_timeout（默认 180s）即视为掉线。
    边沿触发：只在 online→offline 转换时推一次；掉线期间不重复；恢复后重置。
    """
    time.sleep(20)  # 等 MQTT 连接 + 设备首轮上报，避免刚启动误判
    while True:
        try:
            _offline_check_once()
        except Exception as e:
            print(f"[gw] 离线检测异常 {e}", flush=True)
        time.sleep(10)


# ================= Home Assistant 桥接（MQTT Discovery） =================
# 实体定义：(component, object_id, 附加配置)。command_topic 由 cmd_field 动态生成。
HA_ENTITIES = [
    ("switch", "power", {
        "name": "电源", "value_template": "{{ value_json.onoff }}",
        "payload_on": "ON", "payload_off": "OFF", "state_on": "1", "state_off": "0",
        "cmd_field": "onoff",
    }),
    ("select", "mode", {
        "name": "模式",
        "value_template": "{% set m = value_json.mode|int %}{{ '制冷' if m == 1 else '制热' if m == 2 else 'unknown' }}",
        "options": ["制冷", "制热"], "cmd_field": "mode",
    }),
    ("number", "temp_air", {
        "name": "制冷水温", "value_template": "{{ value_json.temp_air }}",
        "unit_of_measurement": "°C", "min": 7, "max": 24, "step": 1, "mode": "box",
        "cmd_field": "temp_air",
    }),
    ("number", "temp_air2", {
        "name": "制热水温", "value_template": "{{ value_json.temp_air2 }}",
        "unit_of_measurement": "°C", "min": 25, "max": 55, "step": 1, "mode": "box",
        "cmd_field": "temp_air2",
    }),
    ("sensor", "temp_in", {
        "name": "进水温度", "value_template": "{{ value_json.temp_in }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "temp_out", {
        "name": "出水温度", "value_template": "{{ value_json.temp_out }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "temp_box", {
        "name": "水箱温度", "value_template": "{{ value_json.temp_box }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "temp_water", {
        "name": "水温", "value_template": "{{ value_json.temp_water }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "compressor_freq", {
        "name": "压缩机频率", "value_template": "{{ value_json.compressor_freq }}",
        "unit_of_measurement": "Hz",
    }),
    ("sensor", "ambient_temp", {
        "name": "环境温度", "value_template": "{{ value_json.ambient_temp }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "water_out_temp", {
        "name": "主机出水温度", "value_template": "{{ value_json.water_out_temp }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "discharge_temp", {
        "name": "排气温度", "value_template": "{{ value_json.discharge_temp }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "suction_temp", {
        "name": "吸气温度", "value_template": "{{ value_json.suction_temp }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "input_voltage", {
        "name": "输入电压", "value_template": "{{ value_json.input_voltage }}",
        "unit_of_measurement": "V", "device_class": "voltage",
    }),
    ("sensor", "bus_voltage", {
        "name": "直流母线电压", "value_template": "{{ value_json.bus_voltage }}",
        "unit_of_measurement": "V", "device_class": "voltage",
    }),
    ("sensor", "compressor_current", {
        "name": "压缩机电流", "value_template": "{{ value_json.compressor_current }}",
        "unit_of_measurement": "A", "device_class": "current",
    }),
    ("sensor", "return_water_temp", {
        "name": "回水温度", "value_template": "{{ value_json.return_water_temp }}",
        "unit_of_measurement": "°C", "device_class": "temperature",
    }),
    ("sensor", "device_fault", {
        "name": "故障码", "value_template": "{{ value_json.device_fault }}",
    }),
    ("binary_sensor", "online", {
        "name": "在线状态", "value_template": "{{ value_json.online }}",
        "payload_on": "1", "payload_off": "0",
    }),
]


def _ha_device(mac):
    return {
        "identifiers": [f"dimo_hp_{mac}"],
        "name": f"迪莫热泵 {mac}",
        "manufacturer": "DIMO",
        "model": "LWC08-A",
        "sw_version": "LWC08-A.V01.01-03",
    }


def _ha_entities(mac):
    """生成 (component, object_id, config) 列表。"""
    out = []
    state_topic = HA_STATE_TMPL.format(mac=mac)
    for component, oid, extra in HA_ENTITIES:
        cfg = {"unique_id": f"dimo_hp_{mac}_{oid}",
               "state_topic": state_topic,
               "device": _ha_device(mac)}
        cfg.update(extra)
        if "cmd_field" in cfg:
            cfg["command_topic"] = HA_CMD_TMPL.format(mac=mac, field=cfg.pop("cmd_field"))
        out.append((component, oid, cfg))
    return out


def _build_ha_state(mac, d):
    """把设备状态打包成 HA 友好的 JSON（主机参数已做缩放换算）。"""
    st = d.get("state", {})
    hp = d.get("host_params", {})
    p17 = hp.get("param17")
    p21 = hp.get("param21")
    return {
        "onoff": st.get("onoff"),
        "mode": st.get("mode"),
        "temp_air": st.get("temp_air"),
        "temp_air2": st.get("temp_air2"),
        "temp_water": st.get("temp_water"),
        "temp_set": st.get("temp_set"),
        "temp_in": hp.get("temp_in"),
        "temp_out": hp.get("temp_out"),
        "temp_box": hp.get("temp_box"),
        "protectfreeze": hp.get("protectfreeze"),
        "device_fault": hp.get("device_fault"),
        "online": 1 if d.get("online") else 0,
        # 主机参数（缩放换算：电压/10、母线/5）
        "compressor_freq": hp.get("param1"),
        "ambient_temp": hp.get("param3"),
        "water_out_temp": hp.get("param4"),
        "discharge_temp": hp.get("param5"),
        "suction_temp": hp.get("param6"),
        "input_voltage": (p17 * 10) if p17 is not None else None,
        "bus_voltage": (p21 * 5) if p21 is not None else None,
        "compressor_current": hp.get("param22"),
        "return_water_temp": hp.get("param30"),
    }


def _publish_ha_discovery(mac):
    if not HA_ENABLED:
        return
    for component, oid, cfg in _ha_entities(mac):
        topic = f"{HA_PREFIX}/{component}/dimo_hp_{mac}/{oid}/config"
        client.publish(topic, json.dumps(cfg, ensure_ascii=False), qos=0, retain=True)


def _publish_ha_state(mac):
    if not HA_ENABLED:
        return
    d = devices.get(mac)
    if not d:
        return
    client.publish(HA_STATE_TMPL.format(mac=mac),
                   json.dumps(_build_ha_state(mac, d), ensure_ascii=False), qos=0, retain=True)


def _handle_ha_command(parts, payload):
    """处理 HA 下发的控制命令。parts = ['dimo','hp',mac,'set',field]。"""
    mac = parts[2].upper()
    field = parts[4]
    val = payload.decode("utf-8", "replace").strip()
    if field == "onoff":
        on = 1 if val.upper() in ("ON", "1", "开") else 0
        _send(mac, {"onoff": on})
    elif field == "mode":
        m = 1 if val == "制冷" else 2
        _send(mac, {"mode": m})
    elif field in ("temp_air", "temp_air2"):
        try:
            _send(mac, {field: int(float(val))})
        except Exception:
            print(f"[gw] HA 温度命令无效 {val}", flush=True)
    else:
        print(f"[gw] HA 未知命令 {parts} {val}", flush=True)
        return False
    print(f"[gw] HA 命令 {mac} {field}={val}", flush=True)
    return True


def _ha_loop():
    """周期重发 discovery + 状态（retained），兜底 HA 重启 / 设备上线 / 状态漂移。"""
    while True:
        try:
            for mac in list(devices):
                _publish_ha_discovery(mac)
                _publish_ha_state(mac)
        except Exception as e:
            print(f"[gw] HA 发布异常 {e}", flush=True)
        time.sleep(30)


# ================= 定时调度（网关侧 cron） =================
DATA_DIR = os.environ.get("DIMO_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
SCHED_FILE = os.path.join(DATA_DIR, "schedules.json")
schedules = []  # [{id, label, action("on"/"off"), time("HH:MM"), mac, enabled}]


# ---- 状态持久化（重启后恢复运行状态，避免 onoff/mode/水温 长时间丢失）----
STATE_FILE = os.path.join(DATA_DIR, "state.json")
_last_persist = 0.0


def _persist():
    """把运行状态 + 主机参数落盘（5 秒节流）。

    设备稳态只上报心跳/参数表/主机参数，不上报运行状态(onoff/mode/temp_water)；
    若只存内存，网关重启后这些字段会丢失到下一次整表上报（约 15 分钟）。
    """
    global _last_persist
    now = time.time()
    if now - _last_persist < 5:
        return
    _last_persist = now
    try:
        snap = {mac: {"state": d.get("state", {}),
                      "host_params": d.get("host_params", {})}
                for mac, d in devices.items()}
        tmp = STATE_FILE + ".tmp"
        json.dump(snap, open(tmp, "w", encoding="utf-8"), ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
    except Exception as e:
        print(f"[gw] 状态持久化失败 {e}", flush=True)


def _restore():
    """启动时恢复上次快照；online 置 False，等设备心跳重新确认。"""
    if not os.path.exists(STATE_FILE):
        return
    try:
        snap = json.load(open(STATE_FILE, encoding="utf-8"))
        for mac, d in snap.items():
            dev = _get_dev(mac.upper())
            dev["state"] = d.get("state", {})
            dev["host_params"] = d.get("host_params", {})
            dev["online"] = False
        print(f"[gw] 已恢复 {len(snap)} 台设备快照", flush=True)
    except Exception as e:
        print(f"[gw] 状态恢复失败 {e}", flush=True)


# ---- 历史数据持久化（SQLite，跨重启长期保存，供监控曲线与后续分析）----
DB_FILE = os.path.join(DATA_DIR, "dimo_history.db")
_db = None          # sqlite3.Connection（check_same_thread=False，所有访问用 _db_lock 串行化）
_db_lock = threading.Lock()


def _db_init():
    """初始化 SQLite 连接与表结构（WAL 模式，追加写为主）。"""
    global _db
    _db = sqlite3.connect(DB_FILE, check_same_thread=False)
    _db.execute("PRAGMA journal_mode=WAL")
    _db.execute("PRAGMA synchronous=NORMAL")
    with _db_lock:
        _db.execute("""CREATE TABLE IF NOT EXISTS history(
            mac TEXT NOT NULL, ts REAL NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY (mac, ts))""")
        _db.execute("CREATE INDEX IF NOT EXISTS idx_history_mac_ts ON history(mac, ts)")
        _db.execute("""CREATE TABLE IF NOT EXISTS runlog(
            mac TEXT NOT NULL, dev TEXT NOT NULL,
            start_ts REAL, end_ts REAL,
            start TEXT, end TEXT, dur INTEGER)""")
        _db.execute("CREATE INDEX IF NOT EXISTS idx_runlog_mac ON runlog(mac, start_ts)")
        _db.commit()
    print(f"[gw] 历史库 {DB_FILE} 就绪", flush=True)


def _db_add_history(mac, ts, data):
    if _db is None:
        return
    try:
        with _db_lock:
            _db.execute("INSERT OR REPLACE INTO history(mac, ts, data) VALUES(?,?,?)",
                        (mac, ts, json.dumps(data, ensure_ascii=False)))
            _db.commit()
    except Exception as e:
        print(f"[gw] 历史写入失败 {e}", flush=True)


def _db_add_runlog(mac, dev, start_ts, end_ts, start, end, dur):
    if _db is None:
        return
    try:
        with _db_lock:
            _db.execute("INSERT INTO runlog(mac, dev, start_ts, end_ts, start, end, dur) VALUES(?,?,?,?,?,?,?)",
                        (mac, dev, start_ts, end_ts, start, end, dur))
            _db.commit()
    except Exception as e:
        print(f"[gw] 启停写入失败 {e}", flush=True)


def _db_query_history(mac, since=None, until=None):
    if _db is None:
        return []
    sql = "SELECT ts, data FROM history WHERE mac=?"
    args = [mac]
    if since is not None:
        sql += " AND ts>=?"
        args.append(since)
    if until is not None:
        sql += " AND ts<=?"
        args.append(until)
    sql += " ORDER BY ts ASC"
    try:
        with _db_lock:
            rows = _db.execute(sql, args).fetchall()
    except Exception as e:
        print(f"[gw] 历史查询失败 {e}", flush=True)
        return []
    out = []
    for ts, data in rows:
        try:
            d = json.loads(data)
        except Exception:
            d = {}
        d["ts"] = ts
        out.append(d)
    return out


def _db_query_runlog(mac, limit=None):
    if _db is None:
        return []
    sql = "SELECT dev, start_ts, end_ts, start, end, dur FROM runlog WHERE mac=? ORDER BY start_ts DESC"
    args = [mac]
    if limit:
        sql += " LIMIT ?"
        args.append(limit)
    try:
        with _db_lock:
            rows = _db.execute(sql, args).fetchall()
    except Exception as e:
        print(f"[gw] 启停查询失败 {e}", flush=True)
        return []
    return [{"dev": r[0], "start_ts": r[1], "end_ts": r[2], "start": r[3], "end": r[4], "dur": r[5]}
            for r in rows]


# ---- 状态回填：下发无害指令触发设备回报运行状态 ----
_state_refresh = {}  # mac -> 上次主动刷新时间戳


def _refresh_loop():
    """启动后主动下发 functionadd=0，触发设备回报完整运行状态。

    设备稳态不上报 onoff/mode/temp_water，但收到任意下行指令会回报完整状态；
    因此网关重启后（state 丢失）主动下发一次无害字段即可回填，无需人工操作。
    """
    time.sleep(5)  # 等 MQTT 连接 + 设备首轮上报
    while True:
        try:
            now = time.time()
            for mac, d in list(devices.items()):
                if not d.get("online"):
                    continue
                st = d.get("state", {})
                if "onoff" in st and "mode" in st:
                    continue  # 已有完整状态，无需刷新
                if now - _state_refresh.get(mac, 0) < 300:
                    continue  # 5 分钟内已刷新过，避免频繁下发
                _state_refresh[mac] = now
                # 用当前已知的静音位回填（默认 0），避免把静音中的设备误取消静音
                fa = st.get("functionadd", 0)
                _send(mac, {"functionadd": fa})
                print(f"[gw] 状态回填下发 {mac} functionadd={fa}", flush=True)
        except Exception as e:
            print(f"[gw] 状态回填异常 {e}", flush=True)
        time.sleep(30)


def _load_schedules():
    global schedules
    if os.path.exists(SCHED_FILE):
        try:
            schedules = json.load(open(SCHED_FILE, encoding="utf-8"))
        except Exception:
            schedules = []


def _save_schedules():
    try:
        json.dump(schedules, open(SCHED_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception as e:
        print(f"[gw] 定时任务保存失败 {e}", flush=True)


def _scheduler_loop():
    """每秒检查，到点触发；每个任务每天只触发一次（网关或设备断链期间会失效）。"""
    fired = {}  # id -> 最后触发日期
    while True:
        try:
            now_hm = time.strftime("%H:%M")
            today = time.strftime("%Y-%m-%d")
            for s in list(schedules):
                if not s.get("enabled", True) or s.get("time") != now_hm:
                    continue
                if fired.get(s.get("id")) == today:
                    continue
                fired[s.get("id")] = today
                mac = s.get("mac") or (next(iter(devices)) if devices else "AABBCCDDEEFF")
                action = s.get("action")
                if action == "on":
                    # 开机：可携带模式 + 设定水温（制冷→temp_air，制热→temp_air2）
                    params = {"onoff": 1}
                    try:
                        mode = int(s.get("mode"))
                    except (TypeError, ValueError):
                        mode = None
                    if mode in (1, 2):
                        params["mode"] = mode
                        if s.get("temp") is not None:
                            try:
                                params["temp_air" if mode == 1 else "temp_air2"] = float(s["temp"])
                            except (TypeError, ValueError):
                                pass
                else:
                    params = {"onoff": 0}
                _send(mac, params)
                print(f"[gw] 定时触发 [{s.get('label')}] {action} {params} @ {now_hm}", flush=True)
        except Exception as e:
            print(f"[gw] 调度异常 {e}", flush=True)
        time.sleep(1)


# ================= REST 层 =================
def _check_auth(headers):
    """从请求头取 token 并校验，返回账号名或 None。"""
    auth = headers.get("Authorization", "") or headers.get("X-Auth-Token", "")
    tok = auth.replace("Bearer ", "").strip() if auth else ""
    if not tok:
        return None
    with _auth_lock:
        return _sessions.get(tok)


def _json_resp(handler, obj, code=200):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    handler.send_response(code)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _wifi_agent(path, body=None, timeout=60):
    """转发到 WiFi 配网 agent，返回 (status_code, json_obj)。agent 不可用时返回 503。"""
    url = WIFI_AGENT.rstrip("/") + path
    data = json.dumps(body or {}).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return e.code, {"error": f"agent http {e.code}"}
    except Exception as e:  # noqa: BLE001
        return 503, {"error": f"WiFi 配网服务不可用: {e}"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _serve_ui(self):
        ui = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")
        try:
            body = open(ui, "rb").read()
        except Exception:
            return _json_resp(self, {"error": "ui not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, filename, ctype):
        """静态资源（浏览器标签首图 favicon 等），白名单文件名，防路径穿越。"""
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)
        try:
            body = open(p, "rb").read()
        except Exception:
            return _json_resp(self, {"error": "not found"}, 404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path.strip("/")
        seg = path.split("/")
        if path in ("", "ui"):
            return self._serve_ui()
        # 浏览器标签首图（官方 App logo）：不鉴权，白名单固定文件名
        if path == "favicon.ico":
            return self._serve_static("favicon.ico", "image/x-icon")
        if path == "favicon.png":
            return self._serve_static("favicon.png", "image/png")
        if path == "apple-touch-icon.png":
            return self._serve_static("apple-touch-icon.png", "image/png")
        if path == "api/health":  # 探活公开，不鉴权
            return _json_resp(self, {"mqtt_connected": client.is_connected(), "devices": len(devices)})
        if not _check_auth(self.headers):  # 其余 /api/* 需登录
            return _json_resp(self, {"error": "unauthorized"}, 401)
        if path == "api/wifi/scan":
            code, obj = _wifi_agent("/scan")
            return _json_resp(self, obj, code)
        if path == "api/schedules":
            return _json_resp(self, schedules)
        if path == "api/notify":   # 推送通知配置 + 渠道元信息 + 告警状态
            return _json_resp(self, notify.public_config())
        if len(seg) == 3 and seg[0] == "api" and seg[1] == "history":
            mac = seg[2].upper()
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            since = None
            mins = (qs.get("mins") or [""])[0]
            if mins:
                try:
                    since = time.time() - float(mins) * 60
                except ValueError:
                    since = None
            points = _db_query_history(mac, since=since)
            return _json_resp(self, {"mac": mac, "points": points})
        if len(seg) == 3 and seg[0] == "api" and seg[1] == "runlog":
            mac = seg[2].upper()
            rec = run_track.get(mac, {})
            now = time.time()
            active = []
            for key, dev_name in (("comp", "压缩机"), ("pump", "水泵")):
                st = rec.get(key) or {}
                if st.get("on"):
                    active.append({"dev": dev_name, "start": st.get("start_str"),
                                   "end": None, "dur": int(now - st.get("start", now)),
                                   "start_ts": st.get("start")})
            log = _db_query_runlog(mac)  # 最新在前
            return _json_resp(self, {"mac": mac, "log": log, "active": active})
        if len(seg) == 3 and seg[0] == "api" and seg[1] == "devices":
            mac = seg[2].upper()
            d = devices.get(mac)
            if not d:
                return _json_resp(self, {"error": f"device {mac} not found"}, 404)
            return _json_resp(self, {"mac": mac, **d})
        if len(seg) == 2 and seg[0] == "api" and seg[1] == "devices":
            with _lock:
                out = [{"mac": m, "online": d["online"], "last_seen": d["last_seen"],
                        "last_heartbeat": d["last_heartbeat"], "state": d["state"],
                        "param_table": d.get("param_table", {}),
                        "host_params": d.get("host_params", {})}
                       for m, d in devices.items()]
            return _json_resp(self, out)
        return _json_resp(self, {"error": "not found"}, 404)

    def _read_body(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length) if length else b"{}"
        try:
            return json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return None

    def _do_login(self):
        body = self._read_body() or {}
        user = str(body.get("username") or body.get("account") or "")
        pwd = str(body.get("password") or "")
        if user == AUTH_USER and pwd == AUTH_PASS:
            tok = secrets.token_hex(16)
            with _auth_lock:
                _sessions[tok] = user
            return _json_resp(self, {"ok": True, "token": tok, "user": user})
        return _json_resp(self, {"error": "账号或密码错误"}, 401)

    def _do_logout(self):
        auth = self.headers.get("Authorization", "") or self.headers.get("X-Auth-Token", "")
        tok = auth.replace("Bearer ", "").strip() if auth else ""
        if tok:
            with _auth_lock:
                _sessions.pop(tok, None)
        return _json_resp(self, {"ok": True})

    def _add_schedule(self):
        body = self._read_body()
        if not isinstance(body, dict):
            return _json_resp(self, {"error": "invalid json"}, 400)
        action, t = body.get("action"), body.get("time")
        if action not in ("on", "off") or not t:
            return _json_resp(self, {"error": "需要 action(on/off) 和 time(HH:MM)"}, 400)
        s = {"id": f"s{int(time.time())}{random.randint(0, 999)}",
             "label": body.get("label") or ("开机" if action == "on" else "关机"),
             "action": action, "time": t,
             "mac": body.get("mac") or "", "enabled": body.get("enabled", True)}
        # 开机任务可附带模式(1制冷/2制热)与设定水温
        if action == "on":
            try:
                mode = int(body.get("mode"))
            except (TypeError, ValueError):
                mode = None
            if mode in (1, 2):
                s["mode"] = mode
            if body.get("temp") not in (None, ""):
                try:
                    s["temp"] = float(body.get("temp"))
                except (TypeError, ValueError):
                    pass
        schedules.append(s)
        _save_schedules()
        return _json_resp(self, {"ok": True, "schedule": s})

    def _toggle_schedule(self, sid):
        for s in schedules:
            if s.get("id") == sid:
                s["enabled"] = not s.get("enabled", True)
                _save_schedules()
                return _json_resp(self, {"ok": True, "schedule": s})
        return _json_resp(self, {"error": "schedule not found"}, 404)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path.strip("/")
        seg = path.split("/")
        if path == "api/login":
            return self._do_login()
        if not _check_auth(self.headers):
            return _json_resp(self, {"error": "unauthorized"}, 401)
        if path == "api/logout":
            return self._do_logout()
        if path == "api/notify":        # 保存推送配置（全局开关 / 渠道开关 / 渠道参数）
            body = self._read_body()
            if not isinstance(body, dict):
                return _json_resp(self, {"error": "invalid json"}, 400)
            return _json_resp(self, {"ok": True, "config": notify.save_config(body)})
        if path == "api/notify/test":   # 立即发一条测试消息
            body = self._read_body() or {}
            ch = body.get("channel") if isinstance(body, dict) else None
            return _json_resp(self, notify.test(ch))
        if path == "api/provision":
            code, obj = _wifi_agent("/provision", body=self._read_body() or {})
            return _json_resp(self, obj, code)
        if path == "api/schedules":
            return self._add_schedule()
        if len(seg) == 4 and seg[0] == "api" and seg[1] == "schedules" and seg[3] == "toggle":
            return self._toggle_schedule(seg[2])
        if not (len(seg) == 4 and seg[0] == "api" and seg[1] == "devices" and seg[3] == "control"):
            return _json_resp(self, {"error": "not found"}, 404)
        mac = seg[2].upper()
        body = self._read_body()
        if not isinstance(body, dict):
            return _json_resp(self, {"error": "invalid json"}, 400)
        # 两种体：{"params":{...}} 或直接 {"onoff":1,...}
        params = body.get("params") if isinstance(body.get("params"), dict) else {
            k: v for k, v in body.items() if k not in ("mac",)}
        if not params:
            return _json_resp(self, {"error": "empty params"}, 400)
        payload = _send(mac, params)
        return _json_resp(self, {"ok": True, "mac": mac, "sent": payload,
                                 "note": "指令已下发，设备上行状态会自动回推到 GET /api/devices/" + mac})

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path.strip("/")
        seg = path.split("/")
        if not _check_auth(self.headers):
            return _json_resp(self, {"error": "unauthorized"}, 401)
        if len(seg) == 3 and seg[0] == "api" and seg[1] == "schedules":
            sid = seg[2]
            for i, s in enumerate(schedules):
                if s.get("id") == sid:
                    schedules.pop(i)
                    _save_schedules()
                    return _json_resp(self, {"ok": True})
            return _json_resp(self, {"error": "schedule not found"}, 404)
        return _json_resp(self, {"error": "not found"}, 404)


# ================= 入口 =================
if __name__ == "__main__":
    host = os.environ.get("DIMO_HTTP_HOST", "0.0.0.0")
    port = int(os.environ.get("DIMO_HTTP_PORT", "8610"))

    _db_init()
    client.connect(BROKER_HOST, BROKER_PORT, 60)
    client.loop_start()
    _load_schedules()
    _restore()
    notify.init()   # 加载 notify.json 配置 + 启动推送发送线程
    threading.Thread(target=_scheduler_loop, daemon=True).start()
    threading.Thread(target=_refresh_loop, daemon=True).start()
    threading.Thread(target=_device_recover_loop, daemon=True).start()
    threading.Thread(target=_offline_watch_loop, daemon=True).start()
    if HA_ENABLED:
        threading.Thread(target=_ha_loop, daemon=True).start()
    print(f"[gw] REST on {host}:{port}, broker {BROKER_HOST}:{BROKER_PORT}, schedules={len(schedules)}, HA={HA_ENABLED}", flush=True)
    _ncfg = notify.get_config()
    print(f"[gw] 推送通知 enabled={_ncfg['enabled']} timeout={_ncfg['offline_timeout']}s "
          f"渠道={[n for n, c in _ncfg['channels'].items() if c.get('enabled')]}", flush=True)
    print(f"[gw] 静默探活 probe_after={PROBE_AFTER}s cooldown={PROBE_COOLDOWN}s "
          f"fails={PROBE_FAILS} http_check={OFFLINE_HTTP_CHECK}", flush=True)

    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"[gw] dimo-gateway ready", flush=True)
    httpd.serve_forever()
