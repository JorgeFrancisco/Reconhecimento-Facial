"""App do Home Assistant: liga a câmera, o motor de reconhecimento e as entidades MQTT.

Publica no HA, por MQTT discovery:
- por cômodo (uma câmera cada): sensor "Quem está na <cômodo>" ("Ana", "Ana e Desconhecido",
  "Ninguém"...), contagem até ficar vazio, passagens (quem passou ou por que não foi
  reconhecido, só texto) e a lista de quem está lá (foto, nome, ID e, com o interruptor
  ligado, a malha facial ao vivo; só em memória, nunca gravada);
- em comum: oferta de cadastro de pessoa nova (nome + botão), galeria e troca de nome dos IDs;
- interruptores de liga/desliga: um por cômodo e um geral (desligado, o vídeo é fechado);
- com "Marcar rostos no vídeo" ligado, a caixa de cada rosto achado (em % da imagem), que o painel
  desenha sobre o vídeo da câmera (o App não gera vídeo nenhum).

Privacidade: nenhum vídeo ou captura é gravado. Ficam em /data só a galeria de embeddings
(vetores numéricos dos rostos) e uma foto por pessoa (a melhor já vista).
"""

from __future__ import annotations

import dataclasses
import json
import os
import time

from . import storage

os.environ.setdefault('UNIFACE_CACHE_DIR', str(storage.MODELS))  # antes de importar o uniface

from facerec.config import OPTION_KEYS, Settings, clean_name  # noqa: E402
from facerec.hub import Hub  # noqa: E402
from facerec.gallery import Gallery, GalleryStore, NewerGalleryError, PhotoStore  # noqa: E402
from facerec.log import log  # noqa: E402
from facerec.models import limit_cpu, load_detector, load_mesher, load_recognizer  # noqa: E402
from facerec.presence import NEW_PERSON  # noqa: E402
from facerec.render import Row, empty_panel, face_boxes, face_live, gallery_panel, room_panel  # noqa: E402
from facerec.vision.camera import Camera, hide_password, process_cpu_seconds, video_card_report  # noqa: E402
from facerec.engine import DETAIL_IDLE  # noqa: E402
from facerec.vision.dual import SYNC_TOLERANCE, scale_face, stretch  # noqa: E402
from facerec.vision.quality import QualityModels, photo_label  # noqa: E402

from .motion import CameraMotion  # noqa: E402
from .mqtt import Publisher, accepted_cameras  # noqa: E402
from .supervisor import migrate_options  # noqa: E402

GALLERY_RESEND = 600.0  # s entre reenvios da imagem da galeria (não é retida)
LIVE_INTERVAL = 0.5  # s entre imagens da lista com a malha ligada e alguém na imagem
IN_VIEW = 1.5  # s desde o último quadro com o rosto para contar como "na imagem agora"
# Com alguém na lista, ela é reenviada de tempos em tempos: o cartão "ao vivo" do HA só desenha
# uma imagem quando chega a seguinte, e um cartão aberto depois do último envio (painel aberto
# agora, ou cartão que aparece quando o reconhecimento é religado) ficaria em branco.
LIST_RESEND = 5.0


def load_settings() -> Settings:
    raw = json.loads((storage.DATA / 'options.json').read_text(encoding='utf-8'))
    migrated = migrate_options(OPTION_KEYS)
    return Settings.from_options({**raw, **migrated} if migrated else raw)


def open_gallery(settings: Settings) -> Gallery:
    storage.migrate_photo_folder()
    storage.import_from_share()
    store = GalleryStore(storage.GALLERY, storage.LEGACY_GALLERY, storage.INITIAL_GALLERIES)
    try:
        gallery = Gallery(store, PhotoStore(storage.PHOTOS), settings.fixed_names)
    except NewerGalleryError as e:
        log(f'App parado: {e}. Nada foi alterado na galeria')
        raise SystemExit(1) from None
    storage.remove_migrated_gallery()
    gallery.apply_fixed_names()
    if settings.delete_ids:
        gallery.delete(settings.delete_ids)
    storage.restore_samples_from_share(gallery)
    if settings.export_gallery:
        storage.export_to_share()
    return gallery


REFINE_SIZE = 320  # entrada do detector do recorte: o rosto ocupa boa parte dele


def camera_text(c) -> str:
    """Cômodo e endereços para o log, sem a senha."""
    if not c.detect_source:
        return f'{c.room} ({hide_password(c.source)})'
    return f'{c.room} (detecção: {hide_password(c.detect_source)}; reconhecimento: {hide_password(c.source)})'


class RoomRuntime:
    """Uma câmera: o vídeo, o motor dela e as entidades do cômodo."""

    def __init__(self, camera, engine, entities) -> None:
        self.camera = camera
        self.video: Camera | None = None  # aberto só com o reconhecimento do cômodo ligado
        self.detect: Camera | None = None  # stream secundário (opção detect_source), sempre aberto
        self.on = False  # reconhecimento do cômodo ligado (com dois streams o principal abre e fecha)
        self.main_size: tuple[int, int] | None = None  # altura e largura do principal (última imagem)
        self.engine, self.entities = engine, entities
        self.last_seq = 0
        self.frame, self.faces, self.faces_at = None, [], 0.0  # último quadro com detecção (para a malha)
        self.list_key: tuple | None = None  # o que a lista publicada mostra
        self.list_sent_at = 0.0


class HomeAssistantApp:
    def __init__(self) -> None:
        self.settings = s = load_settings()
        s.cameras = accepted_cameras(s.cameras)  # sem cômodos com entidades de mesmo identificador no HA
        if not s.cameras:
            log('App parado: nenhum cômodo válido na opção "cameras"')
            raise SystemExit(1)
        limit_cpu(s.threads)
        detector, recognizer = load_detector(s.detector_size), load_recognizer()
        # detector pequeno para achar o rosto no recorte do stream principal (só com dois streams)
        refiner = load_detector(REFINE_SIZE) if any(c.detect_source for c in s.cameras) else None
        self.gallery = open_gallery(s)
        self.hub = Hub(s, self.gallery, detector, recognizer, QualityModels(), storage.load_light_days(), refiner)
        self.pub = Publisher(s.cameras)
        self.rooms = [RoomRuntime(c, e, r) for c, e, r in zip(s.cameras, self.hub.engines, self.pub.rooms)]
        self.motion = CameraMotion([c.motion_entity for c in s.cameras])  # sensor de movimento das câmeras
        log(f'Câmeras: {", ".join(camera_text(c) for c in s.cameras)}')
        for line in video_card_report():
            log(f'Placa de vídeo, driver {line}')
        log(f'Limiar {s.threshold}, margem {s.margin}, aprende a partir de {s.learn_threshold} '
            f'(qualidade mínima {s.learn_min_quality})')
        self.mesher = self.draw_mesh = None  # FaceMesh só é carregado quando alguma malha é ligada
        self.last_gallery: list | None = None
        self.gallery_sent_at = 0.0

    def run(self) -> None:
        interval = 1.0 / self.settings.fps
        while True:
            start = time.time()
            self.handle_commands()
            self.hub.enroll_name = clean_name(self.pub.enroll_name)
            for room in self.rooms:
                self.sync_video(room)
            for room in self.rooms:
                if room.camera.motion_entity:  # sensor de movimento da câmera (lido em segundo plano)
                    room.engine.set_camera_motion(self.motion.moving(room.camera.motion_entity))
                self.sync_detail(room)
            for room in self.rooms:  # um quadro de cada câmera por volta
                self.process_room(room)
                for passage in room.engine.take_passages():
                    room.entities.passage(passage)
            guided = self.hub.tick()
            if guided:
                self.pub.guided_status(guided)  # andamento do cadastro guiado
            self.pub.guided_left(self.hub.guided.remaining(time.time()))  # contagem regressiva
            self.publish_enrollment()
            for room in self.rooms:
                self.publish_presence(room)
            self.publish_gallery()
            self.pub.flush_images()
            self.gallery.save()
            reported = False
            for room in self.rooms:
                report = room.engine.stats_report(time.time())
                if report and room.on:  # desligado: sem resumo de minuto zerado
                    log(report)
                    reported = True
            if reported:
                self.log_cpu()
            light_days = self.hub.take_light_days()
            if light_days is not None:  # um minuto novo na referência de luz (sobrevive ao reinício)
                storage.save_light_days(light_days)
            time.sleep(max(0.0, interval - (time.time() - start)))

    def process_room(self, room: RoomRuntime) -> None:
        """Um quadro novo da câmera, se houver: analisa e publica os quadrados do painel."""
        if not room.on:
            return
        detail, synced, size = None, True, None
        if room.detect is not None:  # dois streams: o secundário dita o ritmo, o principal dá o detalhe
            frame, seq = room.detect.read()
            if room.video is not None:
                detail = room.video.read()[0]
            if detail is not None:
                room.main_size = detail.shape[:2]
                synced = abs(room.detect.frame_time - room.video.frame_time) <= SYNC_TOLERANCE
            size = room.main_size
            if size is None:  # o principal ainda não chegou nenhuma vez: as caixas precisam da escala dele
                return
        else:
            frame, seq = room.video.read()
        if frame is None or seq == room.last_seq:
            return
        room.last_seq = seq
        result = room.engine.process(frame, detail=detail, detail_synced=synced, detail_size=size)
        if result.detected:
            room.frame, room.faces = self.live_faces(room, frame, detail, synced, size, result.faces)
            room.faces_at = time.time()
            if room.entities.marks_on:  # quadrados no vídeo do painel: as caixas desta detecção
                height, width = size if size is not None else frame.shape[:2]
                room.entities.marks(face_boxes(result.marks, width, height))

    @staticmethod
    def live_faces(room: RoomRuntime, frame, detail, synced: bool, size, faces: list) -> tuple:
        """Imagem e rostos para a lista e a malha, sempre do mesmo momento.

        Com o principal em sincronia, o detalhe dele. Atrasado ou fechado, o secundário (na
        proporção do principal), que está em dia com o quadrado: um pouco menos de detalhe, mas a
        malha não fica para trás nem some (antes ela esperava o principal e sumia nos atrasos).
        """
        if room.detect is None:
            return frame, faces
        if detail is not None and synced:
            return detail, faces
        height, width = size
        small = stretch(frame, width / height)
        sx, sy = small.shape[1] / width, small.shape[0] / height
        return small, [dataclasses.replace(v, face=scale_face(v.face, sx, sy)) for v in faces]

    def videos(self, room: RoomRuntime) -> list[tuple[str, Camera]]:
        """Os streams abertos do cômodo, com o nome para o log."""
        found = [(room.camera.room, room.video)] if room.video is not None else []
        if room.detect is not None:
            found.append((f'{room.camera.room} secundário', room.detect))
        return found

    def log_cpu(self) -> None:
        """CPU do último minuto, em % de um núcleo: o App (Python) e o ffmpeg de cada câmera."""
        spent, now = process_cpu_seconds(), time.time()
        mark, self._cpu_mark = getattr(self, '_cpu_mark', None), (spent, now)
        parts = []
        if spent is not None and mark is not None and mark[0] is not None:
            parts.append(f'App {100 * (spent - mark[0]) / (now - mark[1]):.0f}%')
        for room in self.rooms:
            for name, video in self.videos(room):
                cpu = video.ffmpeg_cpu()
                if cpu is not None:
                    parts.append(f'ffmpeg {name} {cpu:.0f}%')
        if parts:
            log(f'[CPU 1 min, % de um núcleo] {", ".join(parts)}')
        delays = []
        for room in self.rooms:
            for name, video in self.videos(room):
                delay = video.take_delay()
                if delay is not None:
                    delays.append(f'{name} médio {delay[0]:.1f} s, máximo {delay[1]:.1f} s')
        if delays:
            log(f'[Atraso do vídeo 1 min] {"; ".join(delays)}')

    def sync_video(self, room: RoomRuntime) -> None:
        """Abre ou fecha o vídeo do cômodo conforme os interruptores (geral e do cômodo).

        Desligado, o stream é fechado (o go2rtc também para de converter o vídeo) e quem estava
        no cômodo sai na hora: o sensor passa a "Desligado", não "Ninguém".
        """
        active = self.pub.room_active(room.entities)
        fps = self.settings.fps + 1  # um quadro a mais por segundo do que o App analisa: sempre há um novo
        if active and not room.on:
            log(f'Reconhecimento {room.camera.of_room}: abrindo o vídeo')
            room.on, room.last_seq = True, 0
            if room.camera.detect_source:
                room.detect = Camera(room.camera.detect_source, max_fps=fps)
            else:
                room.video = Camera(room.camera.source, max_fps=fps)
        elif not active and room.on:
            log(f'Reconhecimento {room.camera.of_room}: vídeo fechado')
            room.on = False
            for video in (room.video, room.detect):
                if video is not None:
                    video.stop()
            room.video = room.detect = None
            room.engine.pause()
            room.frame, room.faces, room.faces_at = None, [], 0.0
            room.entities.marks([])  # sem vídeo, sem quadrados
            room.entities.photos_pending = True

    def sync_detail(self, room: RoomRuntime) -> None:
        """Com dois streams: abre o principal com movimento, rosto ou alguém no cômodo, e fecha
        depois de DETAIL_IDLE s sem nada disso (o secundário continua vendo tudo)."""
        if not room.on or room.detect is None:
            return
        wanted = room.engine.wants_detail()
        if wanted and room.video is None:
            log(f'Reconhecimento {room.camera.of_room}: abrindo o stream principal')
            room.video = Camera(room.camera.source, max_fps=self.settings.fps + 1)
        elif not wanted and room.video is not None:
            log(f'Reconhecimento {room.camera.of_room}: stream principal fechado '
                f'({DETAIL_IDLE / 60:.0f} min sem movimento e ninguém no cômodo)')
            room.video.stop()
            room.video = None

    # ---------------------------------------------------------- comandos ---
    def handle_commands(self) -> None:
        pub = self.pub
        if pub.enroll_requested:  # botão "Cadastrar pessoa"
            pub.enroll_requested = False
            if self.hub.enroll(pub.enroll_name):
                pub.clear_enroll_name()
        if pub.rename_requested:  # botão "Renomear ID"
            pub.rename_requested = False
            pub.edit_status(self.hub.rename(pub.selected_id(), pub.edit_name))
        if pub.guided_requested:  # botão "Juntar amostras do ID"
            pub.guided_requested = False
            self.hub.guided.set_duration(pub.guided_seconds)
            pub.guided_status(self.hub.start_guided(pub.selected_id(), room=pub.guided_room))
        if pub.guided_cancel_requested:  # botão "Cancelar e descartar"
            pub.guided_cancel_requested = False
            pub.guided_status(self.hub.cancel_guided())
        if pub.guided_stop_requested:  # botão "Parar e guardar"
            pub.guided_stop_requested = False
            pub.guided_status(self.hub.stop_guided())

    # ---------------------------------------------------------- publicar ---
    def publish_enrollment(self) -> None:
        enrollment = self.hub.enrollment
        for jpeg in enrollment.take_photos():
            # sem foto: oferta aberta (completar cadastro fraco) ainda sem foto boa, ou oferta encerrada
            self.pub.candidate_photo(jpeg or empty_panel('Ainda sem foto boa' if enrollment.active else 'Nenhuma pessoa nova'))
        self.pub.new_person(enrollment.active)
        self.pub.enroll_status(enrollment.status)

    def publish_presence(self, room: RoomRuntime) -> None:
        gallery, engine, entities = self.gallery, room.engine, room.entities
        presence = engine.presence.update(time.time())
        entities.countdown(presence.countdown)
        people = tuple(presence.known) + tuple(presence.unknown)
        self.publish_list(room, presence)
        off = not room.on
        stream = room.detect if room.detect is not None else room.video  # o que fica sempre aberto
        connected = not off and stream is not None and stream.connected
        if off or engine.light:
            entities.light('Desligado' if off else engine.light)
        entities.state(
            'Desligado' if off else presence.text if connected or people else 'Sem câmera',
            {
                'reconhecimento_ligado': not off,
                'pessoas': presence.known,
                'desconhecidos': [n[len('Desconhecido (') : -1] for n in presence.unknown],
                'pessoas_na_galeria': sorted({gallery.display_name(i) for i in gallery.identities}),
                'camera_conectada': connected,
            },
        )

    def publish_list(self, room: RoomRuntime, presence) -> None:
        """Lista de quem está no cômodo: foto, nome, ID e, com a malha ligada, o rosto ao vivo."""
        gallery, engine, entities = self.gallery, room.engine, room.entities
        now, mesh_on = time.time(), entities.mesh_on
        if now < self.pub.images_after:
            return
        faces = room.faces if now - room.faces_at < IN_VIEW else []
        by_person: dict[str, object] = {}  # nome da presença -> rosto na imagem
        loose = []  # rostos ainda sem nome (incerto, desconhecido)
        for view in faces:
            identity = gallery.get(view.identity_id) if view.known and view.identity_id else None
            if identity is not None:
                by_person.setdefault(gallery.display_name(identity), view)
            elif view.title == 'Pessoa nova':
                by_person.setdefault(NEW_PERSON, view)
            else:
                loose.append(view)

        rows = []
        for name in presence.known + presence.unknown:
            view = by_person.get(name)
            seen = engine.presence.seen.get(name, 0.0)
            # a situação só aparece com a malha: desligada, a linha fica com foto, nome e ID
            status = ('na imagem agora' if view is not None or now - seen < IN_VIEW else 'fora de vista') if mesh_on else ''
            if name == NEW_PERSON:
                if not self.hub.enrollment.active:
                    # ainda sem foto boa: só juntando amostras em silêncio, não entra na lista (entrava
                    # e saía como "sem foto, fora de vista"); com a malha, o rosto aparece como os outros
                    if view is not None:
                        loose.append(view)
                    continue
                candidate = self.hub.enrollment.candidate  # oferta aberta: o campo do nome está no painel
                row = Row('Pessoa nova', 'digite o nome abaixo para cadastrar',
                          candidate.photo if candidate else None, status, known=False)
            else:
                identity = gallery.by_name(name)
                visitor = name.startswith('Desconhecido (')
                row = Row('Visitante' if visitor else name, identity.id if identity else '',
                          gallery.best_photo(name), status, known=not visitor)
            rows.append((row, view))
        if mesh_on:  # rostos na imagem que ainda não têm nome também aparecem, com o recorte ao vivo
            rows += [(Row(v.title, v.detail, None, 'na imagem agora', known=False), v) for v in loose]

        live = mesh_on and any(view is not None for _, view in rows)
        off = not room.on
        key = (
            tuple((r.name, r.ident, r.status) for r, _ in rows), mesh_on, entities.photo_on, off,
            engine.photos_version, self.hub.enrollment.photos_version,
        )
        due = (live and now - room.list_sent_at >= LIVE_INTERVAL) or (rows and now - room.list_sent_at >= LIST_RESEND)
        if key == room.list_key and not entities.photos_pending and not due:
            return
        if live:
            if self.mesher is None:
                self.mesher, self.draw_mesh = load_mesher()  # FaceMesh só é carregado com a malha ligada
            for row, view in rows:
                if view is not None:
                    row.live = face_live(room.frame, view.face, self.mesher, self.draw_mesh)
                    x1, y1, x2, y2 = view.face.bbox[:4]
                    row.extra = f'semelhanca {view.sim:.2f}, rosto {int(max(x2 - x1, y2 - y1))} px'
        if off:
            empty = 'Reconhecimento desligado'
        elif mesh_on:
            empty = 'Nenhum rosto na imagem'
        elif presence.known or presence.unknown:
            empty = 'Ninguem reconhecido'  # só a pessoa nova sem foto: o sensor diz "Desconhecido"
        else:
            empty = f'{engine.camera.room} {engine.camera.empty}'
        entities.photos(room_panel([r for r, _ in rows], mesh_on, empty, entities.photo_on))
        room.list_key, room.list_sent_at, entities.photos_pending = key, now, False

    def publish_gallery(self) -> None:
        """Aba de gerenciamento: lista de todos os cadastrados e a grade com as fotos deles."""
        pub, gallery = self.pub, self.gallery
        signature = [
            (i.id, gallery.display_name(i), i.samples_text(), round(i.photo_score), i.last_room,
             int(i.last_seen // 60) if i.last_seen else None)  # muda a cada minuto, não a cada quadro
            for i in gallery.identities
        ]
        if time.time() - self.gallery_sent_at >= GALLERY_RESEND:
            pub.gallery_pending = True  # a imagem não é retida: reenvia de vez em quando
        if time.time() < pub.images_after or (signature == self.last_gallery and not pub.gallery_pending):
            return
        order = sorted(
            gallery.identities,
            key=lambda i: (gallery.display_name(i).startswith('Desconhecido ('), gallery.display_name(i), i.created_at),
        )
        photos = {i.id: gallery.photo(i) for i in order}
        items = [
            {
                'id': i.id,
                'nome': gallery.display_name(i),
                'amostras': len(i.all_prototypes),
                'amostras_luz_normal': len(i.prototypes),
                'amostras_pouca_luz': len(i.night_prototypes),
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
        pub.gallery(items, gallery_panel([(gallery.display_name(i), i.id, photos[i.id]) for i in order]))
        self.last_gallery, pub.gallery_pending, self.gallery_sent_at = signature, False, time.time()


if __name__ == '__main__':
    HomeAssistantApp().run()
