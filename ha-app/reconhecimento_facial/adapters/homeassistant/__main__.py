"""App do Home Assistant: liga a câmera, o motor de reconhecimento e as entidades MQTT.

Publica no HA, por MQTT discovery:
- por ambiente (uma câmera cada): sensor "Quem está na <ambiente>" ("Ana", "Ana e Desconhecido",
  "Ninguém"...), contagem até ficar vazio, passagens (quem passou ou por que não foi
  reconhecido, só texto) e a lista de quem está lá (foto, nome, ID e, com o interruptor
  ligado, a malha facial ao vivo; só em memória, nunca gravada);
- em comum: oferta de cadastro de pessoa nova (nome + botão), galeria e troca de nome dos IDs;
- interruptores de liga/desliga: um por ambiente e um geral (desligado, o vídeo é fechado);
- com "Marcar rostos no vídeo" ligado, a caixa de cada rosto achado (em % da imagem), que o painel
  desenha sobre o vídeo da câmera (o App não gera vídeo nenhum).

Privacidade: nenhum vídeo ou captura é gravado. Ficam em /data só a galeria de embeddings
(vetores numéricos dos rostos) e uma foto por pessoa (a melhor já vista).
"""

from __future__ import annotations

import functools
import json
import os
import signal
import sys
import time
import zlib
from typing import Any

from . import storage

os.environ.setdefault('UNIFACE_CACHE_DIR', str(storage.MODELS))  # antes de importar o uniface

from facerec.confirm import Confirmation  # noqa: E402
from facerec.cpu_parts import CpuParts  # noqa: E402
from facerec.config import OPTION_KEYS, Settings, clean_name  # noqa: E402
from facerec.engine import FaceView  # noqa: E402
from facerec.exclusion import WAITING  # noqa: E402
from facerec.history import LIGHT, PASSAGE, PRESENCE, Event, History, passage_lines  # noqa: E402
from facerec.hub import Hub  # noqa: E402
from facerec.gallery import Gallery, GalleryRefused, GalleryStore, PhotoStore  # noqa: E402
from facerec.gallery.sample import info_of, rooms_text, sample_rows, sides_count  # noqa: E402
from facerec.log import error_text, log  # noqa: E402
from facerec.models import REFINE_SIZE, WIDE, limit_cpu, load_detector, load_mesher, load_recognizer, load_second_recognizer, recognizer_model, second_recognizer_model  # noqa: E402
from facerec.presence import NEW_PERSON, PresenceState, join_names  # noqa: E402
from facerec.render import Row, empty_panel, face_boxes, face_live, gallery_panel, room_panel, row_color  # noqa: E402
from facerec.vision.camera import hide_password, video_card_report  # noqa: E402
from facerec.room import IN_VIEW, MinuteReport, RoomVideo  # noqa: E402
from facerec.ptz import Motor  # noqa: E402
from facerec.second_opinion import SecondOpinion, Worker  # noqa: E402
from facerec.together import Together, cameras_at_once, cores_per_model  # noqa: E402
from facerec.vision.quality import MODEL_METHODS, QualityModels, photo_label  # noqa: E402

from .config_page import ConfigPage, load  # noqa: E402
from .export import ExportedCopy  # noqa: E402
from .guided_video import GuidedVideo  # noqa: E402
from .health import ANALYSIS_ERROR, AnalysisHealth  # noqa: E402
from .motion import CameraMotion  # noqa: E402
from .mqtt import Listed, Publisher, accepted_cameras  # noqa: E402
from .panel import Panel, in_full  # noqa: E402
from .people import PeoplePage  # noqa: E402
from .supervisor import migrate_options  # noqa: E402

GALLERY_RESEND = 600.0  # s entre reenvios da imagem da galeria (não é retida)
CHOSEN_ROWS = 85  # amostras na tabela do painel, as mais novas: acima de 16384 bytes o HA não grava no histórico
NEW_PERSON_TITLE = 'Pessoa nova'
LIVE_INTERVAL = 0.5  # s entre imagens da lista com a malha ligada e alguém na imagem
# A lista é reenviada de tempos em tempos, mesmo vazia: o cartão "ao vivo" do HA só desenha uma imagem
# quando chega a seguinte. Um cartão aberto depois do último envio ficaria em branco, e um celular que
# perdesse o envio da lista vazia continuaria mostrando quem já saiu.
LIST_RESEND = 5.0
LIST_OFF = 'Foto e malha desligadas'  # imagem da lista sem nada para mostrar além do que os sensores já dizem


def cpu_part(what: str) -> str:
    """Em que parte da CPU do resumo de minuto entra uma etapa do laço."""
    if what.startswith('análise'):
        return 'análise sem modelo'
    return 'gravar' if what.startswith(('gravar', 'cópia', 'exportar')) else 'painel e comandos'


def load_settings() -> Settings:
    raw = json.loads((storage.DATA / 'options.json').read_text(encoding='utf-8'))
    migrated = migrate_options(OPTION_KEYS)
    return load({**raw, **migrated} if migrated else raw)


def open_gallery(settings: Settings) -> Gallery:
    storage.migrate_photo_folder()
    storage.import_from_share()
    store = GalleryStore(storage.GALLERY, storage.LEGACY_GALLERY, storage.INITIAL_GALLERIES, recognizer_model())
    try:
        gallery = Gallery(store, PhotoStore(storage.PHOTOS), settings.fixed_names)
    except GalleryRefused as e:
        log(f'App parado: {e}. Nada foi alterado na galeria')
        raise SystemExit(1) from None
    storage.remove_migrated_gallery()
    gallery.store.remove_old_copy()
    gallery.apply_fixed_names()
    if settings.delete_ids:
        gallery.delete(settings.delete_ids)
    storage.restore_samples_from_share(gallery)
    return gallery


def open_second(settings: Settings, gallery: Gallery) -> SecondOpinion | None:
    """Segundo modelo, para os rostos em dúvida. Ele só é carregado (e baixado) quando for usado."""
    if not settings.second_model:
        return None
    log('Segundo modelo: ligado, só para os rostos em dúvida')
    return SecondOpinion(gallery, settings.threshold, settings.margin, second_recognizer_model(), storage.SECOND,
                         Worker(functools.partial(load_second_recognizer, settings.threads)))


def camera_text(c) -> str:
    """Ambiente e endereços para o log, sem a senha."""
    if not c.detect_source:
        return f'{c.room} ({hide_password(c.source)})'
    return f'{c.room} (detecção: {hide_password(c.detect_source)}; reconhecimento: {hide_password(c.source)})'


RESTART_DELAY = 1.0  # s até reiniciar depois de um ajuste na página
CLOSING = 1.5  # s para os leitores de vídeo e o MQTT terminarem
OPEN_RETRY = 10.0  # s até tentar abrir o vídeo de novo, se nem o leitor dele começou
VIDEO_NOTE = 8.0  # s que o resultado do botão Apagar vídeo aparece no sensor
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
        self.names: list[str] = []  # quem está no ambiente, como publicado por último
        self.region_bad_since: float | None = None  # desde quando a região de exclusão não é válida

    def open(self) -> None:
        self.health.reset()  # religado: o erro de antes não vale mais
        self.open_retry_at = time.monotonic() + OPEN_RETRY  # só vale se a abertura falhar
        super().open()

    @property
    def should_reopen(self) -> bool:
        """Ligado, mas sem leitor nenhum: a abertura falhou e ninguém mais tentaria."""
        return self.on and self.pacing is None and time.monotonic() >= self.open_retry_at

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
            log('App parado: nenhum ambiente válido na opção "cameras"')
            raise SystemExit(1)
        at_once = cameras_at_once(s.parallel_cameras, len(s.cameras))
        cores = cores_per_model(s.threads, at_once)
        limit_cpu(cores)
        self.together = Together(at_once, cpu.join)
        log(f'Análise das câmeras: {at_once} ao mesmo tempo, {cores} núcleo(s) por modelo' if at_once > 1 else 'Análise das câmeras: em fila')
        # câmeras de rede 16:9 (o principal, ou o secundário esticado para a proporção dele)
        detector, recognizer = load_detector(s.detector_size, WIDE, s.detector), load_recognizer()
        # detector pequeno para achar o rosto no recorte do stream principal (só com dois streams)
        refiner = load_detector(REFINE_SIZE, model=s.detector) if any(c.detect_source for c in s.cameras) else None
        cpu.model(detector, 'procurar rostos', 'detect')
        cpu.model(recognizer, 'reconhecer', 'get_embedding')
        if refiner is not None:
            cpu.model(refiner, 'rosto no recorte', 'detect')
        self.together.model(detector, 'detect')
        self.together.model(recognizer, 'get_embedding')
        if refiner is not None:
            self.together.model(refiner, 'detect')
        quality = QualityModels()
        cpu.model(quality, 'qualidade', 'face_quality', 'learn_check', 'photo_score', 'covered')
        cpu.model(quality, 'ângulo', 'angles')
        cpu.model(quality, 'prova de vida', 'live')
        self.together.model(quality, *MODEL_METHODS)
        self.gallery = open_gallery(s)
        self.exported = ExportedCopy()  # cópia no /share, apagada depois de 24 h
        self.guarded('exportar a galeria', self.exported.start, s.export_gallery)
        self.video = GuidedVideo()  # vídeo do último Juntar amostras de cada pessoa, apagado depois de 1 h
        self.video_note = ('', 0.0)  # resultado do botão Apagar vídeo e até quando ele aparece no sensor
        self.filmed: tuple | None = None  # (Juntar amostras, ambiente) do vídeo sendo gravado
        self.hub = Hub(s, self.gallery, detector, recognizer, quality, storage.load_light_days(), refiner,
                       open_second(s, self.gallery))
        s.shared = s.shared or s.cameras[0].slug
        self.pub = Publisher(s.cameras, s.shared)
        self.rooms = [RoomRuntime(c, e, r, s.fps) for c, e, r in zip(s.cameras, self.hub.engines, self.pub.rooms)]
        self.panel = Panel(self.rooms, self.pub, self.people_in, s.confirm_people)  # página do App
        for camera in s.cameras:
            self.panel.motors[camera.slug] = motor = Motor(camera.source, camera.room)
            motor.start()
        self.task_of = {'guided': '', 'photo': ''}  # de quem é o último Juntar amostras e o último Trocar foto
        self.panel.gallery = PeoplePage(self)
        self.history = self.panel.history = History(storage.HISTORY, s.history_days)
        self.panel.config = ConfigPage(self)
        self.restart_at: float | None = None  # quando reiniciar para aplicar o que mudou na página
        self.report = MinuteReport(cpu)
        self.motion = CameraMotion([c.motion_entity for c in s.cameras])  # sensor de movimento das câmeras
        log(f'Câmeras: {", ".join(camera_text(c) for c in s.cameras)}')
        for line in video_card_report():
            log(f'Placa de vídeo, driver {line}')
        log(f'Limiar {s.threshold}, margem {s.margin}, aprende a partir de {s.learn_threshold} '
            f'(qualidade mínima {s.learn_min_quality})')
        self.mesher: Any = None
        self.draw_mesh: Any = None  # FaceMesh só é carregado quando alguma malha é ligada
        self.mesh_retry_at = 0.0
        self.last_gallery: list | None = None
        self.last_chosen: tuple | None = None  # amostras do ID escolhido já publicadas
        self.last_suspects = 0  # versão dos alertas publicada por último
        self.gallery_sent_at = 0.0

    def run(self) -> None:
        try:
            self.loop()
        finally:  # App parando: grava o que ainda esperava o próximo intervalo
            self.guarded('gravar a galeria', self.gallery.save, True)
            if self.hub.second is not None:
                self.guarded('gravar o segundo modelo', self.hub.second.save, True)
            self.guarded('vídeo do Juntar amostras', self.video.stop)
            self.guarded('fechar o histórico', self.history.close)

    def restart(self) -> None:
        """Reinicia só o programa, daqui a pouco: antes, a página recebe a resposta."""
        self.restart_at = time.monotonic() + RESTART_DELAY

    def close(self) -> None:
        """Fecha as câmeras e o MQTT, para o programa recomeçar. Saindo assim, o HA mantém os últimos estados."""
        for room in self.rooms:
            if room.on:
                self.guarded(f'fechar {room.camera.of_room}', room.close)
        self.guarded('fechar o MQTT', self.pub.cli.disconnect)
        time.sleep(CLOSING)

    def loop(self) -> None:
        interval = 1.0 / self.settings.fps
        while self.restart_at is None or time.monotonic() < self.restart_at:
            start = time.monotonic()  # com o relógio do sistema, ele voltar 1 h faria o laço dormir 1 h
            self.guarded('comandos', self.handle_commands)
            self.guarded('página do App', self.panel.tick)
            self.hub.enroll_name = clean_name(self.pub.enroll_name)
            for room in self.rooms:
                self.guarded(f'vídeo {room.camera.of_room}', self.sync_room, room)
            # um quadro de cada câmera por volta
            self.together.run([functools.partial(self.guarded, f'análise {room.camera.of_room}', self.process_room, room)
                               for room in self.rooms])
            for room in self.rooms:
                self.guarded(f'passagens {room.camera.of_room}', self.publish_passages, room)
                self.guarded(f'ângulo {room.camera.of_room}', self.publish_angle, room)
                self.guarded(f'pessoa confirmada {room.camera.of_room}', self.publish_confirmed, room)
                self.guarded(f'região de exclusão {room.camera.of_room}', self.publish_region, room)
            self.guarded('cadastro', self.tick_commands)
            self.guarded('vídeo do Juntar amostras', self.follow_video)
            self.guarded('oferta de cadastro', self.publish_enrollment)
            for room in self.rooms:
                presence = self.guarded(f'entidades {room.camera.of_room}', self.publish_presence, room)
                if presence is not None:  # à parte: a lista com problema não segura o estado do ambiente
                    self.guarded(f'lista {room.camera.of_room}', self.publish_list, room, presence)
            self.guarded('painel da galeria', self.publish_gallery)
            self.guarded('amostras do ID escolhido', self.publish_chosen_samples)
            self.guarded('amostras suspeitas', self.publish_suspects)
            self.guarded('imagens', self.pub.flush_images)
            self.guarded('gravar a galeria', self.gallery.save)
            self.guarded('cópia exportada', self.exported.tick)
            self.guarded('limpar o histórico', self.history.clean)
            self.guarded('resumo de minuto', self.minute_report)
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

    def publish_passages(self, room: RoomRuntime) -> None:
        for passage in room.engine.take_passages():
            room.entities.passage(passage)
            self.history.add(Event(time.time() - passage['duracao_s'], room.camera.slug, PASSAGE, passage['resultado'], passage_lines(passage)))

    @staticmethod
    def publish_angle(room: RoomRuntime) -> None:
        """Ângulo de quem está na imagem agora, com o interruptor "Medir ângulo do rosto" ligado."""
        if not room.on or not room.entities.angle_on:
            text = 'Desligado'
        elif room.error:
            text = ANALYSIS_ERROR
        elif not room.connected:
            text = 'Sem câmera'
        else:
            text = '; '.join(room.engine.angles_now(time.time())) or 'Nenhum rosto'
        room.entities.angle(text)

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
        if not room.on or not confirmer.enabled:
            text = 'Desligado'
        elif not self.settings.confirm_people:  # o interruptor do ambiente, sozinho, não liga
            text = 'Desligado na aba Ajustes'
        elif room.error:
            text = ANALYSIS_ERROR
        elif not room.connected:
            text = 'Sem câmera'
        else:
            people = [p for p in map(self._confirmation, confirmer.current(time.time())) if p is not None]
            text = join_names([p['nome'] for p in people])
        room.entities.confirmed(text, people, self._confirmation(confirmer.last))

    def _confirmation(self, found: Confirmation | None) -> dict | None:
        """Os dados de uma confirmação para o HA (None: sem confirmação, ou o ID foi apagado)."""
        identity = self.gallery.get(found.identity_id) if found is not None else None
        if found is None or identity is None:
            return None
        return {'nome': self.gallery.display_name(identity), 'confianca': round(100 * found.sim),
                'rosto_de_verdade': round(100 * found.live),
                'quando': time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(found.at))}

    def tick_commands(self) -> None:
        """Andamento da oferta de cadastro, do Juntar amostras e do Trocar foto."""
        for what, task in (('guided', self.hub.guided.capture), ('photo', self.hub.photo_swap.swap)):
            if task is not None:
                self.task_of[what] = task.identity.id
        guided = self.hub.tick()
        name = self.hub.suggested_name(self.pub.enroll_name)
        if name is not None:  # nome de quem a pessoa nova se parece (ou a sugestão saindo)
            self.pub.set_enroll_name(name)
        if guided:
            self.pub.guided_status(guided)  # andamento do cadastro guiado
        self.pub.guided_left(self.hub.guided.remaining(time.time()))  # contagem regressiva
        swap = self.hub.photo_swap.tick(time.time())
        if swap:
            self.pub.photo_status(swap)  # andamento e resultado do Trocar foto
        self.pub.photo_left(self.hub.photo_swap.remaining(time.time()))

    def minute_report(self) -> None:
        self.report.run(self.rooms)  # resumo de minuto (motor, CPU e atraso)
        light_days = self.hub.take_light_days()
        if light_days is not None:  # um minuto novo na referência de luz (sobrevive ao reinício)
            storage.save_light_days(light_days)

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
        if result.detected and room.entities.marks_on:  # quadrados no vídeo do painel
            room.entities.marks(face_boxes(result.marks, width, height))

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
            room.entities.marks([])  # sem vídeo, sem quadrados
            room.entities.photos_pending = True

    # ---------------------------------------------------------- comandos ---
    def handle_commands(self) -> None:
        """Os botões apertados desde a última volta."""
        pub, hub = self.pub, self.hub
        self._button('enroll_requested', 'Cadastrar pessoa', self.enroll, self._enroll_failed)
        self._button('rename_requested', 'Renomear ID', lambda: hub.rename(pub.selected_id(), pub.edit_name),
                     pub.edit_status)
        self._button('delete_requested', 'Apagar ID', lambda: self.delete_person(hub.delete, pub.delete_name), pub.delete_status)
        self._button('was_person_requested', 'É esta pessoa', lambda: self.delete_person(hub.was_person, pub.chosen_person()),
                     pub.delete_status)
        self._button('restore_requested', 'Restaurar amostra suspensa', lambda: hub.restore_suspended(pub.restore_choice),
                     pub.restore_status)
        self._button('different_requested', 'São pessoas diferentes', lambda: hub.set_different(pub.pair_choice, True),
                     pub.pair_status)
        self._button('undo_different_requested', 'Desfazer pessoas diferentes',
                     lambda: hub.set_different(pub.pair_choice, False), pub.pair_status)
        self._button('photo_reset_requested', 'Trocar foto do ID', self.swap_photo, pub.photo_status)
        self._button('photo_stop_requested', 'Parar Trocar foto', hub.photo_swap.stop, pub.photo_status)
        self._button('photo_cancel_requested', 'Cancelar e voltar foto', hub.cancel_photo_swap, pub.photo_status)
        self._button('guided_requested', 'Juntar amostras do ID', self.start_guided, pub.guided_status)
        self._button('guided_cancel_requested', 'Cancelar e descartar', self.cancel_guided, pub.guided_status)
        self._button('video_delete_requested', 'Apagar vídeo', self.delete_video, self._note_video)
        self._button('guided_stop_requested', 'Parar e guardar', hub.stop_guided, pub.guided_status)

    def _button(self, flag: str, name: str, action, status) -> None:
        """Se o botão foi apertado, faz o que ele pede e mostra a resposta, também quando dá errado."""
        if not getattr(self.pub, flag):
            return
        setattr(self.pub, flag, False)
        try:
            message = action()
        except Exception as e:  # noqa: BLE001 - um botão com problema não segura os outros
            if (text := error_text(f'botão {name}', e)) is not None:
                log(text)
            message = hide_password(f'{name}: falhou ({type(e).__name__}: {e}). Consulte o log do App')
        if message:
            status(message)

    # sem `ident`, vale o ID escolhido no painel do HA; a página do App diz qual é
    def delete_person(self, action, confirmation: str, ident: str | None = None) -> str:
        """Apaga o ID escolhido; o Juntar amostras e o Trocar foto dele, se estavam em andamento, avisam no painel."""
        pub, hub, ident = self.pub, self.hub, self.pub.selected_id() if ident is None else ident
        guided, swap = hub.guided.active, hub.photo_swap.active
        message = action(ident, confirmation)
        if ident and self.gallery.get(ident) is None:
            self.guarded('apagar o vídeo do ID', self.video.forget, ident)
            if ident == pub.selected_id():
                pub.deleted()
        if guided and not hub.guided.active:
            pub.guided_status(hub.guided.status)
        if swap and not hub.photo_swap.active:
            pub.photo_status('Troca encerrada: o ID foi apagado')
        return message

    def enroll(self) -> None:
        if self.hub.enroll(self.pub.enroll_name):  # o resultado sai no status da oferta (publish_enrollment)
            self.pub.set_enroll_name('')

    def _enroll_failed(self, message: str) -> None:
        self.hub.enrollment.refuse(message, clean_name(self.pub.enroll_name), time.time())

    def swap_photo(self, ident: str | None = None) -> str:
        self.hub.photo_swap.set_duration(self.pub.photo_seconds)
        return self.hub.swap_photo(self.pub.selected_id() if ident is None else ident, room=self.pub.photo_room)

    def start_guided(self, ident: str | None = None) -> str:
        self.hub.guided.set_duration(self.pub.guided_seconds)
        before = self.hub.guided.capture
        message = self.hub.start_guided(self.pub.selected_id() if ident is None else ident, room=self.pub.guided_room)
        capture = self.hub.guided.capture
        if capture is not None and capture is not before and self.pub.record_guided:
            self.guarded('gravar o vídeo do Juntar amostras', self._film, capture)
        return message

    def _film(self, capture) -> None:
        room = next(r for r in self.rooms if r.camera.room == self.pub.guided_room)
        if room.on:  # com o reconhecimento do ambiente desligado, a câmera dele não é aberta
            self.video.start(capture.identity.id, room.camera.source, room.camera.room, capture.duration)
            self.filmed = capture, room

    def cancel_guided(self) -> str:
        self.guarded('descartar o vídeo do Juntar amostras', self.video.stop, True)
        return self.hub.cancel_guided()

    def delete_video(self, ident: str | None = None) -> str:
        who = self.gallery.get(self.pub.selected_id() if ident is None else ident)
        if who is None:
            return 'Escolha o ID para apagar o vídeo'
        name = self.gallery.display_name(who)
        return f'Vídeo de {name} apagado' if self.video.forget(who.id) else f'{name} não tem vídeo guardado'

    def _note_video(self, text: str) -> None:
        self.video_note = text, time.monotonic() + VIDEO_NOTE

    def follow_video(self) -> None:
        """O vídeo dura o que durar o Juntar amostras: para quando ele termina (ou se o interruptor ou o ambiente
        for desligado). Também apaga os vídeos vencidos."""
        if self.video.recording and self.filmed is not None:
            capture, room = self.filmed
            if self.hub.guided.capture is not capture or not self.pub.record_guided or not room.on:
                self.video.stop()
        self.video.tick()
        self.pub.guided_video(self._video_text())

    def _video_text(self) -> str:
        note, until = self.video_note
        if time.monotonic() < until:
            return note
        if self.video.recording:
            return 'Gravando'
        kept = [(self.gallery.get(ident), until) for ident, until in self.video.kept()]
        texts = [f'{self.gallery.display_name(who)}, até {time.strftime("%H:%M", time.localtime(until))}'
                 for who, until in kept if who is not None]
        return '; '.join(texts) or 'Nenhum vídeo guardado'

    # ---------------------------------------------------------- publicar ---
    def publish_enrollment(self) -> None:
        enrollment = self.hub.enrollment
        for jpeg in enrollment.take_photos():
            # sem foto: oferta aberta (completar cadastro fraco) ainda sem foto boa, ou oferta encerrada
            self.pub.candidate_photo(jpeg or empty_panel('Ainda sem foto boa' if enrollment.active else 'Nenhuma pessoa nova'))
        self.pub.new_person(enrollment.active)
        self.pub.enroll_status(enrollment.status)

    def publish_presence(self, room: RoomRuntime) -> PresenceState | None:
        """Quem está no ambiente. Com a análise falhando, "Ninguém" seria mentira: numa falha que pode ser
        isolada, fica o que já estava publicado; se ela continua, o sensor passa a mostrar o erro.

        Devolve o que a lista deve mostrar (None: ela também fica como está)."""
        gallery, engine, entities, error = self.gallery, room.engine, room.entities, room.error
        if room.on and room.connected and room.health.pending:
            return None
        if error:
            presence = PresenceState([], [], ANALYSIS_ERROR, ANALYSIS_ERROR)
            entities.marks([])  # os quadrados da última análise boa não valem mais
        else:
            presence = room.presence_state()
        entities.countdown(presence.countdown)
        off = not room.on
        room.names = [] if off else presence.known + presence.unknown
        connected = not off and room.connected
        light = 'Desligado' if off else ANALYSIS_ERROR if error else engine.light
        if light:
            entities.light(light)
        if engine.light and connected and not error:
            self.history.changed(LIGHT, room.camera.slug, engine.light, time.time())
        self.history.changed(PRESENCE, room.camera.slug, in_full('Desligado' if off else presence.text), time.time())
        entities.state(
            'Desligado' if off else presence.text,
            {
                'reconhecimento_ligado': not off,
                'pessoas': presence.known,
                'nao_identificado': presence.unidentified,
                'desconhecidos': [n[len('Desconhecido (') : -1] for n in presence.unknown],
                'pessoas_na_galeria': sorted({gallery.display_name(i) for i in gallery.identities}),
                'camera_conectada': connected,
                'erro': error or None,
            },
        )
        return presence

    def people_in(self, slug: str) -> list[dict]:
        """Quem está no ambiente, para a página do App: nome, ID e a cor da pessoa, a mesma da galeria."""
        names = next(room.names for room in self.rooms if room.camera.slug == slug)
        listed = next(room.entities.listed for room in self.rooms if room.camera.slug == slug)
        if listed is not None:
            return listed.cards
        return [self._card(self.person_row(name, ''), False) for name in names if name != NEW_PERSON or self.hub.enrollment.active]

    def _card(self, row: Row, photo_on: bool) -> dict:
        """Uma linha da lista, pronta para a página do App."""
        new = row.name == NEW_PERSON_TITLE
        photo = f'api/photo?id={"nova" if new else row.ident}&v={zlib.crc32(row.photo)}' if photo_on and row.photo else ''
        return {'name': row.name, 'id': 'Cadastre na aba Pessoas' if new else row.ident, 'color': '#{2:02x}{1:02x}{0:02x}'.format(*row_color(row)),
                'photo': photo, 'notes': [text[:1].upper() + text[1:] for text in (row.status, row.extra.replace('.', ',')) if text]}

    def publish_list(self, room: RoomRuntime, presence) -> None:
        """Lista de quem está no ambiente: foto, nome, ID e, com a malha ligada, o rosto ao vivo.

        Com a foto e a malha desligadas, os nomes já estão no sensor "Quem está": a imagem para de ser enviada. Vai só
        uma, com o aviso, para o HA não continuar mostrando a última lista (talvez de quem já saiu).
        """
        engine, entities = room.engine, room.entities
        now, tick, mesh_on = time.time(), time.monotonic(), entities.mesh_on
        if tick < self.pub.images_after:
            entities.listed = None
            return
        if not (mesh_on or entities.photo_on):
            entities.listed = None
            if entities.photos_pending:
                entities.photos(room_panel([], False, LIST_OFF, False))
                room.list_key, room.list_sent_at, entities.photos_pending = None, tick, False
            return
        rows = self._list_rows(room, presence, now, tick)
        live = mesh_on and any(view is not None for _, view in rows)
        empty = self._empty_text(room, presence)
        key = (
            tuple((r.name, r.ident, r.status) for r, _ in rows), '' if rows else empty, mesh_on, entities.photo_on, not room.on, room.error, room.connected,
            engine.photos_version, self.hub.enrollment.photos_version,
        )
        due = (live and tick - room.list_sent_at >= LIVE_INTERVAL) or tick - room.list_sent_at >= LIST_RESEND
        if key == room.list_key and not entities.photos_pending and not due:
            return
        if live and tick >= self.mesh_retry_at:  # sem a malha, a lista sai só com as fotos
            self.mesh_retry_at = tick + MESH_RETRY
            self.guarded(f'malha {room.camera.of_room}', self._draw_live, room, rows)
        entities.photos(room_panel([r for r, _ in rows], mesh_on, empty, entities.photo_on))
        entities.listed = Listed(str(tick), [self._card(r, entities.photo_on) for r, _ in rows], [r.live for r, _ in rows])
        room.list_key, room.list_sent_at, entities.photos_pending = key, tick, False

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

    def _list_rows(self, room: RoomRuntime, presence, now: float, tick: float) -> list[tuple[Row, FaceView | None]]:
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
            in_view = view is not None or now - room.engine.presence.seen.get(name, 0.0) < IN_VIEW
            # a situação só aparece com a malha: desligada, a linha fica com foto, nome e ID
            status = ('na imagem agora' if in_view else 'fora de vista') if mesh_on else ''
            rows.append((self.person_row(name, status), view))
        if mesh_on:  # rostos na imagem que ainda não têm nome também aparecem, com o recorte ao vivo
            rows += [(Row(v.title, v.detail, None, 'na imagem agora', known=False), v) for v in loose]
        return rows

    def person_row(self, name: str, status: str) -> Row:
        if name == NEW_PERSON:
            candidate = self.hub.enrollment.candidate  # oferta aberta: o campo do nome está no painel
            return Row(NEW_PERSON_TITLE, 'digite o nome abaixo para cadastrar',
                       candidate.photo if candidate else None, status, known=False)
        identity = self.gallery.by_name(name)
        visitor = name.startswith('Desconhecido (')
        return Row('Visitante' if visitor else name, identity.id if identity else '',
                   self.gallery.best_photo(name), status, known=not visitor)

    def _draw_live(self, room: RoomRuntime, rows: list[tuple[Row, FaceView | None]]) -> None:
        """Põe o rosto ao vivo, com a malha, nas linhas de quem está na imagem."""
        if self.mesher is None:
            self.mesher, self.draw_mesh = load_mesher()  # FaceMesh só é carregado com a malha ligada
        for row, view in rows:
            if view is not None and room.frame is not None:
                row.live = face_live(room.frame, view.face, self.mesher, self.draw_mesh)
                x1, y1, x2, y2 = view.face.bbox[:4]
                row.extra = f'semelhança {view.sim:.2f}, rosto {int(max(x2 - x1, y2 - y1))} px'
        self.mesh_retry_at = 0.0  # funcionou

    @staticmethod
    def _empty_text(room: RoomRuntime, presence) -> str:
        """O que a lista mostra quando não tem nenhuma linha."""
        if not room.on:
            return 'Reconhecimento desligado'
        if room.error:
            return ANALYSIS_ERROR
        if not room.connected:
            return 'Sem câmera'
        if room.entities.mesh_on:
            return 'Nenhum rosto na imagem'
        if presence.known or presence.unknown:
            return 'Ninguem reconhecido'  # só a pessoa nova sem foto: o sensor diz "Desconhecido"
        if presence.unidentified:
            return 'Rosto visto, sem identificar'
        return f'{room.engine.camera.room} {room.engine.camera.empty}'

    def publish_suspects(self) -> None:
        suspects = self.hub.suspects
        if suspects.version != self.last_suspects:  # retido no broker: só publica quando muda
            self.pub.suspects(suspects.count, suspects.report())
            self.pub.suspended(list(suspects.suspended_options()), suspects.suspended_report())
            self.pub.pairs(list(suspects.pair_options()), suspects.pairs_report())
            self.last_suspects = suspects.version

    def publish_chosen_samples(self) -> None:
        """De onde veio cada amostra do ID escolhido em "ID para editar", só quando muda."""
        chosen = self.pub.selected_id()
        identity = next((i for i in self.gallery.identities if i.id == chosen), None)
        normal, night = (identity.prototypes, identity.night_prototypes) if identity else ([], [])
        name = self.gallery.display_name(identity) if identity else None
        signature = (chosen, name, [info_of(e) for e in normal], [info_of(e) for e in night])
        if signature == self.last_chosen:
            return
        rows = sample_rows(normal, night)
        total, known = len(normal) + len(night), len(rows)
        rows = rows[:CHOSEN_ROWS]
        self.pub.chosen_samples(total, {
            'pessoa': name, 'id': chosen or None, 'origem_desconhecida': total - known,
            'por_angulo': sides_count(normal + night), 'fora_da_lista': known - len(rows), 'amostras': rows,
        })
        self.last_chosen = signature

    def publish_gallery(self) -> None:
        """Aba de gerenciamento: lista de todos os cadastrados e a grade com as fotos deles."""
        pub, gallery = self.pub, self.gallery
        signature = [
            (i.id, gallery.display_name(i), sides_count(i.prototypes), sides_count(i.night_prototypes),
             round(i.photo_score), i.last_room,
             int(i.last_seen // 60) if i.last_seen else None)  # muda a cada minuto, não a cada quadro
            for i in gallery.identities
        ]
        if time.monotonic() - self.gallery_sent_at >= GALLERY_RESEND:
            pub.gallery_pending = True  # a imagem não é retida: reenvia de vez em quando
        if time.monotonic() < pub.images_after or (signature == self.last_gallery and not pub.gallery_pending):
            return
        order = sorted(
            gallery.identities,
            key=lambda i: (gallery.display_name(i).startswith('Desconhecido ('), gallery.display_name(i), i.created_at),
        )
        photos = {i.id: gallery.photo(i) for i in order}
        items: list[dict[str, Any]] = [
            {
                'id': i.id,
                'nome': gallery.display_name(i),
                'amostras': len(i.all_prototypes),
                'amostras_luz_normal': len(i.prototypes),
                'amostras_pouca_luz': len(i.night_prototypes),
                'amostras_por_angulo': {
                    'luz_normal': sides_count(i.prototypes), 'pouca_luz': sides_count(i.night_prototypes),
                },
                'amostras_por_ambiente': rooms_text(i.all_prototypes),
                'reconhecimentos': i.recognitions,
                'foto': photos[i.id] is not None,
                'nota_foto': round(i.photo_score) if photos[i.id] else None,
                'qualidade_foto': photo_label(i.photo_score) if photos[i.id] else None,
                'cadastrado_em': time.strftime('%d/%m/%Y %H:%M', time.localtime(i.created_at)),
                'ultimo_reconhecimento': (
                    f"{time.strftime('%d/%m/%Y %H:%M', time.localtime(i.last_seen))} ({i.last_room})"
                    if i.last_seen else None
                ),
            }
            for i in order
        ]
        pub.id_list([f'{"Visitante" if d["nome"].startswith("Desconhecido (") else d["nome"]} ({d["id"]})' for d in items])
        pub.people([f'{d["nome"]} ({d["id"]})' for i, d in zip(order, items) if gallery.has_name(i)])
        pub.gallery(items, gallery_panel([(gallery.display_name(i), i.id, photos[i.id]) for i in order]))
        self.last_gallery, pub.gallery_pending, self.gallery_sent_at = signature, False, time.monotonic()


def main() -> None:
    # processo 1 do contêiner: sem isto o SIGTERM é ignorado, e cada parada levava 10 s e um SIGKILL
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    app = HomeAssistantApp()
    app.guarded('abrir a página do App', app.panel.start)
    app.run()
    log('Reiniciando para aplicar as alterações')
    app.close()
    os.execv(sys.executable, sys.orig_argv)  # o mesmo processo recomeça do zero, sem depender do HA


if __name__ == '__main__':
    main()
