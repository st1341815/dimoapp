# dimoapp

迪莫（DIMO）热泵/温控器的**本地自建控制方案**：用一个自建网关接管原厂云，配套自研 Android 客户端。

原厂方案要求设备必须连厂商云（`iot-mqtt.dotelspt.com`）、App 必须登录厂商账号。本项目把这条链路
搬到自己的局域网里：设备照旧走它写死的 MQTT 域名，只要在局域网 DNS 上把域名指向网关机，
设备就"以为"自己还在连原厂云，而实际上所有上行/下行都握在我们手里。

## 下载

| 内容 | 位置 |
|------|------|
| Android 客户端 APK | [Releases](https://github.com/st1341815/dimoapp/releases/latest) — `dimo-app-v1.0.15.apk` |
| 网关源码 | 本仓库 `gateway/` |
| 客户端源码 | 本仓库 `android-app/` |

```
                    局域网（192.168.1.0/24）
 ┌──────────────┐   MQTT 1883    ┌────────────────────────────┐
 │ 温控器        │ ─────────────▶ │ dimo-gateway (:8610)        │
 │ HF-LPT230     │ ◀───────────── │  ├─ 内嵌 mosquitto (:1883)   │
 └──────────────┘   协议编解码    │  ├─ 状态缓存 / 历史 sqlite   │
        ▲                         │  ├─ REST API + Web 控制台    │
        │ DNS 劫持                 │  └─ Home Assistant 自动发现  │
  路由器 / dnsmasq                 └───────────┬────────────────┘
  iot-mqtt.dotelspt.com ──▶ 192.168.1.100      │ HTTP
                                               ▼
                                    ┌────────────────────┐
                                    │ Android 客户端      │
                                    │ (dimo-app, 局域网)  │
                                    └────────────────────┘
```

## 目录结构

| 路径 | 说明 |
|------|------|
| `gateway/` | 本地网关：MQTT 接管 + 协议编解码 + REST API + Web 控制台 + Docker 部署 |
| `gateway/wifi_agent.py` | WiFi 配网 agent（nmcli 封装，供 Web 控制台一键配网） |
| `gateway/provision_wifi.py` | 独立的 SoftAP 配网脚本（不依赖厂商 App，可单机跑） |
| `gateway/notify.py` | 推送通知渠道（钉钉 / 飞书 / 企业微信 / 邮件 / 通用 Webhook），可插拔 |
| `android-app/` | Android 客户端源码（纯 Java + 原生 View，无第三方依赖）+ `build.sh` 构建脚本 |

## gateway —— 本地网关

单文件 Python 服务（`gateway.py`，仅依赖 `paho-mqtt`，其余全是标准库），和 mosquitto 跑在同一个容器里。

**做的事：**

1. **MQTT 接管** — 订阅 `/{PK}/+/upraw/post` 收设备上行；收到心跳必须回 ack，否则设备 42 秒后重连。
2. **协议编解码** — 解析上行 `thing.event.post`（心跳 / 运行状态 / 参数表 / 主机参数），
   下行编码 `thing.service.post` 下发控制。
3. **状态缓存** — 内存 dict，以设备上行为唯一权威；重启后由设备回报自动回填。
4. **REST API + Web 控制台** — 标准库 `http.server`，自带登录鉴权（`/api/login` 发 token）。
5. **历史与运行统计** — 温度曲线、压缩机/水泵启停记录，落 sqlite（`dimo_history.db`）。
6. **定时任务** — 开机/关机计划，支持附带模式与设定水温，存 `schedules.json`。
7. **Home Assistant MQTT Discovery** — 自动注册实体，状态走 `dimo/hp/{mac}/state`，
   命令走 `dimo/hp/{mac}/set/{field}`。
8. **设备失联自愈** — MQTT 无上行但设备 HTTP 可达时，调用 HF-LPT230 的 Web 接口重启通信模块重连。
9. **掉线推送通知** — 设备超时未上报即推送告警，支持钉钉 / 飞书 / 企业微信 / 邮件 / 通用 Webhook。

### 掉线推送（notify.py）

**触发**：设备最后一次任意上行（心跳 / 状态 / 参数表 / 主机参数）距今超过
`offline_timeout`（默认 180 秒）即判定掉线 → 推送；恢复在线时可选补发恢复通知。

**静默探活（防误报）**：设备固件在待机时会把周期上行节流到几分钟一次（实测静默 70~390 秒），
但应答式上行仍然即时返回。所以「N 秒没有任何上行」不等于掉线：超时后先用一条无害下行
（`functionadd`，无副作用）探一次，设备只要应答就刷新 `last_seen_ts`；
连续 `DIMO_PROBE_FAILS`（默认 2）次探活都无应答才继续走向离线判定。

**HTTP 可达性兜底**：探活也失败时，再 TCP 探设备的 80 端口（`DIMO_OFFLINE_HTTP_CHECK`，默认开）。
可达 = 模组和网络都在，只是 MQTT 上行没来 —— 这种情况只打日志、**不推送告警**，避免误报。

相关环境变量：`DIMO_PROBE_AFTER`（默认 60，静默多久开始探活）、`DIMO_PROBE_COOLDOWN`（默认 30，
两次探活最小间隔）、`DIMO_PROBE_FAILS`（默认 2）、`DIMO_OFFLINE_HTTP_CHECK`（默认 1）。

**消息内容**：设备标识（MAC）、状态、最后在线时间、掉线时间、判定说明（超时秒数）、网关主机名、处理建议。

**抑制策略**：边沿触发（只在 online→offline 转换时推一次）；掉线期间不重复；
恢复后清标记、下次掉线可再告警；`cooldown`（默认 300 秒）限制同一设备两次告警的最小间隔，防抖动；
发送走独立后台队列 + 单 worker 线程，失败不影响其它渠道、不阻塞主循环。

**渠道与配置项**（`notify.json`，位于数据卷 `DATA_DIR`，控制台「消息推送」页可改，保存即生效）：

| 渠道 | 配置项 |
|------|--------|
| `dingtalk` 钉钉群机器人 | `webhook`（必填）、`secret`（加签密钥，选「加签」时填） |
| `feishu` 飞书群机器人 | `webhook`（必填）、`secret`（签名校验密钥，可选） |
| `wecom` 企业微信群机器人 | `webhook`（必填） |
| `email` 邮件（SMTP） | `smtp_host`、`smtp_port`、`security`(ssl/starttls/none)、`smtp_user`、`smtp_pass`、`mail_from`、`mail_to`（逗号分隔，必填） |
| `webhook` 通用 Webhook | `url`（必填）、`token`（可选，作 Bearer 头） |

**开关**：`enabled` 是总开关，关闭后不发送任何消息（含测试）；每个渠道另有自己的 `enabled`。
两者是「与」关系：只有总开关和渠道开关都开，该渠道才发。

**配置结构**（`DATA_DIR/notify.json`）：

```json
{
  "enabled": false,
  "offline_timeout": 180,
  "cooldown": 300,
  "notify_recovery": true,
  "channels": {
    "dingtalk": {"enabled": false, "config": {"webhook": "", "secret": ""}},
    "feishu":   {"enabled": false, "config": {"webhook": "", "secret": ""}},
    "wecom":    {"enabled": false, "config": {"webhook": ""}},
    "email":    {"enabled": false, "config": {"smtp_host": "", "smtp_port": 465,
                  "security": "ssl", "smtp_user": "", "smtp_pass": "",
                  "mail_from": "", "mail_to": ""}},
    "webhook":  {"enabled": false, "config": {"url": "", "token": ""}}
  }
}
```

**API**（需登录）：

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/notify` | 当前配置 + 各渠道字段元信息（`meta`）+ 告警状态 |
| POST | `/api/notify` | 局部更新配置（只传要改的字段即可），原子写盘并立即生效 |
| POST | `/api/notify/test` | 发测试消息，`{"channel": "dingtalk"}` 或 `{}`（所有已启用渠道） |

**扩展新渠道**：在 `notify.py` 里写一个 `Channel` 子类并用 `@register` 装饰，
声明 `name` / `label` / `fields`（前端按 fields 自动渲染表单）和 `send(cfg, msg)`，
无需改前端与路由。

### 已知可用的下行字段（真机验证，HF-LPT230）

| 字段 | 说明 |
|------|------|
| `onoff` | `1` 开机 / `0` 关机（只认数字，字符串无效） |
| `mode` | `1` 制冷 / `2` 制热（设备只支持这两种） |
| `temp_air` | 制冷设定水温，范围 7–24 ℃ |
| `temp_air2` | 制热设定水温，范围 25–55 ℃ |
| `functionadd` | 附加功能位掩码；**静音位 = 16**（0x10）。下发 16 开静音、0 取消；旧 App 发的 2 会被网关自动翻译成 16 |

> `dmodel` 是参数表里的恒 0 配置字段，不是运行模式，不要当控制字段下发。
> `temp_set` / `temp_water` 下发不改变制冷温度，暂不可用。

### 运行（Docker Compose）

```bash
cd gateway
# 先把 docker-compose.yml 里的 DIMO_PASS 改成你自己的密码
docker compose up -d --build
```

两个服务：

- `gateway` — 网关本体，`network_mode: host`，监听 `8610`（HTTP）和 `1883`（内嵌 mosquitto）。
  数据（历史库、定时任务）挂在 volume `gateway-data`。
- `wifi-agent` — 配网 agent，`privileged`，监听 `8611`，通过宿主机的 NetworkManager 扫描/连接 WiFi。

Web 控制台：<http://网关IP:8610>，默认账号 `admin`，密码由 `DIMO_PASS` 指定。

### 环境变量

| 变量 | 默认 | 说明 |
|------|------|------|
| `DIMO_HTTP_HOST` / `DIMO_HTTP_PORT` | `0.0.0.0` / `8610` | Web 控制台 + API 监听 |
| `DIMO_PK` | `LWC080000` | 设备 productKey（topic 前缀） |
| `DIMO_BROKER_HOST` / `DIMO_BROKER_PORT` | `127.0.0.1` / `1883` | 内嵌 MQTT broker |
| `DIMO_USER` / `DIMO_PASS` | `admin` / `changeme` | 控制台登录账号密码 |
| `DIMO_DATA_DIR` | 脚本所在目录 | sqlite 历史库、`schedules.json` 存放处 |
| `DIMO_HA_ENABLED` / `DIMO_HA_PREFIX` | `1` / `homeassistant` | Home Assistant MQTT Discovery |
| `DIMO_DEVICE_RECOVER` | `1` | 失联时通过设备 HTTP 接口重启模块 |
| `DIMO_DEVICE_IP` | 空（按 MAC 查 ARP） | 设备 IP，可写 `192.168.1.132` 或 `AABBCCDDEEFF=192.168.1.132` |
| `DIMO_DEVICE_OFFLINE_TIMEOUT` | `180` | 判定失联的秒数 |
| `DIMO_WIFI_AGENT` | `http://127.0.0.1:8611` | 配网 agent 地址 |

### 接入步骤

1. **局域网 DNS 劫持** — 在路由器（或 dnsmasq / AdGuard Home）里把 `iot-mqtt.dotelspt.com`
   解析到网关机 IP（如 `192.168.1.100`）。只需这一条，App 走自研客户端，不需要改包。
2. **给设备固定 IP** — 在路由器 DHCP 里按 MAC 绑定静态地址，避免 ARP 解析不到。
3. **起网关** — `docker compose up -d --build`，打开 `http://192.168.1.100:8610` 确认设备上线。
4. **WiFi 配网**（首次或换路由时）— 控制台里选 WiFi 填密码一键配网，
   或单机跑 `python3 gateway/provision_wifi.py "WiFi名" "密码"`（需先连上温控器热点）。

## android-app —— Android 客户端

纯 Java 写的轻量客户端，不依赖任何第三方库，直接用 SDK 命令行工具打包（见 `build.sh`）。

功能：局域网直连网关、设备开关/模式/温度控制、实时温度曲线、运行记录、定时任务、手动调温、静音（蜂鸣器）开关。

### 构建

```bash
cd android-app
ANDROID_SDK=/opt/android-sdk KS_PASS=<你的 keystore 密码> ./build.sh
# 产物：build/apk/dimo-app-signed.apk
```

脚本需要 Android SDK build-tools 35.0.0 与 platform android-35。
keystore 路径用 `KS_PATH` 指定（默认 `android-app/dimo-app.keystore`），别名 `KS_ALIAS`（默认 `dimoapp`）。

首次安装后，在 App 的"设置"里填网关地址（如 `http://192.168.1.100:8610`）和账号密码。

## 说明与边界

- 协议细节来自对原厂固件/App 的抓包与逆向，仅在本机局域网内做自有设备的互操作。
- 代码里出现的 IP、MAC、域名、密码均为**示例值**（`192.168.1.x` / `AABBCCDDEEFF` / `example.com` / `changeme`），
  实际使用请替换成你自己的。
- `iot-mqtt.dotelspt.com` 是设备固件写死的厂商域名，代码里必须保留才能说明劫持逻辑。
- 仅支持已逆向验证的机型（HF-LPT230 / PK `LWC080000`），其它机型协议可能不同。
