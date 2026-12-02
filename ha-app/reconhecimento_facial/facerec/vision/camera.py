"""Leitura da câmera numa thread, guardando só o quadro mais recente.

Sem isso, quando o processamento é mais lento que a câmera, os quadros se acumulam e a
imagem analisada fica atrasada. Aceita câmera de rede (rtsp://...), webcam (índice "0")
ou arquivo de vídeo.
"""

from __future__ import annotations

import os
import sys
import threading
import time

import cv2
import numpy as np

from ..log import log

OPEN_TIMEOUT_MS = 10000  # limite para abrir o stream
READ_TIMEOUT_MS = 10000  # limite para cada leitura (stream travado não prende a thread)
NO_FRAME_RECONNECT = 15.0  # s sem nenhum quadro bom: fecha e reconecta
MAX_FAILED_READS = 100  # leituras seguidas com falha antes de reconectar
FIRST_RETRY = 5  # s até tentar de novo; dobra a cada falha
MAX_RETRY = 120  # s (não martela o go2rtc nem a câmera)


class Camera:
    def __init__(self, source: str, webcam_size: tuple[int, int] = (640, 480)) -> None:
        self.source = source
        self.is_webcam = source.isdigit()
        self.webcam_size = webcam_size
        self.status = 'Conectando...'
        self.connected = False
        self.frame: np.ndarray | None = None
        self.seq = 0
        self.cond = threading.Condition()
        self.running = True
        if not self.is_webcam:
            os.environ.setdefault('OPENCV_FFMPEG_CAPTURE_OPTIONS', 'rtsp_transport;tcp')
        threading.Thread(target=self._loop, daemon=True).start()

    def _open(self) -> cv2.VideoCapture | None:
        if self.is_webcam:
            backend = cv2.CAP_DSHOW if sys.platform == 'win32' else cv2.CAP_ANY
            cap = cv2.VideoCapture(int(self.source), backend)
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*'MJPG'))
            # 640x480: a webcam entrega 30 fps; em 1280x720 cai para 5 fps
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.webcam_size[0])
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.webcam_size[1])
        else:
            cap = cv2.VideoCapture(
                self.source,
                cv2.CAP_FFMPEG,
                [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, OPEN_TIMEOUT_MS, cv2.CAP_PROP_READ_TIMEOUT_MSEC, READ_TIMEOUT_MS],
            )
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        if cap.isOpened():
            return cap
        cap.release()
        return None

    def _loop(self) -> None:
        wait = FIRST_RETRY
        while self.running:
            cap = self._open()
            if cap is None:
                self.status = f'Câmera indisponível, nova tentativa em {wait} s'
                log(self.status)
                time.sleep(wait)
                wait = min(wait * 2, MAX_RETRY)
                continue
            log('Câmera conectada')
            self.status, self.connected, wait = 'Conectado', True, FIRST_RETRY
            failures, last_ok = 0, time.time()
            while self.running and failures < MAX_FAILED_READS and time.time() - last_ok < NO_FRAME_RECONNECT:
                ok, frame = cap.read()
                if not ok:
                    failures += 1
                    time.sleep(0.02)
                    continue
                failures, last_ok = 0, time.time()
                with self.cond:
                    self.frame, self.seq = frame, self.seq + 1
                    self.cond.notify_all()
            self.connected = False
            cap.release()
            if self.running:
                self.status = 'Vídeo parou, reconectando'
                log(self.status)
                time.sleep(wait)

    def read(self) -> tuple[np.ndarray | None, int]:
        """Quadro mais recente e o número dele, sem esperar."""
        with self.cond:
            return self.frame, self.seq

    def wait(self, last_seq: int, timeout: float = 2.0) -> tuple[np.ndarray | None, int]:
        """Espera um quadro mais novo que `last_seq` (até `timeout` s)."""
        with self.cond:
            self.cond.wait_for(lambda: self.seq > last_seq or not self.running, timeout=timeout)
            return self.frame, self.seq

    def stop(self) -> None:
        self.running = False
        with self.cond:
            self.cond.notify_all()
