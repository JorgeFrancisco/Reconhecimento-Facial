"""Modelos extras de laboratório (só no computador). Cada um liga numa tecla e só é carregado quando ligado.

Não fazem parte do reconhecimento: servem para experimentar o que o uniface oferece.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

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


@dataclass
class _View:
    """O rosto e os painéis onde os modelos desenham."""

    frame: np.ndarray
    face: Any  # rosto do detector (bbox, confidence, landmarks)
    panels: list
    x0: int
    y0: int
    scale: float
    mesh_points: np.ndarray | None

    def to_panel(self, points) -> np.ndarray:  # imagem inteira -> painel
        return (np.asarray(points)[:, :2] - [self.x0, self.y0]) * self.scale


class Lab:
    def __init__(self, enabled: dict[str, bool]) -> None:
        self.enabled = enabled  # opção -> ligado
        self.models: dict = {}
        self.eye_history: dict[str, list[float]] = {'esq': [], 'dir': []}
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
        view = _View(frame, face, panels, x0, y0, scale, mesh_points)
        lines: list[str] = []
        for options, model in self.MODELS:
            if any(self.enabled[option] for option in options):
                lines += model(self, view)
        return lines

    def _gaze(self, view: _View) -> list[str]:
        from uniface import MobileGaze

        model = self._model('gaze', MobileGaze)
        h, w = view.frame.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in view.face.bbox[:4])
        m = 0.1 * max(x2 - x1, y2 - y1)
        crop = view.frame[int(max(0, y1 - m)) : int(min(h, y2 + m)), int(max(0, x1 - m)) : int(min(w, x2 + m))]
        if not crop.size:
            return []
        g = model.estimate(crop)
        if view.panels:
            from uniface.draw import draw_gaze

            box = view.to_panel([(x1, y1), (x2, y2)]).ravel()
            for panel in view.panels:
                draw_gaze(panel, box, g.pitch, g.yaw, draw_bbox=False, draw_angles=False)
        return [f'Olhar: {np.degrees(g.pitch):+.0f} vertical, {np.degrees(g.yaw):+.0f} lateral']

    def _state(self, view: _View) -> list[str]:
        from uniface import FaceAttribNet

        e = self._model('state', FaceAttribNet).predict(view.frame, view.face)
        eye = lambda v: 'aberto' if v >= 0.5 else 'fechado'  # noqa: E731
        # o modelo diz esquerdo/direito pela imagem: certo na webcam espelhada, trocado na câmera de rede
        esq, dir_ = (e.left_eye_open, e.right_eye_open) if self.mirrored else (e.right_eye_open, e.left_eye_open)
        return [f'Olhos (modelo): esq {eye(esq)} {esq:.0%} | dir {eye(dir_)} {dir_:.0%}',
                self._eyes_by_mesh(view),
                f'Oculos {e.eyeglasses:.0%} | escuros {e.sunglasses:.0%} | mascara {e.mask:.0%}']

    def _eyes_by_mesh(self, view: _View) -> str:
        """Abertura medida pelos pontos da malha: bem mais confiável para um olho fechado."""
        points = view.mesh_points
        if points is None:
            from facerec.models import load_mesher

            mesher = self._model('eye_mesh', lambda: load_mesher()[0])
            points = mesher.predict(view.frame, [view.face])[0].landmarks[:, :2]
        eyes = sorted((float(np.mean(points[list(idx), 0])), eye_opening(points, idx)) for idx in (EYE_A, EYE_B))
        parts = []
        # ordenados pela posição na tela (esquerda primeiro); o nome é o lado da pessoa
        for side, (_, ear) in zip(('esq', 'dir') if self.mirrored else ('dir', 'esq'), eyes):
            self.eye_history[side] = (self.eye_history[side] + [ear])[-EYE_WINDOW:]
            normal = max(self.eye_history[side])
            closed = len(self.eye_history[side]) >= 10 and ear < CLOSED_EYE_FRACTION * normal
            parts.append(f'{side} {"FECHADO" if closed else "aberto"} {ear:.2f}/{normal:.2f}')
        return 'Olhos (pontos): ' + ' | '.join(sorted(parts, key=lambda t: not t.startswith('esq')))  # esq | dir

    def _points(self, view: _View) -> list[str]:
        from uniface import Landmark106, PIPNet

        found = []
        for key, factory, color, label in (('landmark106', Landmark106, (255, 220, 0), 'azul'),
                                           ('pipnet', PIPNet, (255, 0, 255), 'rosa')):
            if not self.enabled[key]:
                continue
            points = self._model(key, factory).get_landmarks(view.frame, view.face.bbox)
            found.append(f'{len(points)} ({label})')
            for panel in view.panels:
                for x, y in view.to_panel(points).astype(int):
                    cv2.circle(panel, (int(x), int(y)), 2, color, -1, cv2.LINE_AA)
        return ['Pontos: ' + ' | '.join(found)]

    def _emotion(self, view: _View) -> list[str]:
        if 'emotion' not in self.models:
            try:
                from uniface.attribute.emotion import Emotion  # usa PyTorch

                self.models['emotion'] = Emotion()
            except ImportError:
                self.models['emotion'] = None
        if self.models['emotion'] is None:
            return ['Emocao: precisa do PyTorch (pip install torch)']
        em = self.models['emotion'].predict(view.frame, view.face)
        return [f'Emocao: {EMOTIONS.get(em.emotion, em.emotion)} ({em.confidence:.0%})']

    def _age(self, view: _View) -> list[str]:
        from uniface import AgeGender

        d = self._model('age', AgeGender).predict(view.frame, view.face)
        return [f'Idade (AgeGender): ~{d.age} anos | {SEX.get(d.sex, d.sex)}']

    def _fairface(self, view: _View) -> list[str]:
        from uniface import FairFace

        d = self._model('fairface', FairFace).predict(view.frame, view.face)
        return [f'FairFace: {d.age_group} anos | {SEX.get(d.sex, d.sex)}',
                f'FairFace etnia: {ETHNICITIES.get(d.race, d.race)}']

    # (opções que ligam, método), na ordem das linhas na tela
    MODELS = (
        (('gaze',), _gaze), (('state',), _state), (('landmark106', 'pipnet'), _points),
        (('emotion',), _emotion), (('age',), _age), (('fairface',), _fairface),
    )
