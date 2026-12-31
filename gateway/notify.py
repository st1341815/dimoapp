#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推送通知渠道（可插拔）。

职责：
  1. 各渠道的配置 schema（Web 控制台按 fields 自动渲染表单）+ 发送实现
  2. 配置持久化：DATA_DIR/notify.json（原子写），改完立即生效
  3. 掉线 / 恢复事件的状态机与去重（掉线期间只推一次，恢复后重置）
  4. 后台发送队列：单 worker 线程串行发送，不阻塞网关主循环

扩展新渠道：
    @register
    class MyChannel(Channel):
        name, label, fields = [...]
        def send(self, cfg, msg) -> (ok: bool, detail: str)
  前端无需改动（按 fields 自动生成表单）。

只用标准库，无额外依赖。
"""
import base64
import copy
import datetime
import hashlib
import hmac
import json
import os
import queue
import smtplib
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.message import EmailMessage

DATA_DIR = os.environ.get("DIMO_DATA_DIR", os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(DATA_DIR, "notify.json")

# 默认配置。channels 里每个渠道的 config 默认值由 Channel.fields 的 default 生成。
DEFAULT_CONFIG = {
    "enabled": False,          # 总开关：关闭后不发任何推送（含测试）
    "offline_timeout": 180,    # 掉线判定：多少秒没收到任何上行（心跳/状态/参数表）算离线
    "cooldown": 300,           # 同一设备两次告警的最小间隔（秒），防抖动
    "notify_recovery": True,   # 设备恢复在线时是否补发恢复通知
    "channels": {},            # name -> {"enabled": bool, "config": {...}}
}


# ================= 渠道基类 / 注册表 =================
class Channel:
    """渠道基类。fields 描述配置项，前端据此渲染表单。"""

    name = ""
    label = ""
    fields = ()  # [{key,label,type,default,required,placeholder,help,options}]

    def default_config(self):
        return {f["key"]: f.get("default", "") for f in self.fields}

    def validate(self, cfg):
        """必填校验，返回 (ok, msg)。"""
        for f in self.fields:
            if f.get("required") and not str(cfg.get(f["key"], "")).strip():
                return False, f"缺少必填项：{f['label']}"
        return True, ""

    def send(self, cfg, msg):  # noqa: D401
        """发送一条消息，返回 (ok: bool, detail: str)。"""
        raise NotImplementedError


CHANNELS = {}


def register(cls):
    CHANNELS[cls.name] = cls()
    return cls


# ================= 各渠道实现 =================
@register
class DingTalk(Channel):
    name = "dingtalk"
    label = "钉钉群机器人"
    fields = (
        {"key": "webhook", "label": "Webhook 地址", "type": "text", "required": True,
         "placeholder": "https://oapi.dingtalk.com/robot/send?access_token=xxx",
         "help": "钉钉群 → 群设置 → 智能群助手 → 添加机器人 → 自定义（选「加签」）"},
        {"key": "secret", "label": "加签密钥（SEC 开头）", "type": "password", "default": "",
         "help": "机器人安全设置选「加签」时填写；选「自定义关键词」则留空（关键词填：网关）"},
    )

    def send(self, cfg, msg):
        url = str(cfg.get("webhook", "")).strip()
        secret = str(cfg.get("secret", "")).strip()
        if secret:
            ts = str(round(time.time() * 1000))
            string_to_sign = f"{ts}\n{secret}"
            digest = hmac.new(secret.encode("utf-8"), string_to_sign.encode("utf-8"),
                              digestmod=hashlib.sha256).digest()
            sign = urllib.parse.quote_plus(base64.b64encode(digest))
            url += ("&" if "?" in url else "?") + f"timestamp={ts}&sign={sign}"
        payload = {"msgtype": "markdown",
                   "markdown": {"title": msg["title"], "text": msg["markdown"]}}
        status, body = _http_post(url, payload)
        j = _try_json(body)
        if status == 200 and j.get("errcode", 0) == 0:
            return True, "ok"
        return False, f"http {status} {body[:200]}"


@register
class Feishu(Channel):
    name = "feishu"
    label = "飞书群机器人"
    fields = (
        {"key": "webhook", "label": "Webhook 地址", "type": "text", "required": True,
         "placeholder": "https://open.feishu.cn/open-apis/bot/v2/hook/xxx",
         "help": "飞书群 → 设置 → 群机器人 → 添加 → 自定义机器人"},
        {"key": "secret", "label": "签名校验密钥", "type": "password", "default": "",
         "help": "机器人安全设置开启「签名校验」时填写，否则留空"},
    )

    def send(self, cfg, msg):
        url = str(cfg.get("webhook", "")).strip()
        secret = str(cfg.get("secret", "")).strip()
        payload = {"msg_type": "text", "content": {"text": msg["plain"]}}
        if secret:
            ts = str(int(time.time()))
            string_to_sign = f"{ts}\n{secret}"
            digest = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
            payload["timestamp"] = ts
            payload["sign"] = base64.b64encode(digest).decode("utf-8")
        status, body = _http_post(url, payload)
        j = _try_json(body)
        if status == 200 and (j.get("code", 0) == 0 or j.get("StatusCode", 0) == 0):
            return True, "ok"
        return False, f"http {status} {body[:200]}"


@register
class WeCom(Channel):
    name = "wecom"
    label = "企业微信群机器人"
    fields = (
        {"key": "webhook", "label": "Webhook 地址", "type": "text", "required": True,
         "placeholder": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxx",
         "help": "企业微信群 → 右键 → 添加群机器人 → 复制 Webhook"},
    )

    def send(self, cfg, msg):
        url = str(cfg.get("webhook", "")).strip()
        payload = {"msgtype": "markdown", "markdown": {"content": msg["markdown"]}}
        status, body = _http_post(url, payload)
        j = _try_json(body)
        if status == 200 and j.get("errcode", 0) == 0:
            return True, "ok"
        return False, f"http {status} {body[:200]}"


@register
class Email(Channel):
    name = "email"
    label = "邮件（SMTP）"
    fields = (
        {"key": "smtp_host", "label": "SMTP 服务器", "type": "text", "required": True,
         "placeholder": "smtp.example.com"},
        {"key": "smtp_port", "label": "端口", "type": "number", "default": 465},
        {"key": "security", "label": "加密方式", "type": "select", "default": "ssl",
         "options": ["ssl", "starttls", "none"]},
        {"key": "smtp_user", "label": "账号", "type": "text", "default": "",
         "placeholder": "user@example.com"},
        {"key": "smtp_pass", "label": "密码 / 授权码", "type": "password", "default": ""},
        {"key": "mail_from", "label": "发件人", "type": "text", "default": "",
         "placeholder": "留空则用账号"},
        {"key": "mail_to", "label": "收件人", "type": "text", "required": True,
         "placeholder": "a@example.com, b@example.com（逗号分隔）"},
    )

    def send(self, cfg, msg):
        host = str(cfg.get("smtp_host", "")).strip()
        try:
            port = int(cfg.get("smtp_port") or 465)
        except (TypeError, ValueError):
            port = 465
        sec = str(cfg.get("security") or "ssl").lower()
        user = str(cfg.get("smtp_user", "")).strip()
        pwd = str(cfg.get("smtp_pass", ""))
        mail_from = str(cfg.get("mail_from", "")).strip() or user
        to_list = [x.strip() for x in str(cfg.get("mail_to", "")).replace(";", ",").split(",") if x.strip()]
        if not host or not to_list:
            return False, "SMTP 服务器或收件人未配置"

        m = EmailMessage()
        m["Subject"] = msg["title"]
        m["From"] = mail_from
        m["To"] = ", ".join(to_list)
        m.set_content(msg["plain"])

        try:
            if sec == "ssl":
                with smtplib.SMTP_SSL(host, port, timeout=15,
                                      context=ssl.create_default_context()) as s:
                    if user:
                        s.login(user, pwd)
                    s.send_message(m)
            else:
                with smtplib.SMTP(host, port, timeout=15) as s:
                    s.ehlo()
                    if sec == "starttls":
                        s.starttls(context=ssl.create_default_context())
                        s.ehlo()
                    if user:
                        s.login(user, pwd)
                    s.send_message(m)
            return True, f"sent to {len(to_list)} recipient(s)"
        except Exception as e:  # noqa: BLE001
            return False, f"{type(e).__name__}: {e}"


@register
class Webhook(Channel):
    name = "webhook"
    label = "通用 Webhook"
    fields = (
        {"key": "url", "label": "URL", "type": "text", "required": True,
         "placeholder": "https://example.com/hook"},
        {"key": "token", "label": "Authorization 头（可选）", "type": "password", "default": "",
         "help": "填了就会带上 Authorization: Bearer <token>"},
    )

    def send(self, cfg, msg):
        url = str(cfg.get("url", "")).strip()
        headers = {}
        token = str(cfg.get("token", "")).strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload = {"title": msg["title"], "text": msg["plain"], "event": msg["event"],
                   "device": msg.get("device"), "time": msg.get("time")}
        status, body = _http_post(url, payload, headers)
        if 200 <= status < 300:
            return True, "ok"
        return False, f"http {status} {body[:200]}"


# ================= 小工具 =================
def _http_post(url, payload, headers=None, timeout=10):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Content-Type", "application/json; charset=utf-8")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


def _try_json(s):
    try:
        return json.loads(s)
    except Exception:
        return {}


def _fmt_ts(ts):
    """北京时间（固定 +8，与 gateway._now 一致）。"""
    if not ts:
        return "-"
    dt = datetime.datetime.fromtimestamp(float(ts), datetime.timezone.utc) + datetime.timedelta(hours=8)
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _fmt_dur(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return f"{sec} 秒"
    if sec < 3600:
        return f"{sec // 60} 分 {sec % 60} 秒"
    return f"{sec // 3600} 小时 {(sec % 3600) // 60} 分"


# ================= 配置 =================
_lock = threading.RLock()
_config = None
_worker = None
_queue = queue.Queue(maxsize=200)
_state = {}  # mac -> {"offline": bool, "since": ts, "alerted_at": ts, "last_alert_at": ts}
_last_result = {}  # channel -> {"at": str, "ok": bool, "detail": str}


def _defaults():
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    for name, ch in CHANNELS.items():
        cfg["channels"][name] = {"enabled": False, "config": ch.default_config()}
    return cfg


def _merge(base, over):
    """把 over 合并进 base（两层：channels.<name>.config.<key>）。"""
    if not isinstance(over, dict):
        return base
    for k, v in over.items():
        if k == "channels" and isinstance(v, dict):
            for cn, cv in v.items():
                if cn not in base["channels"] or not isinstance(cv, dict):
                    continue
                tgt = base["channels"][cn]
                if "enabled" in cv:
                    tgt["enabled"] = bool(cv["enabled"])
                if isinstance(cv.get("config"), dict):
                    for f in CHANNELS[cn].fields:
                        if f["key"] in cv["config"]:
                            tgt["config"][f["key"]] = cv["config"][f["key"]]
        elif k in base and k != "channels":
            base[k] = v
    return base


def _clamp(cfg):
    try:
        cfg["offline_timeout"] = max(30, min(86400, int(cfg.get("offline_timeout", 180))))
    except (TypeError, ValueError):
        cfg["offline_timeout"] = 180
    try:
        cfg["cooldown"] = max(0, min(86400, int(cfg.get("cooldown", 300))))
    except (TypeError, ValueError):
        cfg["cooldown"] = 300
    cfg["enabled"] = bool(cfg.get("enabled"))
    cfg["notify_recovery"] = bool(cfg.get("notify_recovery"))
    return cfg


def init():
    """加载配置并启动发送线程（幂等）。"""
    global _config, _worker
    with _lock:
        if _config is None:
            _config = _load()
        if _worker is None or not _worker.is_alive():
            _worker = threading.Thread(target=_worker_loop, daemon=True, name="notify-worker")
            _worker.start()
    return _config


def _load():
    cfg = _defaults()
    if os.path.exists(CONFIG_FILE):
        try:
            _merge(cfg, json.load(open(CONFIG_FILE, encoding="utf-8")))
        except Exception as e:  # noqa: BLE001
            print(f"[notify] 配置读取失败，用默认值 {e}", flush=True)
    return _clamp(cfg)


def get_config():
    with _lock:
        if _config is None:
            return _load()
        return copy.deepcopy(_config)


def save_config(patch):
    """合并并持久化（原子写），立即生效。返回新配置。"""
    global _config
    with _lock:
        cfg = _config if _config is not None else _defaults()
        _merge(cfg, patch or {})
        _clamp(cfg)
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            tmp = CONFIG_FILE + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(cfg, f, ensure_ascii=False, indent=1)
            os.replace(tmp, CONFIG_FILE)
        except Exception as e:  # noqa: BLE001
            print(f"[notify] 配置保存失败 {e}", flush=True)
        _config = cfg
        print(f"[notify] 配置已更新 enabled={cfg['enabled']} timeout={cfg['offline_timeout']}s "
              f"渠道={[n for n, c in cfg['channels'].items() if c.get('enabled')]}", flush=True)
        return copy.deepcopy(cfg)


def public_config():
    """给 Web 控制台：配置 + 渠道元信息（fields）+ 运行状态。"""
    cfg = get_config()
    meta = [{"name": n, "label": ch.label, "fields": list(ch.fields)} for n, ch in CHANNELS.items()]
    with _lock:
        state = {m: {"offline": bool(s.get("offline")), "since": _fmt_ts(s.get("since")),
                     "alerted_at": _fmt_ts(s.get("alerted_at"))} for m, s in _state.items()}
        last = copy.deepcopy(_last_result)
    return {"config": cfg, "meta": meta, "state": state, "last_result": last,
            "config_file": CONFIG_FILE}


# ================= 消息 =================
def _build_msg(event, mac, **kw):
    host = socket.gethostname()
    if event == "offline":
        last_seen = kw.get("last_seen_ts") or 0
        timeout = kw.get("timeout", 180)
        title = "设备掉线告警"
        lines = [
            f"设备：{mac}",
            f"状态：离线",
            f"最后在线：{_fmt_ts(last_seen)}",
            f"掉线时间：{_fmt_ts(last_seen)}",
            f"判定：超过 {timeout} 秒未收到心跳/上报",
            f"网关：{host}",
            "处理：请检查温控器供电与 WiFi 连接",
        ]
    elif event == "recovery":
        down = kw.get("downtime", 0)
        title = "设备已恢复在线"
        lines = [
            f"设备：{mac}",
            f"状态：在线",
            f"恢复时间：{_fmt_ts(kw.get('at'))}",
            f"离线时长：{_fmt_dur(down)}",
            f"网关：{host}",
        ]
    else:  # test
        title = "网关推送测试"
        lines = [f"设备：{mac or '-'}", f"时间：{_fmt_ts(time.time())}", f"网关：{host}",
                 "这是一条测试消息，收到即代表渠道配置正确。"]

    plain = "【" + title + "】\n" + "\n".join(lines)
    markdown = "### " + title + "\n\n" + "\n\n".join("- " + x for x in lines)
    return {"event": event, "title": "迪莫网关 · " + title, "plain": plain, "markdown": markdown,
            "device": mac, "time": _fmt_ts(time.time())}


# ================= 发送 =================
def _worker_loop():
    while True:
        msg = _queue.get()
        try:
            _deliver(msg)
        except Exception as e:  # noqa: BLE001
            print(f"[notify] 发送异常 {e}", flush=True)
        finally:
            _queue.task_done()


def _deliver(msg):
    cfg = get_config()
    if not cfg.get("enabled"):
        print(f"[notify] 总开关关闭，丢弃消息 {msg['event']} {msg.get('device')}", flush=True)
        return []
    results = []
    for name, ch in CHANNELS.items():
        cc = cfg["channels"].get(name) or {}
        if not cc.get("enabled"):
            continue
        ok, msg_cfg = ch.validate(cc.get("config") or {})
        if not ok:
            results.append({"channel": name, "ok": False, "detail": msg_cfg})
            continue
        try:
            ok, detail = ch.send(cc.get("config") or {}, msg)
        except Exception as e:  # noqa: BLE001
            ok, detail = False, f"{type(e).__name__}: {e}"
        results.append({"channel": name, "ok": ok, "detail": detail})
        with _lock:
            _last_result[name] = {"at": _fmt_ts(time.time()), "ok": ok, "detail": detail}
        print(f"[notify] {name} {'OK' if ok else 'FAIL'} {msg['event']} {detail}", flush=True)
    return results


def _enqueue(msg):
    try:
        _queue.put_nowait(msg)
    except queue.Full:
        print("[notify] 队列已满，丢弃消息", flush=True)


# ================= 事件入口（gateway 调用） =================
def alert_offline(mac, last_seen_ts, timeout):
    """设备由在线转离线时调用。返回是否真的发出了告警（去重后）。"""
    cfg = get_config()
    now = time.time()
    with _lock:
        st = _state.setdefault(mac, {})
        if st.get("offline"):
            return False  # 掉线期间已告警 → 抑制重复
        st["offline"] = True
        st["since"] = last_seen_ts or now
        if now - st.get("last_alert_at", 0) < cfg["cooldown"]:
            st["alerted_at"] = st.get("alerted_at")  # 冷却期内：标记离线但不重复推
            return False
        st["alerted_at"] = now
        st["last_alert_at"] = now
    if not cfg.get("enabled"):
        return False
    _enqueue(_build_msg("offline", mac, last_seen_ts=last_seen_ts, timeout=timeout))
    return True


def alert_online(mac):
    """设备恢复在线时调用：清掉离线标记（下次掉线可再告警），必要时发恢复通知。"""
    cfg = get_config()
    now = time.time()
    with _lock:
        st = _state.get(mac) or {}
        was = st.get("offline")
        st["offline"] = False
        since = st.get("since")
        st["since"] = None
        _state[mac] = st
    if not was:
        return False
    if cfg.get("enabled") and cfg.get("notify_recovery"):
        _enqueue(_build_msg("recovery", mac, at=now, downtime=now - (since or now)))
    print(f"[notify] 设备 {mac} 恢复在线，离线 {_fmt_dur(now - (since or now))}", flush=True)
    return True


def is_alerted(mac):
    with _lock:
        return bool((_state.get(mac) or {}).get("offline"))


def reset_state(mac=None):
    with _lock:
        if mac:
            _state.pop(mac, None)
        else:
            _state.clear()


def test(channel=None):
    """立即发测试消息（同步返回结果）。channel 为空则发给所有已启用渠道。"""
    cfg = get_config()
    if not cfg.get("enabled"):
        return {"ok": False, "error": "推送总开关已关闭，先在控制台打开再测试", "results": []}
    mac = os.environ.get("DIMO_TEST_MAC", "")
    msg = _build_msg("test", mac)
    names = [channel] if channel else [n for n, c in cfg["channels"].items() if c.get("enabled")]
    results = []
    for name in names:
        ch = CHANNELS.get(name)
        if not ch:
            results.append({"channel": name, "ok": False, "detail": "未知渠道"})
            continue
        cc = cfg["channels"].get(name) or {}
        ok, detail = ch.validate(cc.get("config") or {})
        if ok:
            try:
                ok, detail = ch.send(cc.get("config") or {}, msg)
            except Exception as e:  # noqa: BLE001
                ok, detail = False, f"{type(e).__name__}: {e}"
        results.append({"channel": name, "ok": ok, "detail": detail})
        with _lock:
            _last_result[name] = {"at": _fmt_ts(time.time()), "ok": ok, "detail": detail}
    return {"ok": all(r["ok"] for r in results) if results else False,
            "error": "" if results else "没有已启用的渠道", "results": results}
