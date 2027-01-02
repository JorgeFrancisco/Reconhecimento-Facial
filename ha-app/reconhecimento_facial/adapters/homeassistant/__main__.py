"""App do Home Assistant: liga a câmera, o motor de reconhecimento e as entidades MQTT.

Publica no HA, por MQTT discovery, só o que serve às automações: quem está em cada ambiente, a pessoa confirmada, a
região de exclusão inválida, a oferta de cadastro de pessoa nova e os interruptores. O resto é pela página do App
(panel.py): vídeo, lista com foto e malha facial (só em memória), pessoas, histórico, câmeras e ajustes.

Privacidade: nenhum vídeo ou captura é gravado. Ficam em /data só a galeria de embeddings
(vetores numéricos dos rostos) e uma foto por pessoa (a melhor já vista).
"""

from __future__ import annotations

import contextlib
import functools
import gc
import json
import os
import signal
import sys
import threading
import time
import zlib
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NoReturn

from . import mode, storage, terms

os.environ.setdefault('UNIFACE_CACHE_DIR', str(storage.models_folder()))  # antes de importar o uniface

from facerec import stats  # noqa: E402
from facerec.confirm import Confirmation  # noqa: E402
from facerec.cpu_parts import CpuParts  # noqa: E402
from facerec.config import OPTION_KEYS, Settings, clean_name  # noqa: E402
from facerec.engine import FaceView  # noqa: E402
from facerec.exclusion import WAITING  # noqa: E402
from facerec.history import LIGHT, PRESENCE, History, Person  # noqa: E402
from facerec.hub import Hub  # noqa: E402
from facerec.i18n import capital, joined, moment, number, t  # noqa: E402
from facerec.gallery import Gallery, GalleryRefused  # noqa: E402
from facerec.liveness import Liveness  # noqa: E402
from facerec.log import error_text, keep_records, log, speak  # noqa: E402
from facerec.database import DatabaseFailure, NewerDatabase
from facerec.device import Devices, start_on_card  # noqa: E402
from facerec.models import REFINE_SIZE, WIDE, limit_cpu, load_detector, load_mesher, load_recognizer, load_second_recognizer, recognizer_model, second_recognizer_model  # noqa: E402
from facerec.presence import NEW_PERSON, PresenceState, clock, join_names, situation  # noqa: E402
from facerec.render import Row, face_boxes, face_live, hex_color, row_color  # noqa: E402
from facerec.vision.camera import hide_password, video_card_report  # noqa: E402
from facerec.room import MinuteReport, RoomVideo  # noqa: E402
from facerec.ptz import Motor  # noqa: E402
from facerec.records import SAVES, STARTS  # noqa: E402
from facerec.second_opinion import SecondOpinion, Worker  # noqa: E402
from facerec.together import Together, cameras_at_once, cores_per_model  # noqa: E402
from facerec.vision.card_time import CardTime, memory_mb  # noqa: E402
from facerec.vision.quality import MODEL_METHODS, QualityModels  # noqa: E402

from .access import Access  # noqa: E402
from .backup import GalleryBackup  # noqa: E402
from .config_page import ConfigPage, load  # noqa: E402
from .export import ExportedCopy  # noqa: E402
from .language import Languages
from .guided_video import GuidedVideo  # noqa: E402
from .health import ANALYSIS_ERROR, AnalysisHealth  # noqa: E402
from .motion import CameraMotion  # noqa: E402
from .mqtt import Listed, Publisher, accepted_cameras  # noqa: E402
from .panel import Panel, in_full  # noqa: E402
from .people import PeoplePage  # noqa: E402
from .stats_page import StatsPage  # noqa: E402
from .supervisor import migrate_options, own_log  # noqa: E402
from .tasks import Tasks  # noqa: E402

VERSION_FILE = Path(__file__).resolve().parents[2] / 'VERSAO'
NEW_PERSON_TITLE = t('Pessoa nova')
LIVE_INTERVAL = 0.5  # s entre imagens da lista com a malha ligada e alguém na imagem
LIST_RESEND = 5.0  # s até a lista ser refeita sem mudança: tira o rosto ao vivo de quem saiu da imagem


def cpu_part(what: str) -> str:
    """Em que parte da CPU do resumo de minuto entra uma etapa do laço."""
    if what.startswith('análise'):
        return t('análise sem modelo')
    return t('gravar') if what.startswith(('gravar', 'cópia', 'exportar')) else t('painel e comandos')


def load_settings() -> Settings:
    if mode.STANDALONE:
        return load({'cameras': []})
    raw = json.loads((storage.DATA / 'options.json').read_text(encoding='utf-8'))
    migrated = migrate_options(OPTION_KEYS)
    return load({**raw, **migrated} if migrated else raw)


def open_stats(history: History, settings: Settings, people: PeoplePage) -> StatsPage:
    names, dual = {c.slug: c.room for c in settings.cameras}, {c.slug for c in settings.cameras if c.detect_source}
    return StatsPage(stats.Statistics(history), names, dual, people.for_stats)


def app_version() -> str:
    return VERSION_FILE.read_text(encoding='utf-8').strip()


@contextlib.contextmanager
def settled() -> Iterator[None]:
    """O que é aberto aqui dentro fica até o App parar: o coletor de memória do Python não o revisa.

    Com muita gente cadastrada, cada revisão parava o reconhecimento por uns 0,2 s. A memória continua sendo devolvida quando alguém sai.
    """
    gc.unfreeze()  # o de uma abertura anterior, no mesmo processo, pode sair
    gc.disable()
    try:
        yield
    finally:
        gc.collect()
        gc.freeze()
        gc.enable()


@settled()
def open_gallery(settings: Settings) -> Gallery:
    storage.migrate_photo_folder()
    storage.import_from_share()
    store = storage.people(recognizer_model())
    try:
        gallery = Gallery(store, store.photos, settings.fixed_names)
    except GalleryRefused as e:
        log(t('App parado: {e}. Nada foi alterado na galeria', e=e))
        raise SystemExit(1) from None
    gallery.store.remove_leftovers()
    gallery.apply_fixed_names()
    if settings.delete_ids:
        gallery.delete(settings.delete_ids)
    storage.restore_samples_from_share(gallery)
    return gallery


def open_second(settings: Settings, gallery: Gallery, devices: Devices | None = None) -> SecondOpinion | None:
    """Segundo modelo, para os rostos em dúvida. Ele só é carregado (e baixado) quando for usado."""
    if not settings.second_model:
        return None
    log(t('Segundo modelo: ligado, só para os rostos em dúvida'))
    return SecondOpinion(gallery, settings.threshold, settings.margin, second_recognizer_model(),
                         Worker(functools.partial(load_second_recognizer, settings.threads, devices)))


def camera_text(c) -> str:
    """Ambiente e endereços para o log, sem a senha."""
    if not c.detect_source:
        return f'{c.room} ({hide_password(c.source)})'
    return t('{room} (detecção: {detect_source}; reconhecimento: {source})', room=c.room, detect_source=hide_password(c.detect_source),
             source=hide_password(c.source))


SAVE_ACTIVITY_EVERY = 60.0  # s entre gravações do total de reconhecimentos e do último visto
RESTART_DELAY = 1.0  # s até reiniciar depois de um ajuste na página
CLOSING = 1.5  # s para os leitores de vídeo e o MQTT terminarem
CONNECTING = 30.0  # s depois de ligar o ambiente em que a câmera ainda sem imagem está só abrindo, não caiu
OPEN_RETRY = 10.0  # s até tentar abrir o vídeo de novo, se nem o leitor dele começou
REGION_WARN_AFTER = 120.0  # s sem ser válida até a região virar aviso no HA (à noite, 80 s já ocorreram e passaram)
MESH_RETRY = 60.0  # s até tentar carregar a malha de novo, se ela falhou (é lento e segura o laço)


class RoomRuntime(RoomVideo):
    """Uma câmera: os vídeos e o motor dela (RoomVideo, igual no computador) e as entidades do ambiente."""

    def __init__(self, camera, engine, entities, fps: float) -> None:
        super().__init__(camera, engine, fps)
        self.entities = entities
        self.list_key: tuple | None = None  # o que a lista publicada mostra
        self.list_sent_at = 0.0
        self.health = AnalysisHealth()
        self.open_retry_at = 0.0
        self.connecting_until = 0.0  # até quando a falta de imagem é só a câmera abrindo
        self.names: list[str] = []  # quem está no ambiente, como publicado por último
        self.left: dict[str, str] = {}  # a contagem de cada um até sair do ambiente
        self.region_bad_since: float | None = None  # desde quando a região de exclusão não é válida

    def open(self) -> None:
        self.health.reset()  # religado: o erro de antes não vale mais
        self.open_retry_at = time.monotonic() + OPEN_RETRY  # só vale se a abertura falhar
        if not self.on:  # numa nova tentativa, o prazo é o da primeira
            self.connecting_until = time.monotonic() + CONNECTING
        super().open()

    @property
    def should_reopen(self) -> bool:
        """Ligado, mas sem leitor nenhum: a abertura falhou e ninguém mais tentaria."""
        return self.on and self.pacing is None and time.monotonic() >= self.open_retry_at

    def just_opening(self) -> bool:
        """Ligado há pouco e ainda sem a primeira imagem: no histórico, pareceria uma queda da câmera."""
        if self.connected:
            self.connecting_until = 0.0  # daqui em diante, ficar sem imagem é queda
        return self.on and time.monotonic() < self.connecting_until

    @property
    def error(self) -> str:
        """Falha contínua da análise. Sem câmera ou desligado, a situação é outra e tem o próprio estado."""
        return self.health.error if self.on and self.connected else ''


class HomeAssistantApp:
    def __init__(self) -> None:
        self.cpu_parts = cpu = CpuParts()  # CPU de cada parte, no resumo de minuto
        self.settings = s = load_settings()
        s.cameras = accepted_cameras(s.cameras, s.shared)  # sem ambientes com entidades de mesmo identificador no HA
        if not s.cameras:
            log(t('Nenhuma câmera cadastrada. Abra a página do App e acrescente a primeira na aba Câmeras'))
        at_once = cameras_at_once(s.parallel_cameras, len(s.cameras))
        cores = cores_per_model(s.threads, at_once)
        limit_cpu(cores)
        self.together = Together(at_once, cpu.join)
        log(t('Análise das câmeras: {at_once} ao mesmo tempo, {cores} núcleo(s) por modelo', at_once=at_once,
              cores=cores) if at_once > 1 else t('Análise das câmeras: em fila'))
        # câmeras de rede 16:9 (o principal, ou o secundário esticado para a proporção dele)
        detector, recognizer = load_detector(s.detector_size, WIDE, s.detector), load_recognizer()
        # detector pequeno para achar o rosto no recorte do stream principal (só com dois streams)
        refiner = load_detector(REFINE_SIZE, model=s.detector) if any(c.detect_source for c in s.cameras) else None
        devices = start_on_card(s.video_card, [m for m in (detector, recognizer, refiner) if m is not None], storage.database(),
                                s.video_card_check, s.video_card_spare)
        cpu.model(detector, t('procurar rostos'), 'detect')
        cpu.model(recognizer, t('reconhecer'), 'get_embedding')
        if refiner is not None:
            cpu.model(refiner, t('rosto no recorte'), 'detect')
        self.together.model(detector, 'detect')
        self.together.model(recognizer, 'get_embedding')
        if refiner is not None:
            self.together.model(refiner, 'detect')
        quality = QualityModels()
        cpu.model(quality, t('qualidade'), 'face_quality', 'learn_check', 'photo_score', 'covered')
        cpu.model(quality, t('ângulo'), 'angles')
        liveness = Liveness()
        cpu.model(liveness, t('prova de vida'), 'score')
        self.together.model(quality, *MODEL_METHODS)
        self.together.model(liveness, 'score')
        began = time.perf_counter()
        self.gallery = open_gallery(s)
        opened = 1000 * (time.perf_counter() - began)
        self.exported = ExportedCopy()  # cópia no /share, apagada depois de 24 h
        self.guarded(t('exportar a galeria'), self.exported.start, s.export_gallery)
        self.video = GuidedVideo(s.video_folder)  # vídeo do último Juntar amostras de cada pessoa, apagado depois de 1 h
        self.filmed: tuple | None = None  # (Juntar amostras, ambiente) do vídeo sendo gravado
        self.history = History(storage.HISTORY, s.history_days, self.gallery.index.names)
        self.record_start(opened)
        self.hub = Hub(s, self.gallery, detector, recognizer, quality, liveness, self.history.light_days(), refiner,
                       open_second(s, self.gallery, devices))
        s.shared = s.shared or (s.cameras[0].slug if s.cameras else mode.SHARED)
        self.pub = Publisher(s.cameras, s.shared)
        self.tasks = Tasks([c.room for c in s.cameras])
        self.rooms = [RoomRuntime(c, e, r, s.fps) for c, e, r in zip(s.cameras, self.hub.engines, self.pub.rooms)]
        self.panel = Panel(self.rooms, self.pub, self.people_in, s.confirm_people)  # página do App
        self.panel.languages = Languages(lambda: self.settings.language)
        if mode.STANDALONE:
            self.panel.access = Access(storage.database())
        self.backup = GalleryBackup(mode.backup_folder())
        for camera in s.cameras:
            self.panel.motors[camera.slug] = motor = Motor(camera.source, camera.room)
            motor.start()
        self.task_of = {'guided': '', 'photo': ''}  # de quem é o último Juntar amostras e o último Trocar foto
        self.panel.gallery = PeoplePage(self)
        self.panel.history = self.history
        keep_records(self.history.record)
        self.activity_at = 0.0  # última gravação da atividade das pessoas
        if (activity := self.history.activity()) is not None:
            self.gallery.take_activity(activity)
        self.panel.stats = open_stats(self.history, s, self.panel.gallery)
        self.panel.config = ConfigPage(self)
        self.restart_at: float | None = None  # quando reiniciar para aplicar o que mudou na página
        self.report = MinuteReport(cpu, self.keep_minute)
        self.card = CardTime()  # uso da placa de vídeo, para as estatísticas
        self.second_done = 0, 0.0  # quanto o segundo modelo já trabalhou no último resumo
        self.motion = CameraMotion([] if mode.STANDALONE else [c.motion_entity for c in s.cameras])  # sensor de movimento das câmeras
        log(t('Câmeras: {cameras}', cameras=joined(', ', [camera_text(c) for c in s.cameras])))
        for line in video_card_report():
            log(t('Placa de vídeo, driver {line}', line=line))
        log(t('Limiar {threshold}, margem {margin}, aprende a partir de {learn_threshold} (qualidade mínima {learn_min_quality})', threshold=s.threshold,
              margin=s.margin, learn_threshold=s.learn_threshold, learn_min_quality=s.learn_min_quality))
        self.mesher: Any = None
        self.draw_mesh: Any = None  # FaceMesh só é carregado quando alguma malha é ligada
        self.mesh_retry_at = 0.0

    def keep_people(self, now: bool = False) -> None:
        """O espelho do cadastro e, a cada minuto, o que mudou com os reconhecimentos."""
        if self.history.reopen() and (kept := self.history.activity()):  # o disco estava cheio na partida: valem os contadores dele
            self.gallery.take_activity(kept)
        self.history.sync_people(self.gallery.index.names)
        if now or not 0 <= time.monotonic() - self.activity_at < SAVE_ACTIVITY_EVERY:
            self.activity_at = time.monotonic()
            activity = self.gallery.activity()
            self.gallery.store.save_activity(None if self.history.save_activity(activity) else activity)  # sem o histórico, no banco do App

    def bring_old_log(self) -> None:
        """Passa para o banco, uma vez, o que as versões antigas escreveram no log e o HA ainda guarda."""
        if mode.STANDALONE or self.history.records_since() is None:
            return
        try:
            total = self.history.bring_old_log(own_log(), {c.room: c.slug for c in self.settings.cameras})
            log(t('Log das versões anteriores copiado para o banco: {total} registros. Daqui em diante, no log ficam a partida, os avisos e os erros', total=total))
        except Exception as e:  # noqa: BLE001 - tenta de novo na próxima partida
            log(t('Log das versões anteriores não copiado para o banco ({error}: {e}). Nova tentativa na próxima partida', error=type(e).__name__, e=e))

    def record_start(self, opened: float) -> None:
        """A versão e os tempos do cadastro, para comparar uma versão com outra nas Estatísticas."""
        self.history.record(STARTS, [{'at': time.time(), 'room': '', 'version': app_version(), 'open_ms': round(opened, 1), 'people': len(self.gallery.identities),
                                      'samples': sum(len(i.all_prototypes) for i in self.gallery.identities)}])
        self.gallery.on_saved = lambda ms: self.history.record(SAVES, [{'at': time.time(), 'room': '', 'ms': round(ms, 1)}])

    def run(self) -> None:
        threading.Thread(target=self.bring_old_log, name='log antigo', daemon=True).start()
        try:
            self.loop()
        finally:  # App parando: grava o que ainda esperava o próximo intervalo
            self.guarded(t('gravar a galeria'), self.gallery.save, True)
            if self.hub.second is not None:
                self.guarded(t('gravar o segundo modelo'), self.hub.second.save, True)
            self.guarded(t('vídeo do Juntar amostras'), self.video.stop)
            self.guarded(t('gravar as vistas da região de exclusão'), self.panel.save_views)
            self.guarded(t('pessoas no banco'), self.keep_people, True)
            keep_records(None)  # o que vier depois daqui sai no log
            self.guarded(t('fechar o histórico'), self.history.close)
            self.guarded(t('cópia dos bancos do App'), self.gallery.store.tick, True)

    def restart(self) -> None:
        """Reinicia só o programa, daqui a pouco: antes, a página recebe a resposta."""
        self.restart_at = time.monotonic() + RESTART_DELAY

    def close(self) -> None:
        """Fecha as câmeras e o MQTT, para o programa recomeçar. Saindo assim, o HA mantém os últimos estados."""
        for room in self.rooms:
            if room.on:
                self.guarded(t('fechar {of_room}', of_room=room.camera.of_room), room.close)
        self.guarded(t('fechar o MQTT'), self.pub.cli.disconnect)
        time.sleep(CLOSING)

    def loop(self) -> None:
        interval = 1.0 / self.settings.fps
        while self.restart_at is None or time.monotonic() < self.restart_at:
            start = time.monotonic()  # com o relógio do sistema, ele voltar 1 h faria o laço dormir 1 h
            self.guarded(t('página do App'), self.panel.tick)
            self.hub.enroll_name = clean_name(self.tasks.enroll_name)
            for room in self.rooms:
                self.guarded(t('vídeo {of_room}', of_room=room.camera.of_room), self.sync_room, room)
            # um quadro de cada câmera por volta
            self.together.run([functools.partial(self.guarded, t('análise {of_room}', of_room=room.camera.of_room), self.process_room, room)
                               for room in self.rooms])
            for room in self.rooms:
                self.guarded(t('ângulo {of_room}', of_room=room.camera.of_room), self.publish_angle, room)
                self.guarded(t('pessoa confirmada {of_room}', of_room=room.camera.of_room), self.publish_confirmed, room)
                self.guarded(t('região de exclusão {of_room}', of_room=room.camera.of_room), self.publish_region, room)
            self.guarded(t('vistas da região de exclusão'), self.panel.save_views, time.monotonic())
            self.guarded(t('cadastro'), self.tick_commands)
            self.guarded(t('vídeo do Juntar amostras'), self.follow_video)
            self.guarded(t('oferta de cadastro'), self.publish_enrollment)
            for room in self.rooms:
                presence = self.guarded(t('entidades {of_room}', of_room=room.camera.of_room), self.publish_presence, room)
                if presence is not None:  # à parte: a lista com problema não segura o estado do ambiente
                    self.guarded(t('lista {of_room}', of_room=room.camera.of_room), self.publish_list, room, presence)
            self.guarded(t('gravar a galeria'), self.gallery.save)
            self.guarded(t('cópia exportada'), self.exported.tick)
            self.guarded(t('cópia da galeria'), self.backup.tick)
            self.guarded(t('cópia dos bancos do App'), self.gallery.store.tick)
            self.guarded(t('pessoas no banco'), self.keep_people)
            self.guarded(t('limpar o histórico'), self.history.clean)
            self.guarded(t('resumo de minuto'), self.minute_report)
            time.sleep(max(0.0, interval - (time.monotonic() - start)))

    def guarded(self, what: str, action, *args):
        """Uma etapa do laço: se ela falhar, o erro vai para o log e as outras câmeras e etapas seguem.

        Devolve o que a etapa devolveu (None se ela falhou)."""
        try:
            with self.cpu_parts.part(cpu_part(what)):
                return action(*args)
        except Exception as e:  # noqa: BLE001
            if (text := error_text(what, e)) is not None:
                log(text)
            return None

    def sync_room(self, room: RoomRuntime) -> None:
        self.sync_video(room)
        room.engine.confirmer.turn(room.entities.confirm_on)
        room.engine.measure_angle = room.entities.angle_on
        if room.camera.motion_entity:  # sensor de movimento da câmera (lido em segundo plano)
            moving = self.motion.moving(room.camera.motion_entity) if room.entities.motion_on else None
            room.engine.set_camera_motion(moving)
        room.sync_detail()

    @staticmethod
    def publish_angle(room: RoomRuntime) -> None:
        """Ângulo de quem está na imagem agora, com o interruptor "Medir ângulo do rosto" ligado."""
        if not room.on or not room.entities.angle_on:
            text = t('Desligado')
        elif room.error:
            text = ANALYSIS_ERROR
        elif not room.connected:
            text = t('Sem câmera')
        else:
            text = joined('; ', found) if (found := room.engine.angles_now(time.time())) else t('Nenhum rosto')
        room.entities.angle_now = text

    @staticmethod
    def publish_region(room: RoomRuntime) -> None:
        """Aviso de região inválida. Enquanto não há certeza (conferindo, ou inválida há pouco), fica o aviso anterior."""
        exclusion, now = room.engine.exclusion, time.monotonic()
        if not exclusion.invalid:
            room.region_bad_since = None
            if exclusion.state != WAITING:
                room.entities.region_invalid(False)
        elif room.region_bad_since is None:
            room.region_bad_since = now
        elif now - room.region_bad_since >= REGION_WARN_AFTER:
            room.entities.region_invalid(True)

    def publish_confirmed(self, room: RoomRuntime) -> None:
        """Quem está confirmado no ambiente, com a confiança. Sem ver o ambiente, ninguém está."""
        confirmer = room.engine.confirmer
        confirmer.take()  # aqui vale quem está confirmado agora, não cada confirmação
        people: list[dict] = []
        room.entities.proofs = self._proofs(room) if room.on and room.connected and not room.error else {}
        if not room.on or not confirmer.enabled:
            text = t('Desligado')
        elif not self.settings.confirm_people:  # o interruptor do ambiente, sozinho, não liga
            text = t('Desligado na aba Ajustes')
        elif room.error:
            text = ANALYSIS_ERROR
        elif not room.connected:
            text = t('Sem câmera')
        else:
            people = [p for p in map(self._confirmation, confirmer.current(time.time())) if p is not None]
            text = join_names([p['nome'] for p in people])
        room.entities.confirmed(text, people, self._confirmation(confirmer.last))

    def _proofs(self, room: RoomRuntime) -> dict[str, str]:
        """Nome de quem está no ambiente -> se está confirmado, quando termina e por quê, ou por que não está."""
        now, confirmer = time.time(), room.engine.confirmer
        if not confirmer.active:
            return {}
        endings, why, texts = confirmer.endings(now), confirmer.unconfirmed(now), {}
        for name in room.engine.presence.seen:
            identity = self.gallery.by_name(name)
            if identity is None or not identity.name:  # o visitante sem nome nunca é confirmado
                continue
            if identity.id not in endings:
                texts[name] = t('Identidade não confirmada: {reason}', reason=why[identity.id]) if identity.id in why else t('Identidade não confirmada')
            elif (ending := endings[identity.id]) is None:
                texts[name] = t('Identidade confirmada')
            else:
                texts[name] = t('Identidade confirmada, termina em {countdown}: {reason}', countdown=clock(ending[0]), reason=ending[1])
        return texts

    def _confirmation(self, found: Confirmation | None) -> dict | None:
        """Os dados de uma confirmação para o HA (None: sem confirmação, ou o ID foi apagado)."""
        identity = self.gallery.get(found.identity_id) if found is not None else None
        if found is None or identity is None:
            return None
        return {t('nome'): self.gallery.display_name(identity), t('confianca'): round(100 * found.sim),
                t('rosto_de_verdade'): round(100 * found.live), t('quando'): moment(found.at, '%d/%m/%Y %H:%M:%S')}

    def tick_commands(self) -> None:
        """Andamento da oferta de cadastro, do Juntar amostras e do Trocar foto."""
        for what, task in (('guided', self.hub.guided.capture), ('photo', self.hub.photo_swap.swap)):
            if task is not None:
                self.task_of[what] = task.identity.id
        guided = self.hub.tick()
        name = self.hub.suggested_name(self.tasks.enroll_name)
        if name is not None:  # nome de quem a pessoa nova se parece (ou a sugestão saindo)
            self.tasks.enroll_name = name
        if guided:
            self.tasks.guided_text = guided  # andamento do cadastro guiado
        swap = self.hub.photo_swap.tick(time.time())
        if swap:
            self.tasks.photo_text = swap  # andamento e resultado do Trocar foto

    def minute_report(self) -> None:
        self.report.run(self.rooms)  # resumo de minuto (motor, CPU e atraso)
        light_days = self.hub.take_light_days()
        if light_days is not None:  # um minuto novo na referência de luz (sobrevive ao reinício)
            self.history.save_light_days(light_days)

    def keep_minute(self, numbers: dict[tuple[str, str], float], seconds: float | None) -> None:
        """Guarda os números do último minuto, para a aba Estatísticas. `seconds`: None se o processador não foi medido agora."""
        if seconds is None:
            self.history.count(numbers, time.time())
            return
        pids: list[int | str] = ['self', *(video.pid for room in self.rooms for _name, video in room.videos() if video.pid is not None)]
        used = {stats.CARD + part: spent for part, spent in self.card.take(pids).items()}
        if seconds:
            used |= {stats.SECONDS: seconds, stats.MEMORY: seconds * sum(map(memory_mb, pids))}
        else:
            used = {}  # sem o tempo medido, a média sairia errada
        if self.hub.second is not None:
            (calls, ms), worker = self.second_done, self.hub.second.worker
            self.second_done = worker.calls, worker.ms
            used |= {stats.SECOND: worker.calls - calls, stats.SECOND_MS: worker.ms - ms}
        self.history.count({**numbers, **{('', name): value for name, value in used.items()}}, time.time())

    def process_room(self, room: RoomRuntime) -> None:
        """Um quadro novo da câmera, se houver: analisa e publica os quadrados do painel."""
        if room.health.pending and not room.connected:
            room.health.reset()  # a câmera caiu: uma falha de antes não se soma à de depois
        try:
            step = room.step()
        except Exception as e:
            room.health.failed(e, time.monotonic())
            raise  # quem chama põe no log
        if step is None:
            return
        result, (height, width) = step
        if result.detected:
            blind = room.health.worked(time.monotonic()) - room.unseen  # o que o quadro já descontou não conta de novo
            room.engine.presence.extend(max(0.0, blind), time.time())
        if result.detected and room.entities.marks_on:  # quadrados no vídeo da página
            room.entities.boxes = face_boxes(result.marks, width, height)

    def sync_video(self, room: RoomRuntime) -> None:
        """Abre ou fecha o vídeo do ambiente conforme os interruptores (geral e do ambiente).

        Desligado, os streams são fechados e quem estava no ambiente sai na hora: o sensor passa a
        "Desligado", não "Ninguém".
        """
        active = self.pub.room_active(room.entities)
        if active and (not room.on or room.should_reopen):
            room.open()
        elif not active and room.on:
            room.close()
            room.entities.boxes = []  # sem vídeo, sem quadrados

    # ------------------------------------------------ pedidos da página ---
    def delete_person(self, action, confirmation: str, ident: str) -> str:
        """Apaga o ID; o Juntar amostras e o Trocar foto dele, se estavam em andamento, avisam na página."""
        tasks, hub = self.tasks, self.hub
        guided, swap = hub.guided.active, hub.photo_swap.active
        message = action(ident, confirmation)
        if self.gallery.get(ident) is None:
            self.guarded(t('apagar o vídeo do ID'), self.video.forget, ident)
        if guided and not hub.guided.active:
            tasks.guided_text = hub.guided.status
        if swap and not hub.photo_swap.active:
            tasks.photo_text = t('Troca encerrada: o ID foi apagado')
        return message

    def enroll(self) -> None:
        if self.hub.enroll(self.tasks.enroll_name):  # o resultado sai no status da oferta
            self.tasks.enroll_name = ''

    def swap_photo(self, ident: str) -> str:
        self.hub.photo_swap.set_duration(self.tasks.photo_seconds)
        return self.hub.swap_photo(ident, room=self.tasks.room)

    def start_guided(self, ident: str) -> str:
        self.hub.guided.set_duration(self.tasks.guided_seconds)
        before = self.hub.guided.capture
        message = self.hub.start_guided(ident, room=self.tasks.room)
        capture = self.hub.guided.capture
        if capture is not None and capture is not before and self.tasks.record_guided:
            self.guarded(t('gravar o vídeo do Juntar amostras'), self._film, capture)
        return message

    def _film(self, capture) -> None:
        room = next(r for r in self.rooms if r.camera.room == self.tasks.room)
        if room.on:  # com o reconhecimento do ambiente desligado, a câmera dele não é aberta
            self.video.start(capture.identity.id, room.camera.source, room.camera.room, capture.duration)
            self.filmed = capture, room

    def cancel_guided(self) -> str:
        self.guarded(t('descartar o vídeo do Juntar amostras'), self.video.stop, True)
        return self.hub.cancel_guided()

    def delete_video(self, ident: str) -> str:
        who = self.gallery.get(ident)
        if who is None:
            return t('Escolha o ID para apagar o vídeo')
        name = self.gallery.display_name(who)
        return t('Vídeo de {name} apagado', name=name) if self.video.forget(who.id) else t('{name} não tem vídeo guardado', name=name)

    def follow_video(self) -> None:
        """O vídeo dura o que durar o Juntar amostras: para quando ele termina (ou se o interruptor ou o ambiente
        for desligado). Também apaga os vídeos vencidos."""
        if self.video.recording and self.filmed is not None:
            capture, room = self.filmed
            if self.hub.guided.capture is not capture or not self.tasks.record_guided or not room.on:
                self.video.stop()
        self.video.tick()

    # ---------------------------------------------------------- publicar ---
    def publish_enrollment(self) -> None:
        self.pub.new_person(self.hub.enrollment.active)

    def in_the_room(self, presence: PresenceState) -> list[Person]:
        """Quem está no ambiente e tem cadastro, com o ID."""
        found = ((name, self.gallery.by_name(name)) for name in presence.known + presence.unknown)
        return [Person(name, identity.id) for name, identity in found if identity is not None]

    def publish_presence(self, room: RoomRuntime) -> PresenceState | None:
        """Quem está no ambiente. Com a análise falhando, "Ninguém" seria mentira: numa falha que pode ser
        isolada, fica o que já estava publicado; se ela continua, o sensor passa a mostrar o erro.

        Devolve o que a lista deve mostrar (None: ela também fica como está)."""
        engine, entities, error = room.engine, room.entities, room.error
        if room.on and room.connected and room.health.pending:
            return None
        if error:
            presence = PresenceState([], [], ANALYSIS_ERROR, ANALYSIS_ERROR)
            entities.boxes = []  # os quadrados da última análise boa não valem mais
        else:
            presence = room.presence_state()
        entities.countdown = presence.countdown
        off = not room.on
        room.names = [] if off else presence.known + presence.unknown
        room.left = presence.left
        connected = not off and room.connected
        light = t('Desligado') if off else ANALYSIS_ERROR if error else engine.light
        if light:
            entities.light = light
        if engine.light and connected and not error:
            self.history.changed(LIGHT, room.camera.slug, engine.light, time.time())
        if not room.just_opening():
            self.history.changed(PRESENCE, room.camera.slug, in_full(t('Desligado') if off else presence.text), time.time(),
                                 [] if off else self.in_the_room(presence))
        entities.state(
            t('Desligado') if off else presence.text,
            {
                t('pessoas'): presence.known,
                t('nao_identificado'): presence.unidentified,
                t('erro'): error or None,
            },
        )
        return presence

    def people_in(self, slug: str) -> list[dict]:
        """Quem está no ambiente, para a página do App: nome, ID e a cor da pessoa, a mesma da galeria."""
        room = next(room for room in self.rooms if room.camera.slug == slug)
        listed, left = room.entities.listed, room.left
        if listed is not None:
            return listed.cards
        return [self._card(self.person_row(name, situation(left.get(name, '')), room.entities.proofs.get(name, '')), False) for name in room.names if name != NEW_PERSON or self.hub.enrollment.active]

    def _card(self, row: Row, photo_on: bool) -> dict:
        """Uma linha da lista, pronta para a página do App."""
        new = row.name == NEW_PERSON_TITLE
        photo = f'api/photo?id={"nova" if new else row.ident}&v={zlib.crc32(row.photo)}' if photo_on and row.photo else ''
        return {'name': row.name, 'id': t('Cadastre na aba Pessoas') if new else row.ident, 'color': hex_color(row_color(row)),
                'photo': photo, 'notes': [capital(text) for text in (row.status, row.proof, row.extra) if text]}

    def publish_list(self, room: RoomRuntime, presence) -> None:
        """Lista de quem está no ambiente: foto, nome, ID e, com a malha ligada, o rosto ao vivo.

        Só para a página do App. Com a foto e a malha desligadas, ela mostra só os nomes e a situação.
        """
        engine, entities = room.engine, room.entities
        tick, mesh_on = time.monotonic(), entities.mesh_on
        if not (mesh_on or entities.photo_on):
            entities.listed = room.list_key = None
            return
        rows = self._list_rows(room, presence, tick)
        # a malha gasta muito: só é desenhada com alguma página aberta mostrando
        live = mesh_on and self.panel.watching(room.camera.slug) and any(view is not None for _, view in rows)
        key = (
            tuple((r.name, r.ident, r.status, r.proof) for r, _ in rows), mesh_on, entities.photo_on, not room.on, room.error, room.connected,
            engine.photos_version, self.hub.enrollment.photos_version,
        )
        due = (live and tick - room.list_sent_at >= LIVE_INTERVAL) or tick - room.list_sent_at >= LIST_RESEND
        if key == room.list_key and not due:
            return
        if live and tick >= self.mesh_retry_at:  # sem a malha, a lista sai só com as fotos
            self.mesh_retry_at = tick + MESH_RETRY
            self.guarded(t('malha {of_room}', of_room=room.camera.of_room), self._draw_live, room, rows)
        entities.listed = Listed(str(tick), [self._card(r, entities.photo_on) for r, _ in rows], [r.live for r, _ in rows])
        room.list_key, room.list_sent_at = key, tick

    def _faces_by_person(self, faces: list) -> tuple[dict[str, FaceView], list[FaceView]]:
        """Rostos na imagem por nome da presença, e os que ainda não têm nome (incerto, desconhecido)."""
        by_person: dict[str, FaceView] = {}
        loose: list[FaceView] = []
        for view in faces:
            identity = self.gallery.get(view.identity_id) if view.known and view.identity_id else None
            if identity is not None:
                by_person.setdefault(self.gallery.display_name(identity), view)
            elif view.new_person:
                by_person.setdefault(NEW_PERSON, view)
            else:
                loose.append(view)
        return by_person, loose

    def _list_rows(self, room: RoomRuntime, presence, tick: float) -> list[tuple[Row, FaceView | None]]:
        """As linhas da lista, cada uma com o rosto que está na imagem agora (ou None)."""
        mesh_on, enrollment = room.entities.mesh_on, self.hub.enrollment
        by_person, loose = self._faces_by_person(room.faces_in_view(tick))
        rows: list[tuple[Row, FaceView | None]] = []
        for name in presence.known + presence.unknown:
            view = by_person.get(name)
            if name == NEW_PERSON and not enrollment.active:
                # ainda sem foto boa: só juntando amostras em silêncio, não entra na lista (entrava
                # e saía como "sem foto, fora de vista"); com a malha, o rosto aparece como os outros
                if view is not None:
                    loose.append(view)
                continue
            rows.append((self.person_row(name, situation('agora' if view is not None else presence.left.get(name, '')), room.entities.proofs.get(name, '')), view))
        if mesh_on:  # rostos na imagem que ainda não têm nome também aparecem, com o recorte ao vivo
            rows += [(Row(v.title, v.detail, None, situation('agora'), known=False), v) for v in loose]
        return rows

    def person_row(self, name: str, status: str, proof: str = '') -> Row:
        if name == NEW_PERSON:
            candidate = self.hub.enrollment.candidate  # oferta aberta: o campo do nome está na aba Pessoas
            return Row(NEW_PERSON_TITLE, 'cadastre na aba Pessoas',
                       candidate.photo if candidate else None, status, known=False)
        identity = self.gallery.by_name(name)
        visitor = name.startswith('Desconhecido (')
        return Row(t('Visitante') if visitor else name, identity.id if identity else '',
                   self.gallery.best_photo(name), status, proof=proof, known=not visitor,
                   color=self.gallery.color(identity) if identity else None)

    def _draw_live(self, room: RoomRuntime, rows: list[tuple[Row, FaceView | None]]) -> None:
        """Põe o rosto ao vivo, com a malha, nas linhas de quem está na imagem."""
        if self.mesher is None:
            self.mesher, self.draw_mesh = load_mesher()  # FaceMesh só é carregado com a malha ligada
        for row, view in rows:
            if view is not None and room.frame is not None:
                row.live = face_live(room.frame, view.face, self.mesher, self.draw_mesh)
                x1, y1, x2, y2 = view.face.bbox[:4]
                row.extra = t('semelhança {sim}, rosto {side} px', sim=number(view.sim), side=int(max(x2 - x1, y2 - y1)))
        self.mesh_retry_at = 0.0  # funcionou


def stop(e: Exception) -> NoReturn:
    log(t('App parado: {e}. Nada foi alterado', e=e))
    raise SystemExit(1) from None


def main() -> None:
    # processo 1 do contêiner: sem isto o SIGTERM é ignorado, e cada parada levava 10 s e um SIGKILL
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    if mode.STANDALONE:  # no HA, a pasta já existe
        storage.DATA.mkdir(parents=True, exist_ok=True)
    try:
        storage.database()
    except (NewerDatabase, OSError) as e:
        stop(e)
    speak(terms.log_language())
    terms.wait()  # instalação nova: nada é baixado antes do aceite
    try:
        app = HomeAssistantApp()
    except (NewerDatabase, DatabaseFailure) as e:  # o das amostras
        stop(e)
    app.guarded(t('abrir a página do App'), app.panel.start, mode.listen())
    app.run()
    log(t('Reiniciando para aplicar as alterações'))
    app.close()
    os.execv(sys.executable, sys.orig_argv)  # o mesmo processo recomeça do zero, sem depender do HA


if __name__ == '__main__':
    main()
