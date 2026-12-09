FROM python:3.12-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY . .

# Di container server harus bind 0.0.0.0 agar bisa diakses dari luar.
# Deteksi cookie otomatis dari browser tidak tersedia di container
# (tidak ada profil browser) — gunakan tempel cookie manual.
ENV HOST=0.0.0.0 PORT=8765
EXPOSE 8765

CMD ["python3", "server.py"]
