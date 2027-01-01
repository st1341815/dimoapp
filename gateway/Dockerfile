FROM python:3.11-alpine

WORKDIR /app

# 内嵌 MQTT broker 用 mosquitto（与 gateway 同容器，替代独立 dimo-mqtt 容器）；
# paho-mqtt 是 gateway 的 MQTT 客户端依赖。
RUN apk add --no-cache mosquitto \
    && pip install --no-cache-dir paho-mqtt==2.1.0

COPY gateway.py notify.py index.html ./
COPY favicon.ico favicon.png apple-touch-icon.png ./
COPY mosquitto.conf /etc/mosquitto/mosquitto.conf
COPY entrypoint.sh ./
RUN chmod +x entrypoint.sh

# 定时任务 schedules.json 持久化目录（用 volume 挂载，容器重建不丢）
ENV DIMO_DATA_DIR=/data
VOLUME ["/data"]

EXPOSE 8610 1883

ENTRYPOINT ["./entrypoint.sh"]
