FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# 安装 k6（压测在 uvicorn 进程内用 subprocess 调 k6，二进制必须在镜像里）。
# 主机先下载好 tarball 放到 backend/k6.tar.gz（构建脚本自动处理），再 COPY 进镜像，
# 避免 Docker 构建 daemon 无代理时连不上 GitHub。
COPY k6.tar.gz /tmp/k6.tar.gz
RUN tar -xzf /tmp/k6.tar.gz -C /tmp && \
    cp /tmp/k6-*/k6 /usr/local/bin/k6 && \
    chmod +x /usr/local/bin/k6 && \
    rm -rf /tmp/k6*

ARG PIP_INDEX_URL=https://pypi.org/simple
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i "$PIP_INDEX_URL" \
    && python -m playwright install --with-deps chromium

RUN apt-get update && apt-get install -y --no-install-recommends iproute2 && rm -rf /var/lib/apt/lists/*

COPY . .

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
