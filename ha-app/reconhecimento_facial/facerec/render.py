"""Desenho e recorte dos rostos: caixas, cores, rosto ao vivo e malha. Só em memória, nunca gravados."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import cv2
import numpy as np

TILE = 240  # lado do rosto ao vivo e da malha
LIVE_CROP = 1.7  # recorte do rosto ao vivo e da malha, em relação ao tamanho do rosto


def name_hue(name: str) -> int:
    """Matiz (0 a 179) que cada nome teria: é a preferida de quem ainda não tem cor no cadastro."""
    return hashlib.sha1(name.encode()).digest()[0] % 180


def hue_color(hue: int) -> tuple[int, int, int]:
    b, g, r = cv2.cvtColor(np.array([[[hue, 200, 255]]], np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    return int(b), int(g), int(r)


def name_color(name: str) -> tuple[int, int, int]:
    """Cor de um nome sem cadastro (ex.: no histórico, alguém que já foi apagado)."""
    return hue_color(name_hue(name))


def hex_color(color: tuple[int, int, int]) -> str:
    """Cor BGR no formato da página."""
    return '#{2:02x}{1:02x}{0:02x}'.format(*color)


def put_text(img, msg, org, scale=0.6, color=(230, 230, 230), thickness=1):
    cv2.putText(img, msg, org, cv2.FONT_HERSHEY_SIMPLEX, scale, color, thickness, cv2.LINE_AA)


def to_jpeg(img: np.ndarray) -> bytes:
    return cv2.imencode('.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 80])[1].tobytes()


def square_crop(bbox, shape, factor: float) -> tuple[int, int, int]:
    """Quadrado em volta do rosto, `factor` vezes o lado dele, sem sair da imagem: (x, y, lado)."""
    h, w = shape[:2]
    x1, y1, x2, y2 = bbox[:4]
    side = int(min(max(x2 - x1, y2 - y1) * factor, h, w))
    x0 = int(np.clip((x1 + x2) / 2 - side / 2, 0, w - side))
    y0 = int(np.clip((y1 + y2) / 2 - side / 2, 0, h - side))
    return x0, y0, side


def face_boxes(faces, width: int, height: int) -> list[list[float]]:
    """Caixa de cada rosto em % do quadro ([x, y, largura, altura]), para a página desenhar sobre o vídeo.

    Usa a caixa que o detector já achou (nada é calculado a mais). Em % porque o vídeo da página
    pode ter outra resolução que a do quadro analisado, com o mesmo enquadramento.
    """
    boxes = []
    for view in faces:
        face = getattr(view, 'face', view)  # FaceView ou o rosto direto
        x1, y1, x2, y2 = (float(v) for v in face.bbox[:4])
        x1, x2 = max(0.0, x1), min(float(width), x2)
        y1, y2 = max(0.0, y1), min(float(height), y2)
        if x2 > x1 and y2 > y1:
            boxes.append([round(100 * x1 / width, 1), round(100 * y1 / height, 1),
                          round(100 * (x2 - x1) / width, 1), round(100 * (y2 - y1) / height, 1)])
    return boxes


@dataclass
class Row:
    """Uma linha da lista de quem está no ambiente."""

    name: str
    ident: str  # ID (FACE-XXXXXXXX) ou explicação curta
    photo: bytes | None = None  # foto do cadastro (JPEG); com a malha ligada e na imagem, dá lugar ao rosto ao vivo
    status: str = ''  # "Na imagem agora", "Fora de vista, sai em 00:12"
    proof: str = ''  # "Identidade confirmada", "Identidade confirmada, termina em 00:08: fora de vista", "Identidade não confirmada: longe da câmera"
    known: bool = True  # cor da pessoa (conhecida) ou cinza
    live: tuple | None = None  # (recorte do rosto, malha), quando a malha está ligada e a pessoa está na imagem
    extra: str = ''  # semelhança e tamanho do rosto, quando está na imagem
    color: tuple[int, int, int] | None = None  # a do cadastro (BGR)


def face_live(frame: np.ndarray, face, mesher, draw_mesh) -> tuple[np.ndarray, np.ndarray]:
    """Recorte do rosto e a malha facial desenhada sobre fundo preto, no mesmo enquadramento."""
    x0, y0, side = square_crop(face.bbox, frame.shape, LIVE_CROP)
    crop = cv2.resize(frame[y0 : y0 + side, x0 : x0 + side], (TILE, TILE))
    mesh = np.zeros((TILE, TILE, 3), np.uint8)
    points = mesher.predict(frame, [face])[0].landmarks[:, :2]
    draw_mesh(mesh, (points - [x0, y0]) * (TILE / side), mode='full', point_radius=1)
    return crop, mesh


NO_COLOR = (150, 150, 150)  # de quem não tem nome


def row_color(row: Row) -> tuple[int, int, int]:
    """Cor da pessoa na lista (BGR); cinza para quem não tem nome."""
    return (row.color or name_color(row.name)) if row.known else NO_COLOR
