FROM python:3.10-slim

WORKDIR /app

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    COOKIE_FILE=/app/data/cookies.json

RUN ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY *.py ./

# cookie 落盘目录，docker-compose 里挂成 volume 才能跨容器重建保留登录态
RUN mkdir -p /app/data
VOLUME ["/app/data"]

CMD ["python", "scheduler.py"]
