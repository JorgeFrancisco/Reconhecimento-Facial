"""Programa do computador: o mesmo motor do App do HA, com uma janela no lugar do MQTT.

Mostra lado a lado o rosto principal, a malha facial e um painel com o nome de cada rosto,
quem está no cômodo e a situação do cadastro. Serve para testar o reconhecimento no
notebook (webcam, câmera RTSP ou arquivo de vídeo) antes de levar para o HA.

Teclas: q/ESC sair | v vídeo com retângulo nos rostos | 1 rosto | 2 malha | m modo da malha | c escolhe a câmera
        n dá nome: cadastra a pessoa nova ou renomeia o rosto reconhecido (Enter salva, Esc cancela)
        3 olhar | 4 estado do rosto | 5 Landmark106 | 6 PIPNet | 7 emoção | 8 idade | 9 FairFace
"""

from __future__ import annotations

import argparse
import csv
import time
from pathlib import Path

import cv2
import numpy as np

from facerec.config import CameraConfig, Settings
from facerec.hub import Hub
from facerec.gallery import Gallery, GalleryStore, PhotoStore
from facerec.models import limit_cpu, load_detector, load_mesher, load_recognizer
from facerec.vision.camera import Camera
from facerec.vision.quality import QualityModels

from . import overlay
from .lab import LAB_KEYS, Lab
from .sources import Source, WebcamFinder, choices, last_source, save_last_source

WINDOW = 'Reconhecimento Facial'
DEFAULT_DATA = Path(__file__).resolve().parents[4] / 'data'  # pasta data/ na raiz do repositório
MESSAGE_SECONDS = 6.0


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
        self.interval, self.last = interval, 0.0

    def _write(self, row: list[str]) -> None:
        with self.csv.open('a', encoding='utf-8', newline='') as f:
            csv.writer(f, delimiter=';', lineterminator='\n').writerow(row)

    def log(self, view) -> None:
        now = time.time()
        if now - self.last < self.interval:
            return
        self.last = now
        x1, y1, x2, y2 = (int(v) for v in view.face.bbox[:4])
        row = [time.strftime('%d/%m/%Y %H:%M:%S', time.localtime(now)), view.title, view.detail,
               f'{view.sim:.3f}', f'{view.face.confidence:.2f}', str(max(x2 - x1, y2 - y1))]
        self._write(row)


def parse_args() -> argparse.Namespace:
    d = Settings()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--source', help='webcam (0), rtsp://... ou arquivo de vídeo (padrão: a última escolhida '
                    'com a tecla "c", ou a webcam 0)')
    ap.add_argument('--data', type=Path, default=DEFAULT_DATA, help='pasta da galeria e das fotos (padrão: data/)')
    ap.add_argument('--det-size', type=int, help='entrada do detector em px (padrão 320 na webcam, 640 no resto)')
    ap.add_argument('--threshold', type=float, default=d.threshold, help='semelhança mínima para dar o nome')
    ap.add_argument('--margin', type=float, default=d.margin, help='margem sobre a segunda pessoa mais parecida')
    ap.add_argument('--learn-threshold', type=float, default=d.learn_threshold, help='semelhança mínima para aprender')
    ap.add_argument('--threads', type=int, default=4, help='núcleos de CPU por modelo')
    ap.add_argument('--no-face', action='store_true', help='não mostra o painel do rosto')
    ap.add_argument('--no-mesh', action='store_true', help='não calcula nem mostra a malha')
    ap.add_argument('--no-video', action='store_true', help='não mostra o vídeo com o retângulo nos rostos')
    ap.add_argument('--no-events', action='store_true', help='não registra o eventos.csv')
    for key, option, label in LAB_KEYS:
        ap.add_argument(f'--{option}', action='store_true', help=f'liga o extra "{label}" (tecla {key})')
    ap.add_argument('--rename', nargs=2, metavar=('ID', 'NOME'), help='troca o nome de um ID e sai')
    ap.add_argument('--delete', nargs='+', metavar='ID', help='apaga IDs (amostras e foto) e sai')
    ap.add_argument('--snapshot', type=Path, help='processa alguns quadros, salva a imagem da janela e sai (teste)')
    return ap.parse_args()


def main() -> None:
    args = parse_args()
    args.source = args.source or last_source(args.data) or '0'
    webcam = args.source.isdigit()
    settings = Settings(
        cameras=[CameraConfig('Computador', args.source, 'o')], threshold=args.threshold, margin=args.margin, learn_threshold=args.learn_threshold,
        threads=args.threads, detector_size=args.det_size or (320 if webcam else 640),
        idle_interval=0.0, steady_interval=0.0,  # no computador detecta em todo quadro
    )
    limit_cpu(settings.threads)
    store = GalleryStore(args.data / 'gallery.json')
    gallery = Gallery(store, PhotoStore(args.data / 'photos'))
    detector = load_detector(settings.detector_size)
    hub = Hub(settings, gallery, detector, load_recognizer(), QualityModels())
    if args.rename:
        print(hub.rename(*args.rename))
        return
    if args.delete:
        gallery.delete(args.delete)
        return
    DesktopApp(args, settings, hub, {settings.detector_size: detector}).run()


class DesktopApp:
    def __init__(self, args, settings: Settings, hub: Hub, detectors: dict) -> None:
        self.args, self.settings, self.hub = args, settings, hub
        self.engine = hub.engines[0]  # uma câmera só no computador
        self.camera = Camera(settings.cameras[0].source)
        self.detectors = detectors  # tamanho de entrada -> detector (webcam 320, câmera de rede 640)
        self.finder = WebcamFinder()  # webcams para a tecla "c" (procura numa thread)
        self.finder.search(int(self.camera.source) if self.camera.is_webcam else None)
        self.picker: list[Source] | None = None  # lista aberta pela tecla "c"
        self.lab = Lab({option: getattr(args, option) for _, option, _ in LAB_KEYS})
        self.lab.set_mirrored(self.camera.is_webcam)  # a webcam é mostrada espelhada
        self.show_face, self.show_mesh = not args.no_face, not args.no_mesh
        self.show_video = not args.no_video  # vídeo inteiro com retângulo e nome em cada rosto
        self.mesh_mode = 0
        self.mesher = self.draw_mesh = None
        self.events = None if args.no_events or args.snapshot else EventLog(args.data)
        self.typing: dict | None = None  # {'prompt', 'text', 'action', 'id'} enquanto digita um nome
        self.message, self.message_until = '', 0.0
        self.roi_smooth: np.ndarray | None = None
        self.fps, self.proc_ms = 0.0, 0.0
        self.keys = (overlay.BASE_KEYS + [(k, label, option) for k, option, label in LAB_KEYS]
                     + [('c', 'câmera', None)] + overlay.ACTION_KEYS)

    def say(self, msg: str) -> None:
        self.message, self.message_until = msg, time.time() + MESSAGE_SECONDS

    def run(self) -> None:
        seq, last_t = 0, time.perf_counter()
        warmup = 15 if self.args.snapshot else 0
        while True:
            frame, seq = self.camera.wait(seq)
            if frame is None:
                if self.args.snapshot:
                    continue
                wait = np.full((overlay.PANEL, overlay.PANEL * 2, 3), 18, np.uint8)
                overlay.put_text(wait, self.camera.status, (20, overlay.PANEL // 2), 0.7, (0, 200, 255))
                overlay.put_text(wait, 'c: escolher outra câmera', (20, overlay.PANEL // 2 + 40), 0.6, (170, 170, 170))
                cv2.imshow(WINDOW, self.draw_picker(wait))
                if not self.handle_key(cv2.waitKey(200) & 0xFF, []):
                    break
                if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                    break
                continue
            t0 = time.perf_counter()
            if self.camera.is_webcam:
                frame = cv2.flip(frame, 1)  # modo espelho (só na webcam)
            result = self.engine.process(frame)
            self.hub.tick()
            if warmup:
                warmup -= 1
                continue
            canvas = self.draw(frame, result.faces)
            self.proc_ms = 0.9 * self.proc_ms + 0.1 * (time.perf_counter() - t0) * 1000
            now = time.perf_counter()
            self.fps = 0.9 * self.fps + 0.1 / max(now - last_t, 1e-6)
            last_t = now
            if self.args.snapshot:
                self.args.snapshot.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(self.args.snapshot), canvas)
                print(f'snapshot salvo em {self.args.snapshot} | rostos: {[v.title for v in result.faces]}')
                break
            cv2.imshow(WINDOW, self.draw_picker(canvas))
            if not self.handle_key(cv2.waitKey(1) & 0xFF, result.faces):
                break
            if cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) < 1:
                break
            self.engine.gallery.save()
        self.engine.gallery.save(force=True)
        self.camera.stop()
        cv2.destroyAllWindows()

    # ------------------------------------------------------------- tela ---
    def draw(self, frame: np.ndarray, views: list) -> np.ndarray:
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
            roi = np.array(overlay.square_roi(main.face.bbox, frame.shape), np.float64)
            # média móvel: evita que o zoom do recorte trema a cada quadro
            self.roi_smooth = roi if self.roi_smooth is None else 0.75 * self.roi_smooth + 0.25 * roi
            x0, y0, side = (int(round(v)) for v in self.roi_smooth)
            scale = P / side
            # rosto coberto (máscara, mão na boca): só aviso na tela, não muda o reconhecimento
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

        perf = f'{self.fps:4.1f} fps | proc {self.proc_ms:4.0f} ms'
        panels = []
        if self.show_video:
            video = overlay.video_panel(frame, views)
            overlay.title(video, 'Vídeo')
            panels.append(video)
        if face_panel is not None:
            overlay.title(face_panel, f'Rosto   {perf}')
            panels.append(face_panel)
        if mesh_panel is not None:
            overlay.title(mesh_panel, f'Malha facial ({overlay.MESH_MODES[self.mesh_mode]})')
            panels.append(mesh_panel)
        engine, hub = self.engine, self.hub
        presence = engine.presence.update(time.time())
        message = self.message if time.time() < self.message_until else ''
        active = {'video': self.show_video, 'face': self.show_face, 'mesh': self.show_mesh, **self.lab.enabled}
        panels.append(overlay.info_panel(
            '' if self.show_face else f'   {perf}', views, presence, hub.enrollment.status,
            len(engine.gallery.identities), self.typing, message, lab_lines, self.keys, active, covered,
        ))
        return np.hstack(panels)

    def draw_picker(self, canvas: np.ndarray) -> np.ndarray:
        """Lista de câmeras da tecla "c" por cima da janela (número escolhe, Esc fecha)."""
        if self.picker is None:
            return canvas
        self.picker = choices(self.finder, self.args.data, self.camera.source)[:9]
        lines = ['Escolha a câmera (número) | Esc fecha']
        for i, src in enumerate(self.picker, 1):
            atual = '  (atual)' if src.source == self.camera.source else ''
            lines.append(f'{i}  {src.name}{atual}')
        if self.finder.searching:
            lines.append('procurando webcams…')
        if not any(not s.is_webcam for s in self.picker):
            lines.append(f'câmeras de rede: {self.args.data / "cameras.txt"}')
        out = canvas.copy()
        h = 40 + 34 * len(lines)
        w = min(out.shape[1] - 40, 760)
        box = out[20 : 20 + h, 20 : 20 + w]
        box[:] = (box * 0.25).astype(np.uint8)
        for n, text in enumerate(lines):
            color = (0, 200, 255) if n == 0 else (230, 230, 230)
            overlay.put_text(box, text[:70], (16, 34 + 34 * n), 0.62, color)
        return out

    def switch_camera(self, src: Source) -> None:
        """Troca a câmera sem fechar o programa: encerra as trilhas e a presença da anterior."""
        if src.source == self.camera.source:
            self.say(f'Já está na câmera {src.name}')
            return
        self.camera.stop()
        self.engine.pause()  # quem estava na câmera anterior sai (vira passagem, como no HA)
        self.camera = Camera(src.source)
        self.engine.camera.source = src.source
        size = self.args.det_size or (320 if src.is_webcam else 640)
        if size not in self.detectors:
            self.detectors[size] = load_detector(size)
        self.engine.detector = self.detectors[size]
        self.lab.set_mirrored(src.is_webcam)
        self.roi_smooth = None
        save_last_source(self.args.data, src.source)
        self.say(f'Câmera: {src.name}')

    # ----------------------------------------------------------- teclas ---
    def handle_key(self, key: int, views: list) -> bool:
        """Trata a tecla; devolve False para sair."""
        if self.picker is not None:
            # lista de câmeras aberta: número escolhe, Esc (ou c) fecha
            if key in (27, ord('c')):
                self.picker = None
            elif ord('1') <= key <= ord('9') and key - ord('1') < len(self.picker):
                src = self.picker[key - ord('1')]
                self.picker = None
                self.switch_camera(src)
            return True
        if self.typing is not None:
            # digitando o nome: as teclas viram texto (letras sem acento, números, espaço e hífen)
            if key == 27:
                self.typing = None
            elif key in (13, 10):
                self.finish_typing()
            elif key == 8:
                self.typing['text'] = self.typing['text'][:-1]
            elif key != 255 and key < 128 and (chr(key).isalnum() or chr(key) in ' -') and len(self.typing['text']) < 30:
                self.typing['text'] += chr(key)
            return True
        if key in (ord('q'), 27):
            return False
        if key == ord('n'):
            self.start_typing(views)
        elif key == ord('c'):
            self.finder.search(int(self.camera.source) if self.camera.is_webcam else None)
            self.picker = choices(self.finder, self.args.data, self.camera.source)[:9]
        elif key == ord('m'):
            self.mesh_mode = (self.mesh_mode + 1) % len(overlay.MESH_MODES)
        elif key == ord('v'):
            self.show_video = not self.show_video
        elif key == ord('1'):
            self.show_face = not self.show_face
        elif key == ord('2'):
            self.show_mesh = not self.show_mesh
        for k, option, _ in LAB_KEYS:
            if key == ord(k):
                self.lab.toggle(option)
        return True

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
        if typing['action'] == 'enroll':
            self.hub.enroll_name = typing['text']
            self.hub.enroll(typing['text'])
            self.say(self.hub.enrollment.status)
        else:
            self.say(self.hub.rename(typing['id'], typing['text']))


if __name__ == '__main__':
    main()
