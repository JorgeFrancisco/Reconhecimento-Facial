"""Câmeras que o programa do computador oferece na tecla "c".

- Webcams: índices que abrem e entregam um quadro (procurados numa thread, sem travar a janela).
- Câmeras de rede: uma por linha em <data>/cameras.txt ("Nome=rtsp://..."); o arquivo fica fora
  do git, junto com a galeria, então os endereços da casa não vão para o repositório. Com dois
  streams, como no App do HA: "Nome=principal | secundário".
- A última câmera escolhida fica em <data>/camera_atual.txt e vale quando o programa abre sem --source.
"""

from __future__ import annotations

import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import cv2

MAX_WEBCAMS = 5  # índices procurados (0 a 4)
NETWORK_FILE = 'cameras.txt'
LAST_FILE = 'camera_atual.txt'
NETWORK_TEMPLATE = """# Câmeras de rede para a tecla "c" do programa do computador, uma por linha: Nome=endereço
# Linhas começando com # são ignoradas. Com dois streams (como a opção detect_source do App do HA):
# Nome=principal | secundário
# Escritório=rtsp://usuario:senha@IP_DA_CAMERA:554/cam/realmonitor?channel=1&subtype=0 | rtsp://IP_DO_HA:8554/escritorio_sub
"""


@dataclass(frozen=True)
class Source:
    name: str
    source: str  # índice da webcam ("0") ou endereço (o principal, com dois streams)
    detect_source: str = ''  # secundário, como a opção detect_source do App do HA

    @property
    def is_webcam(self) -> bool:
        return self.source.isdigit()


def network_sources(data: Path) -> list[Source]:
    """Câmeras de rede do arquivo (cria um modelo comentado se ele não existir)."""
    path = data / NETWORK_FILE
    if not path.exists():
        data.mkdir(parents=True, exist_ok=True)
        path.write_text(NETWORK_TEMPLATE, encoding='utf-8')
    found = []
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        name, address = (part.strip() for part in line.split('=', 1))
        main, _, sub = (part.strip() for part in address.partition('|'))
        if name and main:
            found.append(Source(name, main, sub))
    return found


def last_source(data: Path) -> str | None:
    path = data / LAST_FILE
    try:
        text = path.read_text(encoding='utf-8').strip()
    except OSError:
        return None
    return text or None


def save_last_source(data: Path, source: str) -> None:
    data.mkdir(parents=True, exist_ok=True)
    (data / LAST_FILE).write_text(source + '\n', encoding='utf-8')


def _webcam_works(index: int) -> bool:
    backend = cv2.CAP_DSHOW if sys.platform == 'win32' else cv2.CAP_ANY
    cap = cv2.VideoCapture(index, backend)
    try:
        if not cap.isOpened():
            return False
        ok, frame = cap.read()
        return bool(ok) and frame is not None
    finally:
        cap.release()


class WebcamFinder:
    """Procura as webcams numa thread; `found` guarda o último resultado."""

    def __init__(self) -> None:
        self.found: list[int] = []
        self.searching = False
        self._lock = threading.Lock()

    def search(self, in_use: int | None = None) -> None:
        """Começa uma procura (a webcam em uso não é aberta de novo: conta como encontrada)."""
        with self._lock:
            if self.searching:
                return
            self.searching = True
        threading.Thread(target=self._run, args=(in_use,), daemon=True).start()

    def _run(self, in_use: int | None) -> None:
        # índices sem webcam fazem o OpenCV escrever avisos no console: silencia só durante a procura
        logging = getattr(cv2, 'utils', None) and getattr(cv2.utils, 'logging', None)
        level = logging.getLogLevel() if logging else None
        try:
            if logging:
                logging.setLogLevel(logging.LOG_LEVEL_SILENT)
            self.found = [i for i in range(MAX_WEBCAMS) if i == in_use or _webcam_works(i)]
        finally:
            if logging:
                logging.setLogLevel(level)
            self.searching = False


def find_source(data: Path, source: str) -> Source:
    """A câmera do arquivo com este endereço (com o secundário dela), ou só o endereço."""
    return next((s for s in network_sources(data) if s.source == source),
                Source(f'Webcam {source}' if source.isdigit() else 'Câmera', source))


def choices(finder: WebcamFinder, data: Path, current: str) -> list[Source]:
    """Lista para a tecla "c": webcams encontradas e câmeras de rede (a atual entra mesmo se não achada)."""
    webcams = [Source(f'Webcam {i}', str(i)) for i in finder.found]
    if current.isdigit() and current not in {s.source for s in webcams}:
        webcams.insert(0, Source(f'Webcam {current}', current))
    network = network_sources(data)
    if not current.isdigit() and current not in {s.source for s in network}:
        network.insert(0, Source('Atual (--source)', current))
    return webcams + network
