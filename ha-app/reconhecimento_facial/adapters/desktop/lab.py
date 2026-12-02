"""Modelos extras de laboratório (só no computador). Cada um liga numa tecla e só é carregado quando ligado.

Não fazem parte do reconhecimento: servem para experimentar o que o uniface oferece.
"""

from __future__ import annotations

import cv2
import numpy as np

# pontos da malha (FaceMesh 478) de cada olho: canto, pálpebra de cima (2), canto, pálpebra de baixo (2)
EYE_A = (33, 160, 158, 133, 153, 144)
EYE_B = (362, 385, 387, 263, 373, 380)
CLOSED_EYE_FRACTION = 0.65  # fechado = abertura abaixo de 65% da maior abertura recente daquele olho
EYE_WINDOW = 150  # quadros (~5 s) usados para achar a abertura normal de cada olho

EMOTIONS = {
    'Neutral': 'neutro', 'Happy': 'feliz', 'Sad': 'triste', 'Surprise': 'surpresa',
    'Fear': 'medo', 'Disgust': 'nojo', 'Angry': 'raiva', 'Contempt': 'desprezo',
}
SEX = {'Male': 'masculino', 'Female': 'feminino'}
ETHNICITIES = {
    'White': 'branco', 'Black': 'negro', 'Latino Hispanic': 'latino/hispânico', 'East Asian': 'leste asiático',
    'Southeast Asian': 'sudeste asiático', 'Indian': 'indiano', 'Middle Eastern': 'Oriente Médio',
}

# (tecla, opção da linha de comando, rótulo na barra de teclas)
LAB_KEYS = [
    ('3', 'gaze', 'olhar'), ('4', 'state', 'estado'), ('5', 'landmark106', 'lm106'), ('6', 'pipnet', 'pipnet'),
    ('7', 'emotion', 'emocao'), ('8', 'age', 'idade'), ('9', 'fairface', 'fairface'),
]


def eye_opening(points: np.ndarray, idx: tuple) -> float:
    """Razão altura/largura do olho (EAR): ~0,3 aberto, abaixo de ~0,2 fechado."""
    p1, p2, p3, p4, p5, p6 = (points[i] for i in idx)
    width = np.linalg.norm(p1 - p4)
    return float((np.linalg.norm(p2 - p6) + np.linalg.norm(p3 - p5)) / (2 * width)) if width > 0 else 0.0


class Lab:
    def __init__(self, enabled: dict[str, bool]) -> None:
        self.enabled = enabled  # opção -> ligado
        self.models: dict = {}
        self.eye_history = {'esq': [], 'dir': []}
        # imagem espelhada (webcam): o olho direito da pessoa aparece à direita da tela; numa câmera
        # de rede (sem espelho) aparece à esquerda. Os olhos são nomeados pelo lado da pessoa.
        self.mirrored = True

    def set_mirrored(self, mirrored: bool) -> None:
        """Troca de câmera: muda o espelho e zera a abertura normal guardada de cada olho."""
        self.mirrored = mirrored
        self.eye_history = {'esq': [], 'dir': []}

    def toggle(self, key: str) -> None:
        self.enabled[key] = not self.enabled[key]

    def _model(self, key: str, factory):
        if key not in self.models:
            self.models[key] = factory()
        return self.models[key]

    def run(self, frame, face, panels: list, x0: int, y0: int, scale: float, mesh_points=None) -> list[str]:
        """Roda os modelos ligados, desenha nos painéis (rosto e malha) e devolve as linhas de texto."""
        on = self.enabled
        lines: list[str] = []
        x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])

        def to_panel(pts):  # imagem inteira -> painel
            return (np.asarray(pts)[:, :2] - [x0, y0]) * scale

        if on['gaze']:
            from uniface import MobileGaze

            gaze_model = self._model('gaze', MobileGaze)
            h, w = frame.shape[:2]
            m = 0.1 * max(x2 - x1, y2 - y1)
            crop = frame[int(max(0, y1 - m)) : int(min(h, y2 + m)), int(max(0, x1 - m)) : int(min(w, x2 + m))]
            if crop.size:
                g = gaze_model.estimate(crop)
                lines.append(f'Olhar: {np.degrees(g.pitch):+.0f} vertical, {np.degrees(g.yaw):+.0f} lateral')
                if panels:
                    from uniface.draw import draw_gaze

                    box = np.array([(x1 - x0) * scale, (y1 - y0) * scale, (x2 - x0) * scale, (y2 - y0) * scale])
                    for panel in panels:
                        draw_gaze(panel, box, g.pitch, g.yaw, draw_bbox=False, draw_angles=False)

        if on['state']:
            from uniface import FaceAttribNet

            e = self._model('state', FaceAttribNet).predict(frame, face)
            eye = lambda v: 'aberto' if v >= 0.5 else 'fechado'  # noqa: E731
            # o modelo diz esquerdo/direito pela imagem: certo na webcam espelhada, trocado na câmera de rede
            esq, dir_ = (e.left_eye_open, e.right_eye_open) if self.mirrored else (e.right_eye_open, e.left_eye_open)
            lines.append(f'Olhos (modelo): esq {eye(esq)} {esq:.0%} | dir {eye(dir_)} {dir_:.0%}')
            # abertura medida pelos pontos da malha: bem mais confiável para um olho fechado
            if mesh_points is None:
                from facerec.models import load_mesher

                mesher = self._model('eye_mesh', lambda: load_mesher()[0])
                mesh_points = mesher.predict(frame, [face])[0].landmarks[:, :2]
            eyes = sorted((float(np.mean(mesh_points[list(idx), 0])), eye_opening(mesh_points, idx)) for idx in (EYE_A, EYE_B))
            parts = []
            # ordenados pela posição na tela (esquerda primeiro); o nome é o lado da pessoa
            for side, (_, ear) in zip(('esq', 'dir') if self.mirrored else ('dir', 'esq'), eyes):
                self.eye_history[side] = (self.eye_history[side] + [ear])[-EYE_WINDOW:]
                normal = max(self.eye_history[side])
                closed = len(self.eye_history[side]) >= 10 and ear < CLOSED_EYE_FRACTION * normal
                parts.append(f'{side} {"FECHADO" if closed else "aberto"} {ear:.2f}/{normal:.2f}')
            lines.append('Olhos (pontos): ' + ' | '.join(sorted(parts, key=lambda t: not t.startswith('esq'))))  # esq | dir
            lines.append(f'Oculos {e.eyeglasses:.0%} | escuros {e.sunglasses:.0%} | mascara {e.mask:.0%}')

        points_txt = []
        for key, color, label in (('landmark106', (255, 220, 0), 'azul'), ('pipnet', (255, 0, 255), 'rosa')):
            if not on[key]:
                continue
            from uniface import PIPNet, Landmark106

            model = self._model(key, Landmark106 if key == 'landmark106' else PIPNet)
            points = model.get_landmarks(frame, face.bbox)
            points_txt.append(f'{len(points)} ({label})')
            for panel in panels:
                for x, y in to_panel(points).astype(int):
                    cv2.circle(panel, (int(x), int(y)), 2, color, -1, cv2.LINE_AA)
        if points_txt:
            lines.append('Pontos: ' + ' | '.join(points_txt))

        if on['emotion']:
            if 'emotion' not in self.models:
                try:
                    from uniface.attribute.emotion import Emotion  # usa PyTorch

                    self.models['emotion'] = Emotion()
                except ImportError:
                    self.models['emotion'] = None
            if self.models['emotion'] is None:
                lines.append('Emocao: precisa do PyTorch (pip install torch)')
            else:
                em = self.models['emotion'].predict(frame, face)
                lines.append(f'Emocao: {EMOTIONS.get(em.emotion, em.emotion)} ({em.confidence:.0%})')

        if on['age']:
            from uniface import AgeGender

            d = self._model('age', AgeGender).predict(frame, face)
            lines.append(f'Idade (AgeGender): ~{d.age} anos | {SEX.get(d.sex, d.sex)}')

        if on['fairface']:
            from uniface import FairFace

            d = self._model('fairface', FairFace).predict(frame, face)
            lines.append(f'FairFace: {d.age_group} anos | {SEX.get(d.sex, d.sex)}')
            lines.append(f'FairFace etnia: {ETHNICITIES.get(d.race, d.race)}')
        return lines
