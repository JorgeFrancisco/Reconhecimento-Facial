# imagem Debian com Python: o uniface/onnxruntime tem wheels prontos para ela (glibc)
FROM docker.io/library/python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# libs que o opencv precisa; ffmpeg ja vem embutido no opencv
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

RUN pip install "uniface[cpu]==4.3.0" "paho-mqtt>=2,<3" requests

WORKDIR /app
# copia o App e, se existir no servidor, a galeria inicial (não versionada)
COPY . /app/

CMD ["python", "-u", "-m", "adapters.homeassistant"]
