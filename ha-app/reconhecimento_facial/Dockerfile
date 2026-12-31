# imagem Debian com Python: o uniface/onnxruntime tem wheels prontos para ela (glibc)
FROM docker.io/library/python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1

# libs que o opencv precisa; o ffmpeg com os drivers de video da Intel (VAAPI) le as cameras RTSP
# decodificando na placa de video (o ffmpeg embutido no opencv so usa o processador)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
        ffmpeg intel-media-va-driver i965-va-driver vainfo \
    && rm -rf /var/lib/apt/lists/*

# modelos de rosto na placa de video (opcao video_card): driver OpenCL da linha antiga da Intel, a unica que atende placas
# de antes da 12a geracao, como a UHD 600. Tem de ser a 24.35.30872.36: o driver do Debian (22.43) e os outros anteriores
# travam a placa nos kernels 5.17 ou mais novos (github.com/intel/compute-runtime/issues/679)
RUN apt-get update && apt-get install -y --no-install-recommends ocl-icd-libopencl1 curl ca-certificates \
    && mkdir /neo && cd /neo \
    && NEO=https://github.com/intel/compute-runtime/releases/download/24.35.30872.36 \
    && IGC=https://github.com/intel/intel-graphics-compiler/releases/download/igc-1.0.17537.24 \
    && curl -fsSL --remote-name-all $NEO/intel-opencl-icd-legacy1_24.35.30872.36_amd64.deb $NEO/libigdgmm12_22.5.0_amd64.deb \
        $IGC/intel-igc-core_1.0.17537.24_amd64.deb $IGC/intel-igc-opencl_1.0.17537.24_amd64.deb \
    && echo "bbe71e4f414259e06a10cde72c29a2bd78d41b2bb2f6f8463b1806797fe66e85  intel-opencl-icd-legacy1_24.35.30872.36_amd64.deb" > soma \
    && echo "cc29d14df83cff1b3c6a66baa39257f0211b168ab43a99c2dc62a3734431bc23  libigdgmm12_22.5.0_amd64.deb" >> soma \
    && echo "c1e1ecdfe2064c047c552651cfdcdafc504f2033afafba65654338b880048b67  intel-igc-core_1.0.17537.24_amd64.deb" >> soma \
    && echo "dd016400f87fa2b6a9fa9fbcca7eb4a2629174a29de679709f9bec5cede88b0e  intel-igc-opencl_1.0.17537.24_amd64.deb" >> soma \
    && sha256sum -c soma && dpkg -i *.deb && cd / && rm -r /neo /var/lib/apt/lists/*

# versoes exatas, iguais as do requirements.txt (computador e CI). O opencv-python e o pacote que o uniface
# ja instala: nao somar o opencv-python-headless, que escreve na mesma pasta cv2
RUN pip install "uniface[cpu]==4.3.0" "opencv-python==5.1.0.95" "numpy==2.4.6" "paho-mqtt==2.2.0" "requests==2.34.2" "websocket-client==1.9.2" "openvino==2026.5.1"

WORKDIR /app
# copia o App e, se existir no servidor, a galeria inicial (não versionada)
COPY . /app/

CMD ["python", "-u", "-m", "adapters.homeassistant"]
