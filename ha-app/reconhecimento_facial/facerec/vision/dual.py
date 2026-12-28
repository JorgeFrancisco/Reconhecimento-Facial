"""Dois streams da mesma câmera: o secundário (leve) acha e acompanha os rostos, o principal reconhece.

O secundário (ex.: 640x480) chega sem atraso e é barato de decodificar: nele rodam a detecção, o
acompanhamento e o quadrado do painel. Quando um rosto precisa ser reconhecido, a caixa dele é
levada para as coordenadas do principal (ex.: 1920x1080), o rosto é achado de novo só num recorte
em volta dela (detector pequeno, barato) e o reconhecimento usa o detalhe do principal.

O secundário pode ter outra proporção (a iM4 manda 640x480 com a imagem 16:9 inteira, achatada):
antes de detectar, ele é esticado para a proporção do principal, para o rosto não ficar fino.
"""

from __future__ import annotations

import copy

import cv2
import numpy as np

from .compact import crop_of

REFINE_MARGIN = 1.0  # folga em volta da caixa no recorte do principal (em lados do rosto)
REFINE_MIN_IOU = 0.2  # sobreposição mínima entre o rosto achado no recorte e a caixa esperada
SYNC_TOLERANCE = 0.6  # s de diferença máxima entre as imagens dos dois streams para reconhecer


def stretch(frame: np.ndarray, aspect: float) -> np.ndarray:
    """Imagem do secundário na proporção `aspect` (largura/altura) do principal; igual se já estiver."""
    h, w = frame.shape[:2]
    width = int(round(h * aspect))
    return frame if abs(width - w) <= 2 else cv2.resize(frame, (width, h), interpolation=cv2.INTER_LINEAR)


def scale_face(face, sx: float, sy: float):
    """O mesmo rosto em outra escala (caixa e pontos), para as coordenadas do principal."""
    bbox = np.asarray(face.bbox, dtype=np.float32).copy()
    bbox[[0, 2]] *= sx
    bbox[[1, 3]] *= sy
    landmarks = np.asarray(face.landmarks, dtype=np.float32) * np.array([sx, sy], dtype=np.float32)
    return moved(face, bbox, landmarks)


def moved(face, bbox, landmarks):
    """Cópia do rosto com outra caixa e outros pontos (o original não muda)."""
    other = copy.copy(face)
    other.bbox, other.landmarks = bbox, landmarks
    return other


def iou(a, b) -> float:
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return float(inter / union) if union > 0 else 0.0


def refine_face(detail, face, refiner):
    """Acha de novo, no principal, o rosto que o secundário viu (caixa já nas coordenadas dele).

    Devolve o rosto com caixa e pontos precisos do principal, ou None se ele não aparece no
    recorte (a pessoa se mexeu entre as duas imagens, ou o rosto é fraco demais no principal).
    """
    h, w = detail.shape[:2]
    x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])
    pad = REFINE_MARGIN * max(x2 - x1, y2 - y1)
    cx1, cy1 = int(max(0, x1 - pad)), int(max(0, y1 - pad))
    cx2, cy2 = int(min(w, x2 + pad)), int(min(h, y2 + pad))
    if cx2 - cx1 < 16 or cy2 - cy1 < 16:
        return None
    found = refiner.detect(crop_of(detail, cx1, cy1, cx2, cy2))
    best, best_iou = None, REFINE_MIN_IOU
    for candidate in found:
        bbox = np.asarray(candidate.bbox, dtype=np.float32).copy()
        bbox[:4] += np.array([cx1, cy1, cx1, cy1], dtype=np.float32)
        landmarks = np.asarray(candidate.landmarks, dtype=np.float32) + np.array([cx1, cy1], dtype=np.float32)
        found_here = moved(candidate, bbox, landmarks)
        overlap = iou(found_here.bbox, face.bbox)
        if overlap > best_iou:
            best, best_iou = found_here, overlap
    return best
