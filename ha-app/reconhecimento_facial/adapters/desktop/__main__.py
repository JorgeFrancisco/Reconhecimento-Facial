"""Programa do computador: o mesmo motor do App do HA, com uma janela no lugar do MQTT.

Mostra lado a lado o vídeo, o rosto principal, a malha facial e um painel com o nome de cada
rosto, quem está no ambiente e a situação do cadastro. Serve para testar e otimizar no notebook
o mesmo processamento do HA: os vídeos do ambiente (um ou dois streams), o ritmo de detecção e o
resumo de minuto vêm do mesmo código (facerec.room), e com <data>/options.json (as opções do
App do HA) os ajustes também são os mesmos.

Teclas: q/ESC sair | v vídeo com retângulo nos rostos | 1 rosto | 2 malha | m modo da malha | c escolhe a câmera
        n dá nome: cadastra a pessoa nova ou renomeia o rosto reconhecido (Enter salva, Esc cancela)
        g liga e desliga a placa de vídeo nos modelos de rosto (--device escolhe qual)
        3 olhar | 4 estado do rosto | 5 Landmark106 | 6 PIPNet | 7 emoção | 8 idade | 9 FairFace
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from facerec.config import CameraConfig, Settings
from facerec.hub import Hub
from facerec.gallery import Gallery, GalleryRefused, PeopleStore
from facerec.device import CPU, NAMES, Devices
from facerec.liveness import Liveness
from facerec.log import log
from facerec.models import DETECTORS, REFINE_SIZE, WIDE, limit_cpu, load_detector, load_mesher, load_recognizer, recognizer_model
from facerec.render import LIVE_CROP, square_crop
from facerec.room import MinuteReport, RoomVideo
from facerec.suspect_watch import SuspectWatch
from facerec.vision.dual import iou, stretch
from facerec.vision.quality import QualityModels

from . import overlay
from .lab import LAB_KEYS, Lab
from .sources import Source, WebcamFinder, choices, find_source, last_source, network_sources, save_last_source

WINDOW = 'Reconhecimento Facial'
ESC = 27
PANEL_KEYS = {'v': 'show_video', 'b': 'show_covered', '1': 'show_face', '2': 'show_mesh'}  # tecla -> o que liga e desliga
DEFAULT_DATA = Path(__file__).resolve().parents[4] / 'data'  # pasta data/ na raiz do repositório
MESSAGE_SECONDS = 6.0
NOTEBOOK_FPS = 15.0  # modo notebook: analisa toda imagem da câmera (as iM4 mandam 15 por segundo)
# modos da tecla "r": nome, explicação e os ajustes de ritmo que mudam (None = os do HA)
MODES: list[tuple[str, str, dict[str, float] | None]] = [
    ('HA', 'mesmo ritmo e ajustes do App no HA (padrão)', None),
    ('notebook', 'analisa toda imagem, sem economia (vídeo mais fluido)',
     {'fps': NOTEBOOK_FPS, 'idle_interval': 0.0, 'quiet_interval': 0.0, 'steady_interval': 0.0}),
]
SNAPSHOT_STEPS = 15  # análises antes de salvar a imagem do --snapshot


class EventLog:
    """Registra o rosto principal em <data>/eventos.csv (no máximo 1 linha/s), sem gravar imagens.

    Separado por ";" e escrito pelo módulo csv: campo com ";", aspas ou quebra de linha (ex.: um
    nome) sai entre aspas, e a linha continua com as mesmas colunas.
    """

    HEADER = ['horario', 'status', 'detalhe', 'similaridade', 'confianca', 'rosto_px']

    def __init__(self, base: Path, interval: float = 1.0) -> None:
        base.mkdir(parents=True, exist_ok=True)
        self.csv = base / 'eventos.csv'
        if not self.csv.exists():
            self._write(self.HEADER)
        self.interval, self.last = interval, float('-inf')

    def _write(self, row: list[str]) -> None:
        with self.csv.open('a', encoding='utf-8', newline='') as f:
            csv.writer(f, delimiter=';', lineterminator='\n').writerow(row)

    def log(self, view) -> None:
        tick = time.monotonic()  # com o relógio do sistema, ele voltar 1 h deixaria 1 h sem registro
        if tick - self.last < self.interval:
            return
        self.last = tick
        x1, y1, x2, y2 = (int(v) for v in view.face.bbox[:4])
        row = [time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(time.time())), view.title, view.detail,
               f'{view.sim:.3f}', f'{view.face.confidence:.2f}', str(max(x2 - x1, y2 - y1))]
        self._write(row)


def parse_args() -> argparse.Namespace:
    d = Settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--source', help='webcam (0), rtsp://... ou arquivo de vídeo (padrão: a última escolhida '
                    'com a tecla "c", ou a webcam 0)')
    ap.add_argument('--camera', metavar='NOME', help='câmera de <data>/cameras.txt pelo nome (com o secundário dela)')
    ap.add_argument('--detect-source', help='stream secundário (como a opção detect_source do App do HA); '
                    'com uma câmera de cameras.txt, é usado o secundário indicado no arquivo')
    ap.add_argument('--data', type=Path, default=DEFAULT_DATA, help='pasta da galeria e das fotos (padrão: data/)')
    ap.add_argument('--det-size', type=int, help='entrada do detector em px (padrão 320 na webcam, 640 no resto)')
    ap.add_argument('--threshold', type=float, help=f'semelhança mínima para dar o nome (padrão {d.threshold})')
    ap.add_argument('--margin', type=float, help=f'margem sobre a segunda pessoa mais parecida (padrão {d.margin})')
    ap.add_argument('--learn-threshold', type=float, help=f'semelhança mínima para aprender (padrão {d.learn_threshold})')
    ap.add_argument('--detector', choices=DETECTORS, help=f'modelo que procura rostos (padrão {d.detector}, como no HA)')
    ap.add_argument('--threads', type=int, help=f'núcleos de CPU por modelo (padrão {d.threads}, como no HA)')
    ap.add_argument('--device', choices=NAMES, default=CPU, help='onde rodam os modelos que procuram e reconhecem rostos: '
                    'cpu (padrão), gpu (placa Intel), nvidia ou npu. A tecla g alterna com o processador')
    ap.add_argument('--face', action='store_true', help='abre com o painel do rosto ligado (tecla 1)')
    ap.add_argument('--mesh', action='store_true', help='abre com a malha ligada (tecla 2)')
    ap.add_argument('--notebook', action='store_true', help='abre no modo notebook (tecla r): analisa toda imagem')
    ap.add_argument('--video', action='store_true', help='abre com o vídeo ligado (tecla v)')
    ap.add_argument('--covered', action='store_true',
                    help='calcula e mostra o aviso de rosto coberto (~20 ms por análise, que o HA não gasta)')
    ap.add_argument('--confirm', action='store_true', help='testa a pessoa confirmada (rosto de frente, vários quadros, '
                    'prova de vida): o resultado e os motivos de recusa saem no log; o HA ainda não usa')
    ap.add_argument('--no-events', action='store_true', help='não registra o eventos.csv')
    for key, option, label in LAB_KEYS:
        ap.add_argument(f'--{option}', action='store_true', help=f'liga o extra "{label}" (tecla {key})')
    ap.add_argument('--rename', nargs=2, metavar=('ID', 'NOME'), help='troca o nome de um ID e sai')
    ap.add_argument('--suspects', action='store_true', help='mostra as amostras que podem ser de outra pessoa, com o '
                    'motivo, e sai (não altera a galeria)')
    ap.add_argument('--restore', metavar='AMOSTRA', help='devolve ao cadastro uma amostra suspensa (o código que aparece em '
                    '--suspects) e sai')
    ap.add_argument('--different', nargs=2, metavar='ID', help='confirma que dois IDs parecidos são pessoas diferentes e sai')
    ap.add_argument('--undo-different', nargs=2, metavar='ID', help='desfaz a confirmação de --different e sai')
    ap.add_argument('--delete', nargs='+', metavar='ID', help='apaga IDs (amostras e foto) e sai')
    ap.add_argument('--snapshot', type=Path, help='processa alguns quadros, salva a imagem da janela e sai (teste)')
    return ap.parse_args()


def load_settings(args, source: Source) -> Settings:
    """Os ajustes do App do HA (<data>/options.json, sem as câmeras), se houver; senão os padrões.

    As opções da linha de comando valem por cima. O ritmo de detecção é o mesmo do HA.
    """
    path = args.data / 'options.json'
    raw = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    settings = Settings.from_options({k: v for k, v in raw.items() if k != 'cameras'})
    for name, value in (('threshold', args.threshold), ('margin', args.margin),
                        ('learn_threshold', args.learn_threshold), ('threads', args.threads), ('detector', args.detector)):
        if value is not None:
            setattr(settings, name, value)
    settings.detector_size = args.det_size or (320 if source.is_webcam else settings.detector_size)
    settings.confirm_people = settings.confirm_age = args.confirm
    settings.cameras = [camera_config(source)]
    return settings


def camera_config(source: Source) -> CameraConfig:
    return CameraConfig('Computador', source.source, detect_source=source.detect_source)


def load_detectors(settings: Settings, source: Source, cache: dict) -> tuple:
    """Detector do quadro (retangular nas câmeras de rede, como no HA) e o do recorte (com dois streams)."""
    aspect = 1.0 if source.is_webcam else WIDE
    key = (settings.detector_size, aspect)
    if key not in cache:
        cache[key] = load_detector(*key, settings.detector)
    if source.detect_source and 'refiner' not in cache:
        cache['refiner'] = load_detector(REFINE_SIZE, model=settings.detector)
    return cache[key], cache.get('refiner') if source.detect_source else None


def samples_command(args: argparse.Namespace, gallery: Gallery) -> bool:
    """Opções que só consultam ou corrigem as amostras e saem. Devolve se era uma delas."""
    if args.restore:
        done = gallery.restore_suspended([s for s in gallery.quarantine.samples if s.code == args.restore])
        print(SuspectWatch(gallery).note_restored(done) if done else f'Amostra {args.restore} não restaurada: não está suspensa, ou o disco está cheio')
        return True
    if args.different or args.undo_different:
        one, other = (gallery.get(i) for i in args.different or args.undo_different)
        if one is None or other is None or one is other or not (gallery.has_name(one) and gallery.has_name(other)):
            raise SystemExit('Informe dois IDs diferentes, os dois com nome')
        print(SuspectWatch(gallery).set_different((one.id, other.id), bool(args.different)))
        return True
    if args.suspects:
        watch = SuspectWatch(gallery)
        watch.check_now()
        print(watch.text())
        return True
    return False


def main() -> None:
    args = parse_args()
    source = find_source(args.data, args.source or last_source(args.data) or '0')
    if args.camera:
        found = [s for s in network_sources(args.data) if s.name.lower() == args.camera.lower()]
        if not found:
            raise SystemExit(f'Câmera "{args.camera}" não está em {args.data / "cameras.txt"}')
        source = found[0]
    if args.detect_source:
        source = Source(source.name, source.source, args.detect_source)
    settings = load_settings(args, source)
    limit_cpu(settings.threads)
    store = PeopleStore(args.data / 'gallery.json', model=recognizer_model())
    try:
        gallery = Gallery(store, store.photos, settings.fixed_names)
    except GalleryRefused as e:
        raise SystemExit(f'Programa parado: {e}. Nada foi alterado na galeria') from None
    if samples_command(args, gallery):
        return
    cache: dict = {}
    detector, refiner = load_detectors(settings, source, cache)
    hub = Hub(settings, gallery, detector, load_recognizer(), QualityModels(), Liveness(), refiner=refiner)
    if args.rename:
        print(hub.rename(*args.rename))
        return
    if args.delete:
        gallery.delete(args.delete)
        return
    app = DesktopApp(args, settings, hub, cache, source)
    if args.notebook:
        app.set_mode(1)
    app.run()


@dataclass
class _Screen:
    """O que a janela mostra de uma câmera, de uma análise até a seguinte."""

    room: RoomVideo
    canvas: np.ndarray | None = None  # None: ainda sem imagem
    live: list = field(default_factory=list)  # rostos na imagem agora
    marks: list = field(default_factory=list)  # quadrados da última detecção, e o que se sabe de cada rosto
    mark_views: list = field(default_factory=list)
    size: tuple[int, int] | None = None  # altura e largura das coordenadas dos rostos


class DesktopApp:
    def __init__(self, args, settings: Settings, hub: Hub, detectors: dict, source: Source) -> None:
        self.args, self.settings, self.hub = args, settings, hub
        self.engine = hub.engines[0]  # uma câmera só no computador
        self.source = source
        self.det_size = Settings().detector_size if source.is_webcam else settings.detector_size
        self.room = RoomVideo(settings.cameras[0], self.engine, settings.fps, mirror=source.is_webcam)
        self.room.open()
        self.report = MinuteReport()
        self.detectors = detectors  # tamanho de entrada -> detector (webcam 320, câmera de rede 640)
        self.message, self.message_until = '', 0.0
        self.devices = Devices(args.device)
        if args.device != CPU:
            self.change_device(args.device)
        self.finder = WebcamFinder()  # webcams para a tecla "c" (procura numa thread)
        self.finder.search(int(self.source.source) if self.source.is_webcam else None)
        self.picker: list[Source] | None = None  # lista aberta pela tecla "c"
        self.mode, self.mode_picker = 0, False  # modo da tecla "r" (0 = HA)
        self.ha_pace = {k: getattr(settings, k) for k in MODES[1][2] or {}}  # ritmo do HA, para voltar
        self.lab = Lab({option: getattr(args, option) for _, option, _ in LAB_KEYS})
        self.lab.set_mirrored(self.source.is_webcam)  # a webcam é mostrada espelhada
        # tudo desligado ao abrir (só o painel de informações): liga pelas teclas o que quiser ver
        self.show_face, self.show_mesh = args.face, args.mesh
        self.show_video = args.video  # vídeo inteiro com retângulo e nome em cada rosto
        # aviso de rosto coberto (tecla b): desligado por padrão, porque o modelo custa ~20 ms por
        # análise que o HA não gasta, e de lado ele confunde o rosto com coberto
        self.show_covered = args.covered
        self.mesh_mode = 0
        self.mesher: Any = None
        self.draw_mesh: Any = None
        self.events = None if args.no_events or args.snapshot else EventLog(args.data)
        self.typing: dict | None = None  # {'prompt', 'text', 'action', 'id'} enquanto digita um nome
        self.roi_smooth: np.ndarray | None = None
        self.fps, self.proc_ms = 0.0, 0.0
        self.steps, self.last_step = 0, time.perf_counter()  # análises feitas e a hora da última
        self.keys = (overlay.BASE_KEYS + [('b', 'coberto', 'covered')] + [(k, label, option) for k, option, label in LAB_KEYS]
                     + [('c', 'câmera', None), ('r', 'ritmo', None), ('g', 'placa', None)] + overlay.ACTION_KEYS)

    def models(self) -> list:
        """Os modelos que rodam o tempo todo: procurar (um por tamanho de entrada) e reconhecer rostos."""
        return [*self.detectors.values(), self.engine.recognizer]

    def change_device(self, choice: str | None = None) -> None:
        text = self.devices.toggle(self.models()) if choice is None else self.devices.choose(choice, self.models())
        log(text)
        self.say(text)

    def say(self, msg: str) -> None:
        self.message, self.message_until = msg, time.time() + MESSAGE_SECONDS

    def run(self) -> None:
        """O mesmo laço do App do HA: no ritmo da opção fps, um quadro novo por volta.

        Entre uma volta e outra, só o painel de vídeo é atualizado, no ritmo da câmera (como o
        vídeo do card no HA, que não depende do App), com os quadrados da última detecção.
        """
        screen, next_step = _Screen(self.room), 0.0
        while True:
            if screen.room is not self.room:  # trocou de câmera ou de ritmo: espera a imagem nova
                screen = _Screen(self.room)
            if MODES[self.mode][2] is not None:  # modo notebook: analisa assim que chega imagem nova
                self.room.wait(0.05)
            elif time.monotonic() < next_step:  # modo HA, entre as voltas: só o vídeo
                self.refresh_video(screen)
                if not self.show(screen, 15):
                    break
                continue
            next_step = time.monotonic() + 1.0 / self.settings.fps
            self.analyse(screen)
            if self.args.snapshot and self.steps >= SNAPSHOT_STEPS:
                self.save_snapshot(screen)
                break
            if not self.show(screen, 1):
                break
            self.engine.gallery.save()
        self.engine.gallery.save(force=True)
        self.engine.gallery.store.save_activity(self.engine.gallery.activity())
        self.engine.gallery.store.tick(now=True)
        self.room.close()
        cv2.destroyAllWindows()

    def analyse(self, screen: _Screen) -> None:
        """Uma volta do laço do App: analisa a imagem nova, se houver, e redesenha a janela."""
        room, hub = self.room, self.hub
        room.sync_detail()  # abre ou fecha o principal (dois streams)
        t0 = time.perf_counter()
        step = room.step()
        hub.tick()
        name = hub.suggested_name(hub.enroll_name)
        if name is not None:  # nome de quem a pessoa nova se parece (ou a sugestão saindo)
            hub.enroll_name = name
        self.report.run([room])  # resumo de minuto, igual ao do HA
        if step is None:
            return
        result, screen.size = step
        if result.detected:
            screen.marks, screen.mark_views = result.marks, result.faces
        now = time.perf_counter()
        self.proc_ms = 0.9 * self.proc_ms + 0.1 * (now - t0) * 1000
        self.fps = 0.9 * self.fps + 0.1 / max(now - self.last_step, 1e-6)
        self.steps, self.last_step = self.steps + 1, now
        screen.live = room.faces_in_view(time.monotonic())
        video = self.video_frame(screen.size)
        frame = room.frame if room.frame is not None else video
        if frame is None:  # o vídeo fechou no meio da análise: fica a tela anterior
            return
        screen.canvas = self.draw(frame, screen.live, video, screen.marks, screen.mark_views, screen.size)

    def refresh_video(self, screen: _Screen) -> None:
        """Entre duas análises: só o painel de vídeo, com os quadrados da última detecção."""
        if screen.canvas is None or not self.show_video:
            return
        video = self.video_frame(screen.size)
        if video is None:
            return
        panel = self.video_panel(video, screen.marks, screen.mark_views, screen.size)
        if panel.shape[1] <= screen.canvas.shape[1]:
            screen.canvas[:, :panel.shape[1]] = panel

    def show(self, screen: _Screen, wait_ms: int) -> bool:
        """Mostra a janela e trata a tecla; devolve False para sair (tecla ou janela fechada)."""
        if not self.args.snapshot:
            cv2.imshow(WINDOW, self.draw_picker(screen.canvas if screen.canvas is not None else self.waiting()))
        if not self.handle_key(cv2.waitKey(wait_ms) & 0xFF, screen.live):
            return False
        return bool(self.args.snapshot) or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) >= 1

    def save_snapshot(self, screen: _Screen) -> None:
        path = self.args.snapshot
        if screen.canvas is None:
            print('snapshot não salvo: a câmera não mandou nenhuma imagem')
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(path), screen.canvas)
        print(f'snapshot salvo em {path} | rostos: {[v.title for v in screen.mark_views]}')

    def waiting(self) -> np.ndarray:
        """Ainda sem imagem: a situação da câmera."""
        canvas = np.full((overlay.PANEL, overlay.PANEL * 2, 3), 18, np.uint8)
        pacing = self.room.pacing
        status = pacing.status if pacing is not None else 'Câmera fechada'
        overlay.put_text(canvas, status, (20, overlay.PANEL // 2), 0.7, (0, 200, 255))
        overlay.put_text(canvas, 'c: escolher outra câmera', (20, overlay.PANEL // 2 + 40), 0.6, (170, 170, 170))
        return canvas

    def video_panel(self, video: np.ndarray, marks: list, mark_views: list, size) -> np.ndarray:
        """O vídeo com o quadrado do painel do HA em cada rosto, e o nome do rosto reconhecido."""
        boxes = []
        sx, sy = video.shape[1] / size[1], video.shape[0] / size[0]
        for face in marks:
            bbox = [float(face.bbox[0]) * sx, float(face.bbox[1]) * sy,
                    float(face.bbox[2]) * sx, float(face.bbox[3]) * sy]
            view = max(mark_views, key=lambda v: iou(v.face.bbox, face.bbox), default=None)
            if view is not None and iou(view.face.bbox, face.bbox) > 0.3:
                boxes.append((bbox, view.title, view.known))
            else:
                boxes.append((bbox, '', False))
        panel = overlay.video_panel(video, boxes)
        overlay.title(panel, 'Vídeo')
        return panel

    def video_frame(self, size) -> np.ndarray | None:
        """A imagem do stream que dita o ritmo (o vídeo do painel), na proporção do principal."""
        pacing = self.room.pacing
        frame = pacing.read()[0] if pacing is not None else None
        if not isinstance(frame, np.ndarray):  # sem imagem (só o principal vem no formato compacto, e ele não dita o ritmo)
            return None
        if self.room.mirror and self.room.detect is None:
            return cv2.flip(frame, 1)
        if self.room.detect is not None and size is not None:
            return stretch(frame, size[1] / size[0])
        return frame

    # ------------------------------------------------------------- tela ---
    def draw(self, frame: np.ndarray, views: list, video, marks: list, mark_views: list, size) -> np.ndarray:
        P = overlay.PANEL
        main = max(views, key=lambda v: (v.face.bbox[2] - v.face.bbox[0]) * (v.face.bbox[3] - v.face.bbox[1]), default=None)
        face_panel = mesh_panel = None
        lab_lines: list[str] = []
        covered = None  # probabilidade de rosto coberto do rosto principal (só informação na tela)
        if main is None:
            self.roi_smooth = None
            face_panel = overlay.whole_frame(frame, 'Nenhum rosto detectado') if self.show_face else None
            mesh_panel = np.zeros((P, P, 3), np.uint8) if self.show_mesh else None
        else:
            if self.events:
                self.events.log(main)
            roi = np.array(square_crop(main.face.bbox, frame.shape, LIVE_CROP), np.float64)
            # média móvel: evita que o zoom do recorte trema a cada quadro
            self.roi_smooth = roi if self.roi_smooth is None else 0.75 * self.roi_smooth + 0.25 * roi
            x0, y0, side = (int(round(v)) for v in self.roi_smooth)
            scale = P / side
            # rosto coberto (máscara, mão na boca): só aviso na tela, não muda o reconhecimento
            if self.show_covered:
                covered = self.engine.quality.covered(frame, main.face)
            if self.show_face:
                face_panel = cv2.resize(frame[y0 : y0 + side, x0 : x0 + side], (P, P))
                color = overlay.name_color(main.title) if main.known else (150, 150, 150)
                cv2.rectangle(face_panel, (0, 0), (P - 1, P - 1), color, 3)
                overlay.covered_bar(face_panel, covered)
            mesh_points = None
            if self.show_mesh:
                mesh_panel = np.zeros((P, P, 3), np.uint8)
                if self.mesher is None:
                    self.mesher, self.draw_mesh = load_mesher()
                mesh_points = self.mesher.predict(frame, [main.face])[0].landmarks[:, :2]
                self.draw_mesh(mesh_panel, (mesh_points - [x0, y0]) * scale,
                               mode=overlay.MESH_MODES[self.mesh_mode], point_radius=1)
            panels = [p for p in (face_panel, mesh_panel) if p is not None]
            lab_lines = self.lab.run(frame, main.face, panels, x0, y0, scale, mesh_points)

        perf = f'{self.fps:.1f}/s {MODES[self.mode][0]} | {self.proc_ms:.0f} ms'  # análises por segundo, modo e processamento
        panels = []
        if self.show_video and video is not None:
            panels.append(self.video_panel(video, marks, mark_views, size))
        if face_panel is not None:
            overlay.title(face_panel, f'Rosto   {perf}')
            panels.append(face_panel)
        if mesh_panel is not None:
            overlay.title(mesh_panel, f'Malha facial ({overlay.MESH_MODES[self.mesh_mode]})')
            panels.append(mesh_panel)
        engine, hub = self.engine, self.hub
        presence = self.room.presence_state()
        message = self.message if time.time() < self.message_until else ''
        active = {'video': self.show_video, 'face': self.show_face, 'mesh': self.show_mesh,
                  'covered': self.show_covered, **self.lab.enabled}
        panels.append(overlay.info_panel(
            '' if self.show_face else f'   {perf}', views, presence, hub.enrollment.status,
            len(engine.gallery.identities), self.typing, message, lab_lines, self.keys, active, covered,
        ))
        return np.hstack(panels)

    def draw_picker(self, canvas: np.ndarray) -> np.ndarray:
        """Lista de câmeras da tecla "c" (ou de modos, da tecla "r") por cima da janela."""
        if self.mode_picker:
            lines = ['Escolha o modo (número) | Esc fecha']
            for i, (name, about, _) in enumerate(MODES, 1):
                atual = '  (atual)' if i - 1 == self.mode else ''
                lines.append(f'{i}  {name}: {about}{atual}')
            return self.menu(canvas, lines)
        if self.picker is None:
            return canvas
        self.picker = choices(self.finder, self.args.data, self.source.source)[:9]
        lines = ['Escolha a câmera (número) | Esc fecha']
        for i, src in enumerate(self.picker, 1):
            atual = '  (atual)' if src.source == self.source.source else ''
            lines.append(f'{i}  {src.name}{atual}')
        if self.finder.searching:
            lines.append('procurando webcams…')
        if not any(not s.is_webcam for s in self.picker):
            lines.append(f'câmeras de rede: {self.args.data / "cameras.txt"}')
        return self.menu(canvas, lines)

    def menu(self, canvas: np.ndarray, lines: list[str]) -> np.ndarray:
        out = canvas.copy()
        h = 40 + 34 * len(lines)
        w = min(out.shape[1] - 40, 760)
        box = out[20 : 20 + h, 20 : 20 + w]
        box[:] = (box * 0.25).astype(np.uint8)
        for n, text in enumerate(lines):
            color = (0, 200, 255) if n == 0 else (230, 230, 230)
            overlay.put_text(box, text[:72], (16, 34 + 34 * n), 0.62, color)
        return out

    def switch_camera(self, src: Source) -> None:
        """Troca a câmera sem fechar o programa: encerra as trilhas e a presença da anterior."""
        if src.source == self.source.source:
            self.say(f'Já está na câmera {src.name}')
            return
        self.room.close()  # quem estava na câmera anterior sai (vira passagem, como no HA)
        self.source = src
        camera = self.engine.camera
        camera.source, camera.detect_source = src.source, src.detect_source
        self.settings.detector_size = self.args.det_size or (320 if src.is_webcam else self.det_size)
        self.engine.detector, self.engine.refiner = load_detectors(self.settings, src, self.detectors)
        self.devices.place(self.models())
        self.room = RoomVideo(camera, self.engine, self.settings.fps, mirror=src.is_webcam)
        self.room.open()
        self.lab.set_mirrored(src.is_webcam)
        self.roi_smooth = None
        save_last_source(self.args.data, src.source)
        self.say(f'Câmera: {src.name}')

    def set_mode(self, mode: int) -> None:
        """Troca o ritmo: HA (o do App) ou notebook (toda imagem). Reabre o vídeo no ritmo novo."""
        if mode == self.mode:
            self.say(f'Já está no modo {MODES[mode][0]}')
            return
        self.mode = mode
        for key, value in (MODES[mode][2] or self.ha_pace).items():
            setattr(self.settings, key, value)
        self.room.close()
        self.room = RoomVideo(self.engine.camera, self.engine, self.settings.fps, mirror=self.source.is_webcam)
        self.room.open()
        self.roi_smooth = None
        self.say(f'Modo {MODES[mode][0]}: {MODES[mode][1]}')

    # ----------------------------------------------------------- teclas ---
    def handle_key(self, key: int, views: list) -> bool:
        """Trata a tecla; devolve False para sair. Lista aberta ou nome sendo digitado ficam com todas."""
        if self.mode_picker:
            self.mode_key(key)
        elif self.picker is not None:
            self.picker_key(key)
        elif self.typing is not None:
            self.typing_key(key)
        elif key in (ord('q'), ESC):
            return False
        else:
            self.command_key(chr(key), views)
        return True

    def mode_key(self, key: int) -> None:
        """Lista de modos aberta: o número escolhe, Esc (ou r) fecha."""
        if key in (ESC, ord('r')):
            self.mode_picker = False
        elif ord('1') <= key < ord('1') + len(MODES):
            self.mode_picker = False
            self.set_mode(key - ord('1'))

    def picker_key(self, key: int) -> None:
        """Lista de câmeras aberta: o número escolhe, Esc (ou c) fecha."""
        cameras = self.picker or []
        if key in (ESC, ord('c')):
            self.picker = None
        elif ord('1') <= key <= ord('9') and key - ord('1') < len(cameras):
            src = cameras[key - ord('1')]
            self.picker = None
            self.switch_camera(src)

    def typing_key(self, key: int) -> None:
        """Digitando o nome: as teclas viram texto (letras sem acento, números, espaço e hífen)."""
        if self.typing is None:
            return
        text = self.typing['text']
        if key == ESC:
            self.typing = None
        elif key in (13, 10):
            self.finish_typing()
        elif key == 8:
            self.typing['text'] = text[:-1]
        elif key < 128 and (chr(key).isalnum() or chr(key) in ' -') and len(text) < 30:
            self.typing['text'] = text + chr(key)

    def command_key(self, key: str, views: list) -> None:
        options = {k: option for k, option, _ in LAB_KEYS}
        if key in PANEL_KEYS:
            setattr(self, PANEL_KEYS[key], not getattr(self, PANEL_KEYS[key]))
        elif key in options:
            self.lab.toggle(options[key])
        elif key == 'n':
            self.start_typing(views)
        elif key == 'c':
            self.finder.search(int(self.source.source) if self.source.is_webcam else None)
            self.picker = choices(self.finder, self.args.data, self.source.source)[:9]
        elif key == 'g':
            self.change_device()
        elif key == 'r':
            self.mode_picker = True
        elif key == 'm' and not self.show_mesh:  # sem a malha na tela, a tecla parecia quebrada
            self.say('A tecla m muda o desenho da malha: ligue a malha com a tecla 2')
        elif key == 'm':
            self.mesh_mode = (self.mesh_mode + 1) % len(overlay.MESH_MODES)
        if key == 'b':
            self.say('Rosto coberto: ' + ('ligado (~20 ms a mais por análise)' if self.show_covered else 'desligado'))

    def start_typing(self, views: list) -> None:
        engine, hub = self.engine, self.hub
        if hub.enrollment.candidate is not None:
            self.typing = {'prompt': 'Nome para a pessoa nova:', 'text': hub.enroll_name, 'action': 'enroll'}
            return
        known = [v for v in views if v.known and v.identity_id]
        if known:
            identity = engine.gallery.get(known[0].identity_id)
            current = (identity.name or '') if identity else ''
            self.typing = {'prompt': f'Novo nome para {known[0].identity_id}:', 'text': current,
                           'action': 'rename', 'id': known[0].identity_id}
            return
        self.say('Nada para nomear: espere a pessoa nova aparecer ou um rosto ser reconhecido')

    def finish_typing(self) -> None:
        typing, self.typing = self.typing, None
        if typing is None:
            return
        if typing['action'] == 'enroll':
            self.hub.enroll_name = typing['text']
            self.hub.enroll(typing['text'])
            self.say(self.hub.enrollment.status)
        else:
            self.say(self.hub.rename(typing['id'], typing['text']))


if __name__ == '__main__':
    main()
