#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
温控器 WiFi 配网工具（不依赖厂家 App）

协议来源：反编译 com.dimo.smart.heatpump 得到，App 配网流程本质是 SoftAP 配网：
  1. 温控器进入配网模式后开启自己的 AP 热点；
  2. 手机/电脑连上该热点，热点网关固定 10.10.100.254；
  3. App 用 TCP 连 10.10.100.254:8899，发送一帧：
        [4 字节大端 body 长度][UTF-8 JSON body]
     body = {"ssid":"家庭WiFi名","pwd":"密码","code":"<32位hex随机串>"}
     （对应 HomeWifiBean + DefaultSendBean.parse()：4 字节长度头 + JSON）
  4. 温控器收到后去连家庭 WiFi，热点随即消失。

用法（在能连 WiFi 热点的电脑/树莓派上运行）：
  1) 让温控器进入配网模式（开热点）。通常是：断电重启后未配置时自动开热点，
     或长按面板 WIFI/配网键数秒，具体看说明书；能搜到温控器热点即成功。
  2) 把电脑 WiFi 连到温控器热点。
  3) 运行：
        python3 provision_wifi.py "家庭WiFi名" "密码"
  4) 观察温控器热点是否消失；再去路由器 DHCP 客户端列表确认温控器拿到 IP。

只想生成数据帧、用手机 TCP 调试工具手动发送时：
        python3 provision_wifi.py "家庭WiFi名" "密码" --hex
"""
import json
import socket
import sys
import uuid

HOST = "10.10.100.254"
PORT = 8899


def build_frame(ssid: str, pwd: str, code: str) -> bytes:
    # 紧凑 JSON，键顺序与 App 的 fastjson JSONObject 一致；
    # ensure_ascii=False：中文 SSID/密码原样 UTF-8 编码（fastjson 同样不转义），
    # 避免固件的简易 JSON 解析器无法识别 \uXXXX 转义。
    body = json.dumps(
        {"ssid": ssid, "pwd": pwd, "code": code},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return len(body).to_bytes(4, "big") + body


def main() -> None:
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)

    ssid, pwd = sys.argv[1], sys.argv[2]
    code = uuid.uuid4().hex  # 32 位 hex，与 App 一致
    frame = build_frame(ssid, pwd, code)

    if "--hex" in sys.argv:
        print("帧内容(UTF-8):", frame[4:].decode("utf-8"))
        print("HEX 帧(前4字节=大端长度):", frame.hex())
        print("\n手机 TCP 工具中：连 10.10.100.254:8899，以 HEX 方式发送上面这串。")
        return

    print(f"[*] 连接温控器 {HOST}:{PORT} ...")
    try:
        with socket.create_connection((HOST, PORT), timeout=10) as s:
            s.sendall(frame)
            print(f"[+] 已发送: ssid={ssid}  code={code}")
            s.settimeout(5)
            try:
                data = s.recv(4096)
                print(f"[+] 设备回包: {data!r}")
            except socket.timeout:
                print("[*] 无回包（部分固件不回包，属正常）")
    except OSError as e:
        print(f"[-] 连接失败: {e}")
        print("    请确认：① 电脑已连上温控器热点 ② 温控器处于配网模式"
              " ③ 能 ping 通 10.10.100.254")
        sys.exit(2)

    print("[*] 等待温控器连接家庭 WiFi（其热点会消失），"
          "随后到路由器 DHCP 列表确认温控器拿到 IP。")


if __name__ == "__main__":
    main()
