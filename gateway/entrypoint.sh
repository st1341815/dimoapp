#!/bin/sh
set -e

# 先起内嵌 mosquitto broker（与 gateway 同容器，同生共死），
# 替代独立 dimo-mqtt 容器，消除「broker 被单独重启 → 设备掉线不自愈」的故障点。
mosquitto -c /etc/mosquitto/mosquitto.conf &
MQTT_PID=$!

# 等 broker 就绪再启动 gateway，避免首次 MQTT 连接被拒
sleep 1

# gateway 前台运行；进程退出即容器结束，mosquitto 随之回收
exec python gateway.py
