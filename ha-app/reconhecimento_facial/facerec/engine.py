"""Motor do reconhecimento de UMA câmera: recebe quadros, mantém trilhas e presença, reconhece e aprende.

A luz do ambiente fica em `room_light.py`, o ritmo da detecção em `pace.py` e a decisão de abrir ou
reabrir o stream principal em `detail_watch.py`.

A galeria e o cadastro de pessoas novas são comuns a todas as câmeras (veja `hub.py`).
É o mesmo motor no App do HA e no programa do computador; só a saída muda (MQTT ou janela).
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from .config import CameraConfig, Settings
from .confirm import RETRY, Confirmer
from .detail_watch import DETAIL_IDLE, DetailWatch
from .enrollment import MIN_SAMPLES_ENROLL, Enrollment
from .exclusion import Exclusion
from .ignored import IgnoredFaces
from .i18n import t
from .false_faces import FalseFaces
from .gallery import PHOTO_IMPROVEMENT, Gallery, Identity, Match
from .gallery.sample import SampleInfo, info_of, merge_info, with_info
from .guided import UNCLEAR, Guided, side_flaw
from .liveness import ATTACK, DOUBTFUL, INFRARED, MIN_LIVE, NO_MODEL, Liveness, Proof
from .liveness import TOO_CLOSE as FACE_TOO_CLOSE
from .log import error_text, log, note, record
from .models import face_crop, face_embedding
from .passages import (
    BAD_FACE, GOOD_UNKNOWN, LOOKALIKE, MIN_FRAMES, NOT_LIVE, RECOGNIZED, TOO_CLOSE, UNCERTAIN, PassageLog, Reading, angle_label, angle_text,
    counted, light_text, passage_row, place_text, reading_rows, readings_text, short_name, signed, summarize,
)
from .pace import ACTIVE_AFTER_TRIGGER, DetectionPace
from .photo_swap import PhotoSwap
from .presence import Presence
from .records import IGNORED, PASSAGES, SECOND
from .room_light import RoomLight
from .second_opinion import SecondOpinion
from .still_photo import PHOTO_AFTER, PHOTO_AGAIN, PhotoPlaces
from .tracking import TRACK_VALIDITY, Track, Tracker, box_of
from .vision.light import LOW, NORMAL, REF_LOW, LightReference, face_brightness, face_light
from .vision.dual import iou, refine_face, scale_face, stretch
from .vision.motion import MotionGate
from .vision.compact import CompactImage, around_face
from .vision.quality import QualityModels, face_crop_jpeg, face_side, is_frontal, sharpness_of

__all__ = ['DETAIL_IDLE', 'Engine', 'FaceView', 'FrameResult']  # o que os outros módulos usam daqui

SINGLE_PERSON_EXTRA = 0.08  # com uma pessoa só na galeria, exige mais semelhança para dar o nome
LOOKALIKE_SLACK = 0.10  # semelhança >= limiar - folga a alguém conhecido não vira pessoa nova
# s que um rosto acompanhado mantém o nome reconhecido em quadros ruins, ou sem o rosto ser achado no principal
NAME_INHERITANCE = 10.0
NO_LIVENESS = 'sem_prova_de_vida (o modelo não carregou ou falhou)'
LEARN_INTERVAL = 15.0  # s entre amostras novas guardadas da mesma trilha
LIGHT_EVERY = 0.95  # s entre medidas da luz do ambiente com a imagem parada (1 por segundo, com folga para o ritmo do vídeo)
MIN_DETECTION_CONFIDENCE = 0.7
MIN_FACE_SIDE = 24  # px
MIN_ENROLL_CONFIDENCE = 0.8
SURE_FRAMES = 8  # leituras da mesma trilha para um rosto valer mesmo tendo aparecido com a imagem parada
MAX_PASSAGES = 50  # resumos de passagem guardados na memória
ANGLE_EVERY = 0.5  # s entre medidas do ângulo do mesmo rosto (só registro, para o log e o histórico)
ANGLES_SHOWN = 3  # medidas na média do ângulo mostrado ao vivo
ANGLE_RETRY = 600.0  # s até medir o ângulo de novo depois de um erro (ex.: sem internet para baixar o modelo)
ANGLE_IN_VIEW = 5.0  # s sem ver o rosto ou sem medir até o ângulo dele deixar de valer como o de agora
QUALITY_EVERY = 2.0  # s entre notas de qualidade do mesmo rosto (registro da luz no rosto; ~15 ms cada)
# Rosto ignorado: trilha com tantos quadros, nenhum bom e nunca parecida com ninguém (ex.: um bicho
# deitado na poltrona). Deixa de ser reconhecida (só conferida de vez em quando), não mantém a
# detecção acelerada e não vira passagem. Rosto bom ou parecido com alguém volta ao normal na hora.
IGNORE_AFTER_FRAMES = 20
IGNORE_MAX_SIM = 0.30
IGNORE_RECHECK = 3.0  # s entre conferências do rosto ignorado
IGNORE_MEMORY = 120.0  # s que o lugar de um rosto ignorado já começa ignorado (o bicho mexeu a cabeça)
IGNORE_PLACE_IOU = 0.3  # caixas menos sobrepostas que isto: o rosto saiu do lugar (alguém andando, não o bicho deitado)


@dataclass
class FaceView:
    """Um rosto do quadro já interpretado, para desenhar (malha no HA, janela no computador)."""

    face: Any  # rosto do detector (bbox, confidence, landmarks)
    title: str  # nome, "Incerto", "Desconhecido", "Pessoa nova"
    detail: str
    sim: float
    known: bool
    track_id: int
    identity_id: str | None = None
    outcome: str = RECOGNIZED  # o que o motor concluiu (passages): as decisões usam isto, nunca os textos
    new_person: bool = False  # desconhecido com amostras para virar oferta de cadastro


@dataclass
class FrameResult:
    detected: bool  # se a detecção rodou neste quadro (ritmo adaptativo)
    faces: list[FaceView]
    # rostos para o quadrado do painel: todos os detectados (menos os ignorados), mesmo os que
    # ficaram sem reconhecer neste quadro (stream principal fora de sincronia)
    marks: list


@dataclass
class _Source:
    """De onde saem os rostos de um quadro: as imagens e o que vale para todos eles."""

    frame: np.ndarray
    detail: np.ndarray | CompactImage | None  # imagem do principal (None: fechado, ou um stream só)
    dual: bool
    synced: bool
    exposure_stable: bool
    people: list  # rostos que contam como pessoa na imagem (ver _people)

    def faces_with(self, face) -> int:
        """Quantas pessoas há na imagem, contando sempre a deste rosto."""
        return 1 + sum(other is not face for other in self.people)


class _PartField:
    """Campo que uma das partes do motor guarda, lido e trocado também pelo motor."""

    def __init__(self, part: str, name: str) -> None:
        self.part, self.name = part, name

    def __get__(self, engine, _owner=None):
        return self if engine is None else getattr(getattr(engine, self.part), self.name)

    def __set__(self, engine, value) -> None:
        setattr(getattr(engine, self.part), self.name, value)


class Engine:
    light = _PartField('room_light', 'current')  # luz do ambiente para o HA
    night = _PartField('room_light', 'night')
    light_reference = _PartField('room_light', 'reference')
    _active_until = _PartField('pace', 'active_until')
    _last_detection = _PartField('pace', 'last_detection')
    _quiet = _PartField('pace', 'quiet')
    _detail_wanted_at = _PartField('detail_watch', 'wanted_at')

    def __init__(self, settings: Settings, camera: CameraConfig, gallery: Gallery, detector, recognizer,
                 quality: QualityModels, liveness: Liveness, enrollment: Enrollment, guided: Guided,
                 light_reference: LightReference | None = None, refiner=None) -> None:
        self.settings, self.camera = settings, camera
        self.refiner = refiner  # detector pequeno para achar o rosto no recorte do stream principal
        self.room_light = RoomLight(camera, light_reference)
        self._light_at = float('-inf')  # última medida da luz
        self.gallery, self.enrollment, self.guided = gallery, enrollment, guided
        self.detector, self.recognizer, self.quality, self.liveness = detector, recognizer, quality, liveness
        self.confirmer = Confirmer(settings, gallery, quality, liveness, camera.room, camera.slug)  # pessoa confirmada (desligado por padrão)
        self.tracker = Tracker()
        self.presence = Presence(settings.presence_timeout)
        self.motion = MotionGate(settings.motion_sensitivity)
        self.photos_version = 0  # muda quando a foto de alguém deste ambiente muda
        self.photo_swap: PhotoSwap | None = None  # "Trocar foto do ID" (o Hub liga): só a câmera escolhida troca a foto
        self.second: SecondOpinion | None = None  # segundo modelo, para os rostos em dúvida (o Hub liga, pela opção)
        self.pace = DetectionPace(settings)
        self._last_frame = 0.0
        self.detail_watch = DetailWatch(time.time())
        self.follow_misses: Counter = Counter()  # por que o rosto não foi só acompanhado (log de minuto)
        self.measure_angle = False  # interruptor "Medir ângulo do rosto": roda um modelo a mais, só para o registro
        self._angle_retry_at = 0.0  # até lá o ângulo não é medido (deu erro)
        self._learn_note = ''  # em que luz a última amostra aprendida foi guardada e por quê (passagem)
        self.passages: list[dict] = []  # o resumo das últimas passagens terminadas
        self.photo_places = PhotoPlaces()
        self.exclusion = Exclusion()  # região marcada na página do App, onde rosto pequeno não conta
        self.hidden = IgnoredFaces()  # os que ela ignorou, para o log
        self.seen: tuple[np.ndarray, float] | None = None  # última imagem analisada e a proporção certa dela
        self._ignored_spots: list[tuple[tuple, float]] = []  # (caixa, até quando) de rostos ignorados
        self.false_faces = FalseFaces()  # objetos confundidos com rosto: não contam como mais uma pessoa
        self.minute: dict[str, Any] = {}  # os contadores do último minuto fechado, para as estatísticas
        self._reset_stats(time.time())

    # ------------------------------------------------------------ apoio ---
    def _reset_stats(self, now: float) -> None:
        self.stats: dict[str, Any] = {'frames': 0, 'detections': 0, 'ms_det': 0.0, 'faces': 0, 'ms_rec': 0.0, 'followed': 0,
                      'waited': 0, 'uncertain': 0, 'learned': 0, 'learn_refused': Counter(), 'ignored': 0,
                      'color': 0.0, 'brightness': 0.0, 'bright_part': 0.0, 'face_brightness': 0.0, 'night_frames': 0,
                      'color_frames': 0, 'color_bright_part': 0.0, 'camera_motion': 0, 'quiet_frames': 0,
                      'unsynced': 0, 'refine_miss': 0, 'no_detail': 0, 'second_named': 0, 'excluded': 0,
                      'found': 0, 'objects': 0, 'rejected': Counter()}
        self._stats_since = now
        self.motion.max_motion = 0.0

    def stats_report(self, now: float, every: float = 60.0) -> str | None:
        """Resumo do último minuto por extenso (em colunas, fica em `minute_row`); None se ainda não deu o tempo."""
        if now - self._stats_since < every:
            return None
        s = self.stats
        refused = sum(s['learn_refused'].values())
        reasons = ', '.join(f'{r} {n}' for r, n in s['learn_refused'].most_common())
        face_light = f"{s['face_brightness'] / s['faces']:.0f}" if s['faces'] else '-'
        if s['color_frames']:  # minuto com cor (sem infravermelho): entra na referência de dia
            self.light_reference.add_minute(time.strftime('%Y-%m-%d', time.localtime(now)),
                                            s['color_bright_part'] / s['color_frames'])
        ref = self.light_reference.value
        line = (
            f"[{self.camera.room}] [1 min] quadros={s['frames']} detecções={s['detections']} "
            f"({s['ms_det'] / max(s['detections'], 1):.0f} ms cada) rostos={s['faces']} "
            f"({s['ms_rec'] / max(s['faces'], 1):.0f} ms cada) acompanhados={s['followed']} "
            f"esperaram={s['waited']} ignorados={s['ignored']} incertos={s['uncertain']} "
            f"aprendeu={s['learned']} recusou_aprender={refused}{f' ({reasons})' if reasons else ''} "
            f"movimento_max={self.motion.max_motion:.4f} cor={s['color'] / max(s['frames'], 1):.1f} "
            f"brilho={s['brightness'] / max(s['frames'], 1):.0f} "
            f"brilho_claro={s['bright_part'] / max(s['frames'], 1):.0f} "
            f"brilho_rosto={face_light} "
            f"referencia={f'{ref:.0f}' if ref else '-'} "
            f"pouca_luz={s['night_frames']}/{s['frames']}"
            + (f" movimento_camera={s['camera_motion']}" if self.camera.motion_entity else '')
            + f" economia={s['quiet_frames']}/{s['frames']}"
            + (f" sem_sincronia={s['unsynced']} recorte_sem_rosto={s['refine_miss']}"
               f" sem_principal={s['no_detail']}"
               if self.camera.detect_source else '')
            + (f" na_exclusao={s['excluded']} ({self.exclusion.state})" if self.exclusion.cells else '')
            + (f" segundo_modelo={s['second_named']}" if self.second is not None else '')
            + (f" nao_confirmou=({', '.join(f'{r} {n}' for r, n in self.confirmer.refused.most_common())})"
               if self.confirmer.refused else '')
            + (f" nao_acompanhou=({', '.join(f'{r} {n}' for r, n in self.follow_misses.most_common())})"
               if self.follow_misses else '')
        )
        frames = max(s['frames'], 1)
        self.minute_row = {
            'frames': s['frames'], 'detections': s['detections'], 'detection_ms': round(s['ms_det'] / max(s['detections'], 1), 1),
            'faces': s['faces'], 'face_ms': round(s['ms_rec'] / max(s['faces'], 1), 1), 'followed': s['followed'], 'waited': s['waited'],
            'ignored': s['ignored'], 'uncertain': s['uncertain'], 'learned': s['learned'], 'learn_refused': refused, 'learn_reasons': reasons or None,
            'motion': round(self.motion.max_motion, 4), 'color': round(s['color'] / frames, 1), 'brightness': round(s['brightness'] / frames),
            'bright_part': round(s['bright_part'] / frames), 'face_brightness': round(s['face_brightness'] / s['faces']) if s['faces'] else None,
            'day_reference': round(ref) if ref else None, 'low_light': s['night_frames'], 'camera_motion': s['camera_motion'],
            'saved': s['quiet_frames'], 'unsynced': s['unsynced'], 'crop_missed': s['refine_miss'], 'no_main': s['no_detail'],
            'excluded': s['excluded'], 'region': self.exclusion.state if self.exclusion.cells else None, 'second_named': s['second_named'],
            'not_confirmed': counted(self.confirmer.refused), 'not_followed': counted(self.follow_misses),
        }
        self.follow_misses, self.confirmer.refused = Counter(), Counter()
        self.minute = s
        self._reset_stats(now)
        return line

    def forget_identity(self, identity_id: str, name: str, shared: bool, person: str | None) -> None:
        """O ID foi apagado: sai de quem está à vista. `shared`: outro ID tem o mesmo nome, que continua valendo."""
        for track in self.tracker.tracks:
            track.forget_identity(identity_id, None if shared else name, person)
        if not shared:
            self.presence.replace(name, person)
        self.confirmer.forget(identity_id)
        self.photos_version += 1

    def _identity_by_name(self, name: str) -> Identity | None:
        return next(iter(self.gallery.index.by_name.get(name, ())), None)

    def _try_photo(self, identity, frame, face, name: str) -> None:
        if self.photo_swap is not None and not self.photo_swap.allows(identity, self.camera.room):
            return  # trocando a foto dessa pessoa em outra câmera
        score, pose_txt = self.quality.photo_score(frame, face, identity.photo_score)
        if score > identity.photo_score * PHOTO_IMPROVEMENT and self.gallery.save_photo(
            identity, face_crop_jpeg(frame, face), score
        ):
            note(f'Foto de {name} melhorada (nota {score:.0f}, {pose_txt})', self.camera.slug)
            self.photos_version += 1

    # ----------------------------------------------------------- quadro ---
    def process(self, frame: np.ndarray, now: float | None = None, detail: np.ndarray | CompactImage | None = None,
                detail_synced: bool = True, detail_size: tuple[int, int] | None = None) -> FrameResult:
        """Analisa um quadro.

        Com `detail` (imagem do stream principal da mesma câmera), `frame` é o stream secundário:
        a detecção, o acompanhamento e o movimento usam `frame`; as caixas vão para as coordenadas
        do principal, e o reconhecimento (e tudo que olha o rosto de perto) usa o recorte do
        principal. Com `detail_synced` falso (o principal ficou para trás, rede da câmera), o
        recorte só vale se o rosto estiver no mesmo lugar.

        Com `detail_size` (altura, largura do principal) e sem `detail`, o principal está fechado
        (ambiente parado): detecta e acompanha no secundário, sem reconhecer rosto novo.
        """
        now = time.time() if now is None else now
        if now < self._last_frame - 1:
            self._clock_went_back(now)
        self._last_frame = now
        self.stats['frames'] += 1
        dual = detail is not None or detail_size is not None
        if detail is not None:
            detail_size = detail.shape[:2]
        moved, exposure_stable = self.motion.update(frame, now)
        self._measure_light(frame, now, moved or not exposure_stable)
        self._pace_by_image(moved, now)

        occupied = bool(self.presence) or self.enrollment.awaited_in(self.presence, now)
        detected = self.pace.due(now, occupied, self._everyone_known(now))
        if self.pace.saving:
            self.stats['quiet_frames'] += 1
        faces = self._outside_region(self._detect(frame, detail_size), frame, detail_size, now) if detected else []

        self._hear_second(now)
        for track in self.tracker.begin_frame(now):
            self._finish_passage(track)
        source = _Source(frame, detail, dual, detail_synced, exposure_stable, self._people(faces, now))
        views, marks, ignored = [], [], 0
        for face in faces:
            thing = self.false_faces.is_object(box_of(face), now)
            if face.confidence < MIN_DETECTION_CONFIDENCE or face_side(face) < MIN_FACE_SIDE:
                if not thing:
                    self._face_seen(face, now)
                continue
            self.stats['found'] += 1
            view, mark = self._look_at(face, source, now)
            if mark is None:
                ignored += 1
                continue
            if not thing or view is not None:  # no lugar de um objeto, só um rosto achado no principal
                self._face_seen(face, now)  # qualquer rosto, mesmo fraco, menos os ignorados e os objetos
            marks.append(mark)
            if view is not None:
                views.append(view)
        self.stats['ignored'] += ignored

        self.enrollment.collect(self.tracker.tracks, now, self.presence, self.night)
        return FrameResult(detected, views, marks)

    def _outside_region(self, faces: list, frame: np.ndarray, detail_size: tuple[int, int] | None, now: float) -> list:
        """Os rostos sem os pequenos da região de exclusão: para o motor, eles nem foram achados."""
        height, width = detail_size or frame.shape[:2]
        self.seen = frame, width / height
        for seen in self.hidden.finished(now):
            record(IGNORED, self.camera.slug, f'[{self.camera.room}] {seen.text()}', [seen.row()], at=seen.start)
        if not self.exclusion.cells:
            return faces
        if (state := self.exclusion.check(frame, self.motion.motion, now)) is not None:
            note(f'[{self.camera.room}] Região de exclusão: {state}', self.camera.slug)
        kept = []
        for face in faces:
            if self.exclusion.blocks(face.bbox, width, height):
                self.stats['excluded'] += 1
                self.hidden.add(face.bbox, now)
            else:
                kept.append(face)
        return kept

    def _pace_by_image(self, moved: bool, now: float) -> None:
        self.pace.image_change(self.motion.motion, now)
        if moved:
            self.pace.moved(now)  # alguém pode estar passando
        elif self._guided_here() or self.confirmer.running(now):
            self.pace.hurry_until = now + ACTIVE_AFTER_TRIGGER  # Juntar amostras ou confirmação: toda imagem conta

    def _face_seen(self, face, now: float) -> None:
        """Acelera a busca, menos com um rosto que se repete no mesmo lugar de uma imagem parada (ver pace.py)."""
        person = any(not t.ignored and now - t.seen < TRACK_VALIDITY and t.passage.frames >= SURE_FRAMES
                     for t in self.tracker.tracks)
        self.pace.face_seen(box_of(face), now, person)

    def _people(self, faces: list, now: float) -> list:
        """Os rostos que contam como pessoa: sem os fracos ou pequenos demais, os ignorados e os objetos."""
        return [f for f in faces if f.confidence >= MIN_DETECTION_CONFIDENCE and face_side(f) >= MIN_FACE_SIDE
                and self.tracker.ignored_at(f, now) is None and not self.false_faces.is_object(box_of(f), now)]

    def _hear_second(self, now: float) -> None:
        """Respostas do segundo modelo para as trilhas em dúvida, mesmo de quem acabou de sair da imagem."""
        if self.second is None:
            return
        for track in self.tracker.tracks:
            found = self.second.advance(track.doubt, now)
            if found is None:
                continue
            (identity, sim), name = found, self.gallery.display_name(found[0])
            if track.ignored or track.name not in (None, name) and track.seen - track.named_at < NAME_INHERITANCE:
                continue  # enquanto ele calculava, o modelo de sempre reconheceu outra pessoa nesta trilha
            # vale para quando o rosto foi visto, não para agora; não ensina a galeria nem confirma a pessoa
            track.name, track.named_at = name, track.seen
            track.clear_samples()
            self.presence.mark(name, max(track.seen, self.presence.seen.get(name, 0.0)))
            self.gallery.mark_seen(identity, track.seen, self.camera.room)
            track.passage.recognized[name] += 1
            track.passage.outcomes[RECOGNIZED] += 1
            self.stats['second_named'] += 1
            record(SECOND, self.camera.slug, f'[{self.camera.room}] Segundo modelo: {name} (semelhança {sim:.2f})',
                   [{'name': name, 'person_id': identity.id, 'similarity': round(float(sim), 2)}])

    def _keep_crop(self, emb, frame, face, reliable: bool) -> None:
        """Guarda o rosto junto: se virar amostra da galeria, o segundo modelo faz o par dela."""
        if self.second is not None and reliable:
            emb.crop = face_crop(frame, face.landmarks)

    def _ask_second(self, frame, face, track: Track, m: Match, norm: float, known: bool, now: float) -> None:
        """Se o modelo de sempre não deu o nome, este rosto pode ir para o segundo modelo."""
        if known:
            track.doubt.clear(now)
            return
        if self.second is None or self.room_light.infrared or track.not_live.startswith('foto'):
            return
        self.second.reading(track.doubt, m, norm, lambda: face_crop(frame, face.landmarks))

    def _measure_light(self, frame: np.ndarray, now: float, changing: bool) -> None:
        """Luz do ambiente neste quadro, somada no resumo do minuto. Medida uma vez por segundo, ou em todo quadro
        enquanto a imagem muda: a troca para o infravermelho vale na hora para as amostras."""
        light = self.room_light
        if changing or now - self._light_at >= LIGHT_EVERY:
            light.measure(frame, now)
            self._light_at = now
        self.stats['color'] += light.color
        self.stats['brightness'] += light.brightness
        self.stats['bright_part'] += light.bright
        self.stats['night_frames'] += int(light.night)
        if not light.infrared:  # o infravermelho tem outro brilho: não entra na referência de dia
            self.stats['color_frames'] += 1
            self.stats['color_bright_part'] += light.bright

    def _detect(self, frame: np.ndarray, detail_size: tuple[int, int] | None) -> list:
        """Rostos do quadro; com dois streams (`detail_size`), já nas coordenadas do principal."""
        t0 = time.perf_counter()
        if detail_size is None:
            faces = self.detector.detect(frame)
        else:  # detecta no secundário (na proporção do principal) e leva para as coordenadas dele
            height, width = detail_size
            small = stretch(frame, width / height)
            faces = [scale_face(f, width / small.shape[1], height / small.shape[0])
                     for f in self.detector.detect(small)]
        self.stats['detections'] += 1
        self.stats['ms_det'] += (time.perf_counter() - t0) * 1000
        return faces

    def _look_at(self, face, source: _Source, now: float) -> tuple[FaceView | None, object | None]:
        """Um rosto detectado: (o que mostrar, rosto do quadrado do painel). Sem quadrado: foi ignorado."""
        track = self.tracker.ignored_at(face, now)
        if (track is not None and now - track.checked_at < IGNORE_RECHECK
                and self._in_place(track.checked_box, box_of(face))):
            self.tracker.touch(track, face, now)  # rosto ignorado: nem calcula o reconhecimento
            return None, None
        waiting = self._waiting(face, now)
        if waiting is not None:
            return self._wait(face, waiting, now), face
        followable = self._followable(face, now)
        if followable is not None:
            return self._follow(face, *followable, now), face  # já reconhecida: só acompanha
        image, seen = source.frame, face
        if source.dual:
            face = self._refine(seen, source, now)
            if face is None or source.detail is None:
                return self._keep_track(seen, now), seen  # a trilha (e o nome) não se perde
            image = around_face(source.detail, face.bbox)
        view, track = self._process_face(image, face, now, source.exposure_stable, source.faces_with(seen), source.synced)
        if source.dual:
            self.false_faces.found(box_of(seen), now, sure=track.passage.good_frames > 0 or bool(track.name))
        if seen is not face:
            # a trilha guarda a caixa do secundário: é com ela que o próximo quadro é comparado
            # (a caixa achada no recorte tem outro tamanho e impedia só acompanhar o rosto)
            track.box = box_of(seen)
        track.tried(seen, view, now)
        return (None, None) if track.ignored else (view, face)

    def _refine(self, face, source: _Source, now: float):
        """O rosto do secundário achado de novo no principal; None se não dá para reconhecer agora."""
        if source.detail is None:  # principal fechado: só acompanha (ele já está abrindo)
            self.stats['no_detail'] += 1
            return None
        if not source.synced:
            # principal atrasado: o recorte ainda serve se o rosto estiver no mesmo lugar
            # (refine_face só aceita o rosto que cobre a caixa do secundário)
            self.stats['unsynced'] += 1
        refined = refine_face(source.detail, face, self.refiner) if self.refiner is not None else None
        if refined is not None:
            self.forget_detail_misses()
            return refined
        self.stats['refine_miss'] += 1  # a pessoa mexeu entre as duas imagens: tenta no próximo quadro
        if source.synced:
            if not self.false_faces.already_checked(box_of(face), now):
                self.detail_watch.missed(face.confidence, now)
            if self.false_faces.missed(box_of(face), now):
                self.stats['objects'] += 1
                x1, y1, x2, _y2 = (int(v) for v in box_of(face))
                record(IGNORED, self.camera.slug, f'[{self.camera.room}] Objeto confundido com rosto ({x2 - x1} px em {x1},{y1}): '
                       'não conta como pessoa nem acelera a busca', [{'event': 'Objeto', 'side': x2 - x1, 'x': x1, 'y': y1}])
        return None

    def _clock_went_back(self, now: float) -> None:
        """O relógio do sistema voltou (NTP): recomeça os tempos.

        Sem isto, a detecção esperava o relógio alcançar a hora de antes, e quem estava no ambiente
        continuava nele até lá.
        """
        log(t('[{room}] O relógio do sistema voltou {seconds:.0f} s: recomeçando os tempos', room=self.camera.room, seconds=self._last_frame - now))
        self.pause()
        self.pace.restart()
        self.room_light.restart(now)
        self._light_at = float('-inf')
        self._ignored_spots = []
        self.photo_places = PhotoPlaces()
        self.exclusion.restart()
        self.hidden = IgnoredFaces()
        self.false_faces.clear()
        self.detail_watch.restart(now)
        self.motion.brightness, self.motion.stable_from = [], 0.0
        self._reset_stats(now)

    def set_camera_motion(self, moving: bool | None, now: float | None = None) -> None:
        """Sensor de movimento da câmera (do HA): ligou acelera na hora; desligado permite economizar."""
        if self.pace.camera_sensor(moving, time.time() if now is None else now):
            self.stats['camera_motion'] += 1

    def wants_detail(self, now: float | None = None) -> bool:
        """Com dois streams: o principal deve ficar aberto (movimento, rosto, alguém no ambiente,
        cadastro) agora ou há menos de DETAIL_IDLE s."""
        now = time.time() if now is None else now
        if (self.pace.active(now) or self.pace.camera_motion is True or bool(self.presence)
                or self.enrollment.awaited_in(self.presence, now) or self._guided_here()):
            self.detail_watch.wanted_at = now
        return self.detail_watch.wanted(now)

    def detail_stuck(self, now: float | None = None) -> str | None:
        """Com dois streams: o principal parece travado (ver STUCK_DETAIL_AFTER)? Diz o porquê."""
        return self.detail_watch.stuck(time.time() if now is None else now)

    def detail_reopened(self, now: float | None = None) -> None:
        """O principal foi reaberto porque parecia travado: recomeça a contagem (ver FalseFaces.reopened)."""
        self.false_faces.reopened(time.time() if now is None else now)
        self.forget_detail_misses()

    def forget_detail_misses(self) -> None:
        """O recorte achou o rosto, ou o principal foi (re)aberto: recomeça a contagem."""
        self.detail_watch.forget_misses()

    def _everyone_known(self, now: float) -> bool:
        """Todo rosto à vista já reconhecido (ou ignorado): com nada se mexendo, vale o ritmo calmo."""
        if self._guided_here() or self.confirmer.running(now):
            return False
        # com uma pessoa nova à vista, a trilha dela não está confirmada e o ritmo calmo não vale
        visible = [t for t in self.tracker.tracks if now - t.seen < TRACK_VALIDITY]
        return bool(visible) and all(t.ignored or t.confirmed_at for t in visible)

    def _guided_here(self) -> bool:
        """*Juntar amostras* nesta câmera: a escolhida, ou qualquer uma enquanto ele não achou o rosto.

        Antes valia para todas: um *Juntar amostras* na Sala fazia o Escritório reconhecer em toda
        imagem quem já estava reconhecido (205 de 205, CPU do App em 139%).
        """
        c = self.guided.capture
        return c is not None and (c.where is None or c.where == self.camera.in_room)

    def _followable(self, face, now: float) -> tuple[Track, Identity] | None:
        """Trilha (e o ID dela) já reconhecida com certeza neste lugar, sem precisar reconhecer o rosto de novo.

        Uma pessoa nova em aberto (oferta de cadastro) não impede: ela é um rosto desconhecido, que
        nunca é só acompanhado, e o que a oferta precisa de quem já é conhecido (cancelar quando a
        pessoa nova era essa pessoa num quadro ruim) vem da conferência a cada `recheck_interval`.
        Antes, uma pessoa nova na Sala fazia o Escritório reconhecer de novo em toda imagem quem já
        estava reconhecido (214 de 214, CPU do App em 176%) até a oferta acabar. Só o *Juntar
        amostras*, que guarda uma amostra de cada imagem, reconhece sempre, e só na câmera dele.
        """
        if self.settings.recheck_interval <= 0 or self._guided_here():
            self.follow_misses['cadastro_guiado' if self.settings.recheck_interval > 0 else 'desligado'] += 1
            return None
        track = self.tracker.confirmed_at(face, now, self.settings.recheck_interval)
        if track is None:
            self.follow_misses[self.tracker.miss] += 1
            return None
        if self.confirmer.running(now, track.id):
            self.follow_misses['confirmando'] += 1
            return None
        identity = self._identity_by_id(track.confirmed_id)
        if identity is None:
            self.follow_misses['sem_id'] += 1
            return None
        if now - track.confirmed_at >= RETRY and is_frontal(face) and self.confirmer.eager(identity, face, now):
            self.follow_misses['falta_confirmar'] += 1
            return None
        return track, identity

    def _waiting(self, face, now: float) -> Track | None:
        """Trilha de quem está parado de perfil e sem certeza, se ainda não é hora de tentar de novo.

        Cada falha fazia reconhecer em toda detecção até acertar: com alguém trabalhando de lado para a câmera eram
        220 de 222 rostos num minuto. De frente, no *Juntar amostras* e na confirmação, reconhece sempre.
        """
        if (self.settings.recheck_interval <= 0 or is_frontal(face) or self._guided_here()
                or self.confirmer.running(now)):
            return None
        return self.tracker.waiting_at(face, now)

    def _wait(self, face, track: Track, now: float) -> FaceView:
        """Mesma imagem da última leitura: repete o que ela mostrou. Não conta como a pessoa vista de novo."""
        self.tracker.touch(track, face, now)
        self.stats['waited'] += 1
        view, p = track.tried_view, track.passage
        p.add(face_side(face), False, {})
        p.outcomes[view.outcome] += 1
        if view.outcome == RECOGNIZED and track.name:
            p.recognized[track.name] += 1
        return replace(view, face=face)

    def _follow(self, face, track: Track, identity: Identity, now: float) -> FaceView:
        """Rosto de quem já foi reconhecido: segue a trilha sem calcular o reconhecimento."""
        assert track.name is not None  # o nome e a confirmação da trilha são gravados juntos (_known_face)
        self.tracker.touch(track, face, now)
        self.stats['followed'] += 1
        p = track.passage
        p.add(face_side(face), self._reliable(face), {})
        p.recognized[track.name] += 1
        p.outcomes[RECOGNIZED] += 1
        self.presence.mark(track.name, now)
        self.gallery.mark_seen(identity, now, self.camera.room)
        self.confirmer.saw(identity, now)
        return FaceView(face, track.name.split(' (')[0], identity.id, track.confirmed_sim, True, track.id, identity.id)

    def _keep_track(self, face, now: float) -> FaceView | None:
        """Rosto visto sem poder ser reconhecido agora (recorte do principal sem ele).

        A trilha do lugar continua viva, como num quadro ruim: sem isso, depois de 2 s ela virava
        outra pessoa e o rosto (às vezes virado) precisava ser reconhecido do zero. Se a trilha já
        estava reconhecida com certeza, segue com o nome, mas só por NAME_INHERITANCE s desde a última
        conferência: sem prazo, quem tomasse o lugar da pessoa ficava com o nome dela enquanto o
        principal não achasse o rosto.
        """
        track = self.tracker.near(face, now)
        if track is None or track.ignored:
            return None
        if now - track.confirmed_at >= NAME_INHERITANCE:
            track.confirmed_at = 0.0  # ninguém conferiu a tempo: o próximo reconhecimento decide
        identity = self._identity_by_id(track.confirmed_id) if track.confirmed_at else None
        if identity is None:
            self.tracker.touch(track, face, now)
            return None
        return self._follow(face, track, identity, now)

    def _identity_by_id(self, identity_id: str | None) -> Identity | None:
        return self.gallery.index.by_id.get(identity_id or '')

    def _reliable(self, face) -> bool:
        """Rosto bom (grande, nítido e de frente): serve para aprender, cadastrar e separar trilhas."""
        return self._clear(face) and is_frontal(face)

    def _clear(self, face) -> bool:
        """Grande e com certeza um rosto, em qualquer ângulo."""
        return face_side(face) >= self.settings.min_enroll_face_size and face.confidence >= MIN_ENROLL_CONFIDENCE

    def _why_rejected(self, face, outcome: str) -> str:
        """Em duas ou três palavras, para as estatísticas."""
        if outcome != BAD_FACE:
            return t('Foto, tela ou sem detalhe') if outcome == NOT_LIVE else t('Perto demais')
        if face_side(face) < self.settings.min_enroll_face_size:
            return t('Pequeno')
        return t('Borrado ou coberto') if is_frontal(face) else t('De lado')

    def _offer_guided(self, emb, frame, face, track: Track, reliable: bool, faces_in_frame: int, recognized_as: str | None,
                      bright: float, now: float) -> None:
        """Oferece o rosto ao *Juntar amostras*, se há um: de frente ou de lado, com o ângulo e a nota medidos."""
        capture = self.guided.capture
        if capture is None:
            return
        flaw: str | None = UNCLEAR
        if self._guided_here() and (reliable or (faces_in_frame == 1 and self._clear(face))):
            self._keep_crop(emb, frame, face, True)
            emb = self._measured(emb, frame, face, now)
            flaw = side_flaw(emb)
        if self.guided.offer(track, emb, reliable, faces_in_frame, recognized_as, self.camera.in_room,
                             self.room_light.sample_night(capture.identity, bright)[0], now, flaw):
            track.clear_samples()  # é a pessoa do cadastro guiado: não vira oferta de pessoa nova
            track.passage.guided = capture.name

    def pause(self) -> None:
        """Câmera desligada: encerra as trilhas abertas (viram passagens) e esvazia o ambiente."""
        for track in self.tracker.tracks:
            self._finish_passage(track)
        self.tracker.tracks = []
        self.presence.clear()
        self.confirmer.reset()
        self.seen = None

    def _finish_passage(self, track: Track) -> None:
        """A trilha saiu de vista: resume o que aconteceu com ela (histórico e log)."""
        p = track.passage
        if track.ignored:
            self._remember_spot(track)
            best = max(p.best.values(), default=0.0)
            record(IGNORED, self.camera.slug, f'[{self.camera.room}] Rosto ignorado saiu de vista ({p.frames} quadros analisados, '
                   f'semelhança máxima {best:.2f})', [{'event': 'Saiu de vista', 'frames': p.frames, 'similarity': round(best, 2)}])
            return
        if p.frames < MIN_FRAMES:
            return
        self.enrollment.remember(track, self.presence, self.night)
        if self.enrollment.belongs_to_candidate(track) and not track.name:
            p.new_person = self.enrollment.offer_note()
        identity = self._identity_by_name(track.name) if track.name else None
        ref = identity.face_reference(self.camera.slug) if identity is not None else None
        if ref and p.light_frames and not self.room_light.infrared:  # para comparar com a luz do ambiente
            p.by_face = LOW if p.face_bright / p.light_frames < REF_LOW * ref else NORMAL
        passage = summarize(p, self.camera.room, track.created, track.seen, MIN_SAMPLES_ENROLL)
        self.passages = (self.passages + [passage])[-MAX_PASSAGES:]
        room, slug = self.camera.room, self.camera.slug
        record(PASSAGES, slug, f'[{room}] Passagem: {passage["texto"]}{light_text(passage)}{angle_text(passage)}{place_text(passage)}'
               + (f'\n[{room}] Leituras da passagem {passage["inicio"]}: {readings_text(p, track.created)}' if p.readings else ''),
               [{**passage_row(passage, max(track.created, track.seen)), 'started': p.started or None, 'people': self._people_of(p, passage),
                 'readings': reading_rows(p, track.created)}], at=track.created)

    def _people_of(self, p: PassageLog, passage: dict) -> list[dict]:
        """As pessoas da passagem, com o ID: as reconhecidas e as mais parecidas."""
        names = {short_name(name): name for name in (*p.best, *p.recognized)}
        people = []
        for short in dict.fromkeys((*passage['semelhanca'], *map(short_name, p.recognized))):
            identity, similarity = self._identity_by_name(names[short]), p.best.get(names[short])
            people.append({'name': short, 'person_id': identity.id if identity else None, 'recognized': int(names[short] in p.recognized),
                           'similarity': None if similarity is None else round(float(similarity), 3)})
        return people

    def _process_face(self, frame, face, now: float, exposure_stable: bool,
                      faces_in_frame: int, synced: bool) -> tuple[FaceView, Track]:
        view, track, m, reliable = self._classify(frame, face, now, exposure_stable, faces_in_frame)
        self.confirmer.check(frame, face, track.embs[-1], track.id, now, reliable=reliable, synced=synced,
                             infrared=bool(self.room_light.infrared))
        p = track.passage
        if p.frames == 0:
            track.in_calm = self.pace.calm(now)
            track.from_nowhere = track.in_calm and not self.presence and self.presence.unidentified_at is None
        p.add(face_side(face), reliable, m.scores)
        p.add_place(box_of(face))
        self._update_ignored(track, reliable, m.sim if m.name else 0.0, now)
        p.outcomes[view.outcome] += 1
        if view.outcome in (BAD_FACE, NOT_LIVE, TOO_CLOSE):
            self.stats['rejected'][self._why_rejected(face, view.outcome)] += 1
        if view.outcome == RECOGNIZED:
            p.recognized[track.name or m.name] += 1
        elif view.outcome == UNCERTAIN:
            p.uncertain[f'{m.name} ou {m.runner_up}'] += 1
        elif view.outcome == LOOKALIKE:
            p.lookalike[m.name] += 1
        if not view.known:
            p.photo_score = max(p.photo_score, track.photo_score)
            if self._someone(track):
                self.presence.mark_unidentified(now)
        return view, track

    @staticmethod
    def _someone(track: Track) -> bool:
        """É o rosto de alguém, mesmo sem nome: visto mais de uma vez e bom em algum quadro, ou parecido com um cadastrado.

        Um bicho ou um objeto que o detector confunde com rosto não passa disso (ver _update_ignored). Num ambiente vazio,
        ninguém aparece sem mexer a imagem: aí o rosto precisa de mais leituras seguidas.
        """
        p = track.passage
        return (not track.ignored and p.frames >= (SURE_FRAMES if track.from_nowhere else MIN_FRAMES)
                and (p.good_frames > 0 or max(p.best.values(), default=0.0) >= IGNORE_MAX_SIM))

    def _record_face_light(self, frame, face, track: Track, now: float) -> float:
        """Luz no rosto (brilho, lados, contraste e, a cada QUALITY_EVERY s, a nota de qualidade); devolve o brilho.

        Só registro, para comparar com o reconhecimento; ainda não decide em que luz a amostra fica.
        """
        p = track.passage
        bright, sides, contrast = face_light(frame, face)
        p.add_light(bright, sides, contrast, self.room_light.seen, is_frontal(face))
        if now - track.quality_at >= QUALITY_EVERY:
            track.quality_at = now
            p.qualities.append(self.quality.face_quality(frame, face))
        self._record_angle(frame, face, track, now)
        return bright

    def _record_angle(self, frame, face, track: Track, now: float) -> None:
        """Ângulo da cabeça, a cada ANGLE_EVERY s. Só registro: um erro aqui não pode parar o reconhecimento."""
        if not self.measure_angle or now - track.angle_at < ANGLE_EVERY or now < self._angle_retry_at:
            return
        track.angle_at = now
        try:
            track.passage.angles.append(self.quality.angles(frame, face))
        except Exception as e:  # noqa: BLE001 - sem o ângulo, o resto da passagem continua valendo
            self._angle_retry_at = now + ANGLE_RETRY
            if (text := error_text(t('medir o ângulo do rosto'), e)) is not None:
                log(text)

    def angles_now(self, now: float) -> list[str]:
        """Ângulo de cada rosto na imagem agora ("Ana, de perfil (lateral -62°, vertical +5°)"), na média das últimas medidas.

        O sinal do lateral diz o lado, como nas amostras; qual lado é depende da câmera (a imagem pode estar
        espelhada). Vertical negativo: olhando para baixo.

        A média evita que o número pule a cada tremida da medida. Cada pessoa aparece uma vez: a trilha perdida, com outra começada depois, é quase sempre o mesmo rosto.
        """
        newest = max((t.created for t in self.tracker.tracks), default=0.0)
        named, unnamed = {}, []
        for track in sorted(self.tracker.tracks, key=lambda t: t.seen):  # do mesmo nome, vale o visto por último
            angles = track.passage.angles
            old = now - min(track.seen, track.angle_at) >= ANGLE_IN_VIEW or track.seen < newest
            if not angles or track.ignored or old:
                continue
            pitch, yaw = np.mean(angles[-ANGLES_SHOWN:], axis=0)
            text = t('{label} (lateral {yaw}°, vertical {pitch}°)', label=angle_label(yaw), yaw=signed(round(yaw)), pitch=signed(round(pitch)))
            if track.name and now - track.named_at < NAME_INHERITANCE:
                named[track.name] = short_name(track.name) + ', ' + text
            else:
                unnamed.append(t('Desconhecido') + ', ' + text)
        return sorted([*named.values(), *unnamed])

    @staticmethod
    def _in_place(place, box) -> bool:
        return place is not None and iou(place, box) >= IGNORE_PLACE_IOU

    def _remember_spot(self, track: Track) -> None:
        """O lugar de um rosto ignorado fica marcado por um tempo: o mesmo rosto ali já começa ignorado.

        Só marca um lugar novo quem foi ignorado pelos próprios quadros e ficou nele. Quem só passou por um lugar
        marcado renova a marca, sem criar outra: senão ela se espalharia pelo ambiente, atrás de quem anda.
        """
        until = track.seen + IGNORE_MEMORY
        spots = [(b, t) for b, t in self._ignored_spots if t > track.seen]
        self._ignored_spots = [(b, until if self._in_place(b, track.box) else t) for b, t in spots]
        if (track.passage.frames >= IGNORE_AFTER_FRAMES and self._in_place(track.ignored_box, track.box)
                and not any(self._in_place(b, track.box) for b, _t in spots)):
            self._ignored_spots.append((track.box, until))

    def _is_photo(self, track: Track, in_spot: bool) -> bool:
        """Foto num porta-retratos ou numa tela (ver still_photo.py). Quem já tem nome não entra nesta regra."""
        track.still_photo.place(track.box)
        reads = track.still_photo.reads
        known_place = reads > 0 and self.photo_places.is_photo(track.box)  # trilha nova onde só se viu foto
        return ((known_place or reads >= (PHOTO_AGAIN if in_spot else PHOTO_AFTER)) and not track.name
                and not self.enrollment.belongs_to_candidate(track))

    @staticmethod
    def _why_ignored(track: Track, photo: bool, steady: bool, best: float) -> str:
        if photo:
            return 'foto ou tela, sem sair do lugar'
        if steady:
            return f'{track.passage.frames} quadros ruins, semelhança máxima {best:.2f}'
        return 'no lugar de um rosto ignorado há pouco'

    def _update_ignored(self, track: Track, reliable: bool, sim: float, now: float) -> None:
        """Liga ou desliga o "rosto ignorado" da trilha: sempre ruim e sem semelhança com ninguém, ou uma foto parada."""
        p = track.passage
        best = max(p.best.values(), default=0.0)
        in_spot = any(until > now and self._in_place(box, track.box) for box, until in self._ignored_spots)
        photo = self._is_photo(track, in_spot)
        if not photo and (reliable or sim >= IGNORE_MAX_SIM or track.name or track.samples):
            if track.ignored:
                track.ignored = False
                what = 'rosto bom' if reliable else 'rosto ruim'
                record(IGNORED, self.camera.slug, f'[{self.camera.room}] Rosto ignorado voltou a ser analisado (semelhança {sim:.2f}, {what})',
                       [{'event': 'Voltou a ser analisado', 'reason': what, 'similarity': round(sim, 2)}])
            return
        steady = p.frames >= IGNORE_AFTER_FRAMES and p.good_frames == 0 and best < IGNORE_MAX_SIM
        if track.ignored:
            track.checked_at, track.checked_box = now, track.box
            track.ignored = photo or in_spot or steady  # só passou pelo lugar marcado: volta a ser analisado
            return
        if photo or in_spot or steady:
            track.ignored, track.checked_at = True, now
            track.checked_box = track.ignored_box = track.box
            reason = self._why_ignored(track, photo, steady, best)
            x1, y1, x2, _y2 = (int(v) for v in track.box)
            record(IGNORED, self.camera.slug, f'[{self.camera.room}] Rosto ignorado ({reason}, {x2 - x1} px em {x1},{y1})',
                   [{'event': 'Ignorado', 'reason': reason, 'side': x2 - x1, 'x': x1, 'y': y1}])

    def _classify(self, frame, face, now: float, exposure_stable: bool, faces_in_frame: int):
        """O que é este rosto: (FaceView, trilha, comparação com a galeria, rosto bom)."""
        s = self.settings
        t0 = time.perf_counter()
        emb, norm = face_embedding(self.recognizer, frame, face.landmarks)
        self.stats['faces'] += 1
        self.stats['face_brightness'] += face_brightness(frame, face)  # só para o log, ainda não decide nada
        self.stats['ms_rec'] += (time.perf_counter() - t0) * 1000

        reliable = self._reliable(face)
        track = self.tracker.assign(face, emb, reliable, now)
        bright = self._record_face_light(frame, face, track, now)
        emb = with_info(emb, SampleInfo(self.camera.room, round(now, 1), frames=1, size=round(face_side(face)),
                                        bright=round(bright, 1)))
        self._keep_crop(emb, frame, face, reliable)
        track.confirmed_at = 0.0  # volta a valer só se este quadro reconhecer a pessoa com certeza
        if reliable:
            self._check_live(frame, face, track)
        track.add_embedding(emb, reliable and not track.not_live, bright, norm, now)
        # a média dos quadros do mesmo rosto cancela o ruído de cada quadro ruim, e os nítidos pesam mais
        mean = track.recognition_embedding() if len(track.embs) >= 3 else None
        m = self.gallery.evaluate(emb if mean is None else mean)
        track.passage.add_reading(Reading(now, face_side(face), sharpness_of(frame, face), norm, track.speed(face, now), m.sim))

        known = self._is_known(m)
        self._ask_second(frame, face, track, m, norm, known, now)
        uncertain = not known and m.runner_up is not None and m.sim >= s.threshold
        self._offer_guided(emb, frame, face, track, reliable, faces_in_frame, m.name if known else None, bright, now)
        inherited = track.name if now - track.named_at < NAME_INHERITANCE else None
        # parece claramente outra pessoa conhecida: não herda o nome da trilha
        looks_like_other = m.name is not None and m.name != track.name and m.sim >= s.threshold - LOOKALIKE_SLACK

        result = track, m, reliable
        if known:
            return (self._known_face(frame, face, emb, track, m, now, exposure_stable, reliable), *result)
        if inherited and not uncertain and not looks_like_other:
            return self._inherited_face(frame, face, track, inherited, m, now, exposure_stable, faces_in_frame), *result
        if uncertain:
            self.stats['uncertain'] += 1
            return FaceView(face, t('Incerto'), t('{first} ou {second}?', first=m.name, second=m.runner_up), m.sim, False, track.id,
                            outcome=UNCERTAIN), *result
        return self._unknown_face(frame, face, emb, track, m, now, exposure_stable, reliable), *result

    def _measured(self, emb, frame, face, now: float, quality: float | None = None):
        """A amostra que pode ir para a galeria, com o ângulo e a qualidade deste quadro junto.

        Só registro, para depois saber quais amostras são fracas: um erro aqui não impede a amostra de entrar.
        """
        info = info_of(emb) or SampleInfo()
        try:
            if quality is None:
                quality = self.quality.face_quality(frame, face)
            info = replace(info, quality=round(quality, 2))
            if now >= self._angle_retry_at:
                pitch, yaw = self.quality.angles(frame, face)
                info = replace(info, yaw=round(float(yaw), 1), pitch=round(float(pitch), 1))
        except Exception as e:  # noqa: BLE001 - a amostra entra sem essas medidas
            self._angle_retry_at = now + ANGLE_RETRY
            if (text := error_text(t('medir a amostra'), e)) is not None:
                log(text)
        return with_info(emb, info)

    def _check_live(self, frame, face, track: Track) -> None:
        """Prova de vida do rosto bom: só o de verdade entra na média do aprendizado e na oferta de cadastro.

        Cada quadro é conferido: a amostra é a média de vários, e quem mostrasse uma foto e entrasse na
        imagem em seguida deixaria quadros da foto nela.
        """
        track.not_live = ''
        try:
            proof = self.liveness.check(frame, face, bool(self.room_light.infrared))
        except Exception as e:  # noqa: BLE001 - sem a prova de vida não aprende, mas a presença segue
            proof = Proof(NO_MODEL)
            if (text := error_text(t('prova de vida em {room}', room=self.camera.room), e)) is not None:
                log(text)
        if proof.result == INFRARED:
            return
        if proof.result == FACE_TOO_CLOSE:
            track.not_live = 'perto_demais (sem espaço em volta do rosto para a prova de vida)'
            return
        live = proof.score
        if live is None:
            track.not_live = NO_LIVENESS
            return
        track.still_photo.read(live, box_of(face))
        self.photo_places.read(live, box_of(face), track.seen)
        if proof.result in (ATTACK, DOUBTFUL):  # na dúvida, também não aprende
            track.not_live = f'foto_ou_tela (rosto de verdade {live:.0%}, mínimo {MIN_LIVE:.0%})'
            track.forget_good()
            if not self.enrollment.belongs_to_candidate(track):
                track.clear_samples()

    def _is_known(self, m: Match) -> bool:
        """A comparação com a galeria basta para dar o nome."""
        if m.name is None:
            return False
        if m.runner_up is None:  # só uma pessoa na galeria: exige mais semelhança
            return m.sim >= self.settings.threshold + SINGLE_PERSON_EXTRA
        return m.sim >= self.settings.threshold and m.margin >= self.settings.margin

    def _inherited_face(self, frame, face, track: Track, name: str, m: Match, now: float, exposure_stable: bool,
                        faces_in_frame: int) -> FaceView:
        """Quadro ruim de alguém já reconhecido nesta trilha: continua sendo essa pessoa."""
        self.presence.mark(name, now)
        identity = self._identity_by_name(name)
        if (identity is not None and faces_in_frame == 1 and exposure_stable
                and m.name == name and m.sim >= self.settings.threshold - 2 * LOOKALIKE_SLACK):
            # um só rosto na imagem e parecido com a própria pessoa: pode melhorar a foto dela
            self._try_photo(identity, frame, face, name)
        return FaceView(face, name.split(' (')[0], t('acompanhado'), m.sim, True, track.id,
                        identity.id if identity else None)

    def _unknown_face(self, frame, face, emb, track: Track, m: Match, now: float, exposure_stable: bool,
                      reliable: bool) -> FaceView:
        """Ninguém da galeria com certeza: parecido com alguém, pessoa nova (rosto bom) ou rosto ruim."""
        similar = m.name.split(' (')[0] if m.name and m.sim >= self.settings.threshold - LOOKALIKE_SLACK else ''
        if similar and not (reliable and m.identity is not None and self.gallery.weak(m.identity)):
            # parecido com alguém conhecido, mas sem certeza: não vira pessoa nova
            return FaceView(face, t('Desconhecido'), t('parecido com {name}', name=similar), m.sim, False, track.id,
                            outcome=LOOKALIKE)
        if not reliable:
            return FaceView(face, t('Desconhecido'), BAD_FACE, max(m.sim, 0.0), False, track.id, outcome=BAD_FACE)
        if track.not_live and track.not_live != NO_LIVENESS:  # sem o modelo, a oferta segue: quem cadastra confere
            return FaceView(face, t('Desconhecido'), t('perto demais') if track.not_live.startswith('perto') else t('foto ou tela'), max(m.sim, 0.0),
                            False, track.id, outcome=TOO_CLOSE if track.not_live.startswith('perto') else NOT_LIVE)
        # desconhecido, ou parecido com um cadastro fraco (poucas amostras): junta amostras
        # para a pessoa nova; com o nome dessa pessoa digitado, o cadastro dela é completado
        quality = self.quality.face_quality(frame, face)  # ~15 ms, só de rosto desconhecido
        track.add_sample(self._measured(emb, frame, face, now, quality), quality)
        score = self.quality.photo_score(frame, face, track.photo_score / PHOTO_IMPROVEMENT)[0] if exposure_stable else 0.0
        if score > track.photo_score:
            track.photo, track.photo_score = face_crop_jpeg(frame, face), score
        n = len(track.samples)
        detail = t('parecido com {name}, {n} amostras', name=similar, n=n) if similar else t('{n} amostras', n=n)
        return FaceView(face, t('Pessoa nova') if n >= 8 else t('Desconhecido'), detail, max(m.sim, 0.0), False, track.id,
                        outcome=GOOD_UNKNOWN, new_person=n >= 8)

    def _known_face(self, frame, face, emb, track: Track, m: Match, now: float,
                    exposure_stable: bool, reliable: bool) -> FaceView:
        identity = m.identity
        assert identity is not None and m.name is not None  # _is_known: a comparação achou alguém
        track.name, track.named_at = m.name, now
        track.clear_samples()  # era alguém conhecido, não pessoa nova
        if self.gallery.has_name(identity):
            # pessoa com nome: os próximos quadros só acompanham o rosto até a próxima conferência
            track.confirmed_at, track.confirmed_id, track.confirmed_sim = now, identity.id, m.sim
        self.presence.mark(m.name, now)
        self.gallery.mark_seen(identity, now, self.camera.room)
        self.confirmer.saw(identity, now)
        if reliable and track.good_brights and not self.room_light.infrared:
            self.gallery.note_face_light(identity, self.camera.slug, track.good_brights[-1])  # referência
        if not self.gallery.has_name(identity):
            if track.not_live in ('', NO_LIVENESS):  # a foto de um visitante não reabre a oferta dele
                self.enrollment.visitor_seen(identity, track, emb, now, self.presence, self.night)
        else:
            self.enrollment.known_person_seen(track, m.name, identity, self.presence, now)

        if len(track.embs) >= 4 and now - track.learned_at >= LEARN_INTERVAL:
            # de tempos em tempos: conta o reconhecimento e, se o rosto for bom, aprende
            track.learned_at = now
            self.gallery.count_recognition(identity)
            self._learn(frame, face, track, identity, reliable, now)

        if exposure_stable:
            self._try_photo(identity, frame, face, m.name)
        return FaceView(face, m.name.split(' (')[0], identity.id, m.sim, True, track.id, identity.id)

    def _learn(self, frame, face, track: Track, identity, reliable: bool, now: float) -> None:
        """Aprende com a média dos quadros BONS da trilha, só se o rosto atual passar no filtro.

        Reconhecer não basta para aprender: rosto pequeno, de lado, borrado, coberto ou com
        óculos escuros não entra na galeria (evita que uma amostra ruim fique lá para sempre). Foto ou
        tela também não: elas são reconhecidas, e aprendidas iriam mudando o cadastro.
        """
        reason = self._learn_refusal(frame, face, track, identity, reliable, now)
        if reason is None:
            self.stats['learned'] += 1
            track.passage.learn.append(f'aprendeu ({self._learn_note})')
        else:
            self.stats['learn_refused'][reason.split(' ')[0]] += 1
            track.passage.learn.append(f'não aprendeu: {reason}')

    def _learn_refusal(self, frame, face, track: Track, identity, reliable: bool, now: float) -> str | None:
        """Tenta aprender; devolve o motivo da recusa (a primeira palavra agrupa no log) ou None."""
        if not reliable:
            return 'rosto_ruim (pequeno, de lado ou pouco nítido)'
        if track.not_live:
            return track.not_live
        mean = track.mean_good_embedding()
        if mean is None or len(track.good_embs) < 4:
            return f'poucos_quadros_bons ({len(track.good_embs)} de 4)'
        ok, why = self.quality.learn_check(frame, face, self.settings.learn_min_quality)
        if not ok:
            return f'filtro ({why})'
        sim = self.gallery.similarity(identity, mean)
        if sim < self.settings.learn_threshold:
            return f'semelhança_baixa ({sim:.2f}, mínimo {self.settings.learn_threshold:.2f})'
        bright = float(np.mean(track.good_brights)) if track.good_brights else None
        night, how = self.room_light.sample_night(identity, bright)
        self._learn_note = f"{'luminosidade baixa' if night else 'luminosidade normal'} pelo {how}; ambiente: {self.room_light.seen}"
        repeated = f'quase_igual ({sim:.2f}, já tem amostra assim)'
        if self.gallery.alike(identity, mean, night) is None:
            return repeated  # sem medir o ângulo à toa
        mean = with_info(mean, merge_info(track.good_embs))
        mean.crop = getattr(track.good_embs[-1], 'crop', None)
        mean = self._measured(mean, frame, face, now)
        if self.gallery.twins(identity, mean, night) is None:
            return repeated
        if not self.gallery.learn(identity, mean, sim, self.settings.learn_threshold, night):
            if self.gallery.belongs_to_other(identity, mean):
                return 'outra_pessoa (parece mais outra pessoa cadastrada)'
            return 'pior (o conjunto deste ângulo está cheio de amostras melhores)'
        if self.gallery.renewed:
            self._learn_note += f'; no lugar de {self.gallery.renewed} de formato antigo'
        return None
