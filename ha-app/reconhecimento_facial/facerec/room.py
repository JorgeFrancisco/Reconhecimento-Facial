"""Os vídeos de um cômodo e o processamento de cada quadro: o mesmo no App do HA e no computador.

Com um stream só, o vídeo (`source`) faz tudo. Com dois (`detect_source`):
- o secundário fica sempre aberto: dita o ritmo, acha e acompanha os rostos, mede o movimento e a
  luz e dá o quadrado do vídeo;
- o principal só abre quando precisa (movimento, rosto, alguém no cômodo, cadastro) e fecha
  depois de DETAIL_IDLE s sem nada disso; com ele aberto, o reconhecimento usa o recorte dele.
  Se o recorte dele para de achar o rosto que o secundário vê com folga (ver STUCK_DETAIL_AFTER),
  o leitor dele travou e é reaberto.
"""

from __future__ import annotations

import dataclasses
import time

import cv2
import numpy as np

from .engine import DETAIL_IDLE, FrameResult
from .log import log
from .vision.camera import Camera, process_cpu_seconds
from .vision.dual import SYNC_TOLERANCE, scale_face, stretch

MAIN_MISSING = 15.0  # s com o principal aberto e sem imagem até contar como câmera desconectada
IN_VIEW = 1.5  # s desde o último quadro com o rosto para contar como "na imagem agora"


class RoomVideo:
    def __init__(self, camera, engine, fps: float, mirror: bool = False) -> None:
        self.camera, self.engine = camera, engine
        self.fps = fps + 1  # um quadro a mais por segundo do que o App analisa: sempre há um novo
        self.mirror = mirror  # webcam: mostrada espelhada (só com um stream)
        self.video: Camera | None = None  # principal (ou o único stream)
        self.detect: Camera | None = None  # secundário (opção detect_source), sempre aberto
        self.on = False  # reconhecimento do cômodo ligado
        self.main_size: tuple[int, int] | None = None  # altura e largura do principal (última imagem)
        self.main_at = 0.0  # última imagem do principal, ou quando ele foi aberto (relógio monotônico)
        self.last_seq = 0
        # imagem e rostos do mesmo momento, para a lista e a malha (ver live_faces)
        self.frame: np.ndarray | None = None
        self.faces: list = []
        self.faces_at = 0.0

    def faces_in_view(self, now: float) -> list:
        """Os rostos que estão na imagem agora (`now` no relógio monotônico)."""
        return self.faces if now - self.faces_at < IN_VIEW else []

    # ---------------------------------------------------------- streams ---
    @property
    def pacing(self) -> Camera | None:
        """O stream que fica sempre aberto e dita o ritmo."""
        return self.detect if self.detect is not None else self.video

    @property
    def connected(self) -> bool:
        return self.pacing is not None and self.pacing.connected and not self._main_missing()

    def _main_missing(self) -> bool:
        """Dois streams: o secundário acha os rostos, mas sem o principal ninguém é reconhecido (e,
        antes da primeira imagem dele, nada é analisado): o cômodo parecia vazio com gente nele.
        Fechado para economizar não conta: ele reabre no primeiro movimento."""
        if self.detect is None:
            return False
        return self.main_size is None or (self.video is not None and time.monotonic() - self.main_at >= MAIN_MISSING)

    def open(self) -> None:
        log(f'Reconhecimento {self.camera.of_room}: abrindo o vídeo')
        self.on, self.last_seq = True, 0
        if self.camera.detect_source:
            self.detect = Camera(self.camera.detect_source, max_fps=self.fps)
        else:
            self.video = Camera(self.camera.source, max_fps=self.fps)

    def close(self) -> None:
        log(f'Reconhecimento {self.camera.of_room}: vídeo fechado')
        self.on = False
        for video in (self.video, self.detect):
            if video is not None:
                video.stop()
        self.video = self.detect = None
        self.engine.pause()
        self.frame, self.faces, self.faces_at = None, [], 0.0

    def sync_detail(self) -> None:
        """Com dois streams: abre o principal com movimento, rosto ou alguém no cômodo, e fecha
        depois de DETAIL_IDLE s sem nada disso (o secundário continua vendo tudo).

        Enquanto o principal não mandou nenhuma imagem, ele fica aberto: sem o tamanho dele, nenhum
        quadro é analisado (ver step), e o motor nunca veria o movimento ou o rosto que o reabriria.
        """
        if not self.on or self.detect is None:
            return
        if self.video is not None and (stuck := self.engine.detail_stuck()):  # imagem inútil chegando no ritmo: só reabrir o leitor resolve
            log(f'Reconhecimento {self.camera.of_room}: reabrindo o stream principal ({stuck})')
            self.video.stop()
            self.video = Camera(self.camera.source, max_fps=self.fps)
            self.engine.forget_detail_misses()
            return
        wanted = self.engine.wants_detail() or self.main_size is None
        if wanted and self.video is None:
            log(f'Reconhecimento {self.camera.of_room}: abrindo o stream principal')
            self.video = Camera(self.camera.source, max_fps=self.fps)
            self.main_at = time.monotonic()
            self.engine.forget_detail_misses()
        elif not wanted and self.video is not None:
            log(f'Reconhecimento {self.camera.of_room}: stream principal fechado '
                f'({DETAIL_IDLE / 60:.0f} min sem movimento e ninguém no cômodo)')
            self.video.stop()
            self.video = None

    def videos(self) -> list[tuple[str, Camera]]:
        """Os streams abertos, com o nome para o log."""
        found = [(self.camera.room, self.video)] if self.video is not None else []
        if self.detect is not None:
            found.append((f'{self.camera.room} secundário', self.detect))
        return found

    def wait(self, timeout: float = 1.0) -> bool:
        """Espera um quadro novo do stream que dita o ritmo (o programa do computador)."""
        pacing = self.pacing
        if pacing is None:
            time.sleep(timeout)
            return False
        return pacing.wait(self.last_seq, timeout)[0] is not None

    # ----------------------------------------------------------- quadro ---
    def step(self) -> tuple[FrameResult, tuple[int, int]] | None:
        """Analisa o quadro novo, se houver: (resultado, altura e largura das coordenadas dos rostos)."""
        pacing = self.pacing
        if not self.on or pacing is None:
            return None
        detail, synced, size = None, True, None
        if self.detect is not None:  # dois streams: o secundário dita o ritmo, o principal dá o detalhe
            frame, seq = pacing.read()
            if self.video is not None and (detail := self.video.read()[0]) is not None:
                self.main_size, self.main_at = detail.shape[:2], time.monotonic()
                synced = abs(pacing.frame_time - self.video.frame_time) <= SYNC_TOLERANCE
            size = self.main_size
            if size is None:  # o principal ainda não chegou nenhuma vez: as caixas precisam da escala dele
                return None
        else:
            frame, seq = pacing.read()
        if frame is None or seq == self.last_seq:
            return None
        self.last_seq = seq
        if self.mirror and self.detect is None:
            frame = cv2.flip(frame, 1)
        result = self.engine.process(frame, detail=detail, detail_synced=synced, detail_size=size)
        if result.detected:
            self.frame, self.faces = self.live_faces(frame, detail, synced, size, result.faces)
            self.faces_at = time.monotonic()
        return result, (size if size is not None else frame.shape[:2])

    def live_faces(self, frame, detail, synced: bool, size, faces: list) -> tuple:
        """Imagem e rostos para a lista e a malha, sempre do mesmo momento.

        Com o principal em sincronia, o detalhe dele. Atrasado ou fechado, o secundário (na
        proporção do principal), que está em dia com o quadrado: um pouco menos de detalhe, mas a
        malha não fica para trás nem some.
        """
        if self.detect is None:
            return frame, faces
        if detail is not None and synced:
            return detail, faces
        height, width = size
        small = stretch(frame, width / height)
        sx, sy = small.shape[1] / width, small.shape[0] / height
        return small, [dataclasses.replace(v, face=scale_face(v.face, sx, sy)) for v in faces]


class MinuteReport:
    """Resumo de cada minuto no log: o do motor de cada cômodo, a CPU e o atraso de cada stream."""

    def __init__(self) -> None:
        self._cpu_mark: tuple | None = None

    def run(self, rooms: list[RoomVideo]) -> None:
        reported = False
        for room in rooms:
            report = room.engine.stats_report(time.time())
            if report and room.on:  # desligado: sem resumo de minuto zerado
                log(report)
                reported = True
        if reported:
            self.log_cpu(rooms)

    def log_cpu(self, rooms: list[RoomVideo]) -> None:
        """CPU do último minuto, em % de um núcleo: o App (Python) e o ffmpeg de cada stream."""
        spent, now = process_cpu_seconds(), time.time()
        mark, self._cpu_mark = self._cpu_mark, (spent, now)
        parts = []
        if spent is not None and mark is not None and mark[0] is not None:
            parts.append(f'App {100 * (spent - mark[0]) / (now - mark[1]):.0f}%')
        for room in rooms:
            for name, video in room.videos():
                cpu = video.ffmpeg_cpu()
                if cpu is not None:
                    parts.append(f'ffmpeg {name} {cpu:.0f}%')
        if parts:
            log(f'[CPU 1 min, % de um núcleo] {", ".join(parts)}')
        delays = []
        for room in rooms:
            for name, video in room.videos():
                delay = video.take_delay()
                if delay is not None:
                    delays.append(f'{name} médio {delay[0]:.1f} s, máximo {delay[1]:.1f} s')
        if delays:
            log(f'[Atraso do vídeo 1 min] {"; ".join(delays)}')
