FROM python:3.13-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN useradd -m studio
ENV ENVIRONMENT=production
# Start as root only to hand the data folder (or a mounted disk) to the app user, then drop to it.
# --proxy-headers: rate limits apply to the real visitor behind the host's HTTPS proxy.
CMD ["sh", "-c", "mkdir -p data && chown -R studio data && exec setpriv --reuid=studio --regid=studio --init-groups uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
