"""Painéis de imagem (lista de quem está no ambiente com a malha, galeria). Só em memória, nunca gravados."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

import cv2
import numpy as np

TILE = 240  # lado de cada quadradinho dos painéis
LIVE_CROP = 1.7  # recorte do rosto ao vivo e da malha, em relação ao tamanho do rosto


def name_color(name: str) -> tuple[int, int, int]:
    """Cor fixa para cada nome (a mesma pessoa tem sempre a mesma cor)."""
    h = hashlib.sha1(name.encode()).digest()
    b, g, r = cv2.cvtColor(np.array([[[h[0] % 180, 200, 255]]], np.uint8), cv2.COLOR_HSV2BGR)[0, 0]
    return int(b), int(g), int(r)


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
    """Caixa de cada rosto em % do quadro ([x, y, largura, altura]), para o painel desenhar sobre o vídeo.

    Usa a caixa que o detector já achou (nada é calculado a mais). Em % porque o vídeo do painel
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


INFO = 360  # largura da coluna com nome, ID e situação na lista de quem está no ambiente


def empty_panel(msg: str, width: int = TILE * 3, height: int = TILE) -> bytes:
    img = np.full((height, width, 3), 18, np.uint8)
    put_text(img, msg, (20, height // 2 + 8), 0.8, (120, 120, 120), 2)
    return to_jpeg(img)


@dataclass
class Row:
    """Uma linha da lista de quem está no ambiente."""

    name: str
    ident: str  # ID (FACE-XXXXXXXX) ou explicação curta
    photo: bytes | None = None  # foto do cadastro (JPEG); com a malha ligada e na imagem, dá lugar ao rosto ao vivo
    status: str = ''  # "na imagem agora", "fora de vista" (só com a malha ligada)
    known: bool = True  # cor do nome (conhecido) ou cinza
    live: tuple | None = None  # (recorte do rosto, malha), quando a malha está ligada e a pessoa está na imagem
    extra: str = ''  # semelhança e tamanho do rosto, quando está na imagem


def face_live(frame: np.ndarray, face, mesher, draw_mesh) -> tuple[np.ndarray, np.ndarray]:
    """Recorte do rosto e a malha facial desenhada sobre fundo preto, no mesmo enquadramento."""
    x0, y0, side = square_crop(face.bbox, frame.shape, LIVE_CROP)
    crop = cv2.resize(frame[y0 : y0 + side, x0 : x0 + side], (TILE, TILE))
    mesh = np.zeros((TILE, TILE, 3), np.uint8)
    points = mesher.predict(frame, [face])[0].landmarks[:, :2]
    draw_mesh(mesh, (points - [x0, y0]) * (TILE / side), mode='full', point_radius=1)
    return crop, mesh


def _fit(msg: str, width: int, scale: float, thickness: int) -> str:
    """Corta o texto com reticências para caber na largura."""
    def fits(text: str) -> bool:
        return cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)[0][0] <= width

    if fits(msg):
        return msg
    while len(msg) > 1 and not fits(msg + '...'):
        msg = msg[:-1]
    return msg.rstrip() + '...'


def row_color(row: Row) -> tuple[int, int, int]:
    """Cor da pessoa na lista (BGR); cinza para quem não tem nome."""
    return name_color(row.name) if row.known else (150, 150, 150)


COMPACT_ROW = 110  # px de cada linha quando a lista mostra só nome e ID


def room_panel(rows: list[Row], mesh_on: bool, empty_msg: str, photo_on: bool = True) -> bytes:
    """Lista de quem está no ambiente: [foto | nome, ID e situação | malha (se ligada)] por pessoa.

    Com a foto do cadastro desligada, a primeira coluna só existe com a malha ligada e mostra
    apenas o rosto ao vivo (vazia quando a pessoa está fora de vista); sem as duas, só nome e ID.
    """
    first_column = photo_on or mesh_on
    # sem a primeira coluna, o nome e o ID ocupam o lugar dela: a imagem mantém a largura (o cartão
    # do HA estica a imagem até a largura do cartão; mais estreita, o texto ficaria enorme)
    info_width = INFO if first_column else TILE + INFO
    width = TILE + INFO + (TILE if mesh_on else 0)
    # só nome e ID (sem foto e sem malha): linha baixa, só a altura do texto
    height = TILE if first_column else COMPACT_ROW
    name_y, ident_y = (80, 115) if first_column else (50, 88)
    if not rows:
        return empty_panel(empty_msg, width, height)  # a altura de uma linha: o cartão não muda de tamanho
    lines = []
    for row in rows[:5]:
        color = row_color(row)
        # rosto ao vivo quando a malha está ligada e a pessoa está na imagem; senão, a foto do cadastro
        if row.live:
            photo = row.live[0].copy()
        elif photo_on:
            photo = _photo_tile(row.photo, TILE)
        else:
            photo = np.full((TILE, TILE, 3), 18, np.uint8)  # foto do cadastro desligada
        cv2.rectangle(photo, (0, 0), (TILE - 1, TILE - 1), color, 3)
        info = np.full((height, info_width, 3), 18, np.uint8)
        if not first_column:
            cv2.rectangle(info, (0, 0), (8, height - 1), color, -1)  # a cor da pessoa, no lugar da moldura da foto
        put_text(info, _fit(row.name, info_width - 24, 0.9, 2), (20 if not first_column else 12, name_y), 0.9, color, 2)
        put_text(info, _fit(row.ident, info_width - 24, 0.55, 1), (20 if not first_column else 12, ident_y), 0.55,
                 (170, 170, 170))
        if row.status:
            put_text(info, row.status, (12, 160), 0.55)
        if row.extra:
            put_text(info, _fit(row.extra.replace('ç', 'c'), info_width - 24, 0.5, 1), (12, 188), 0.5, (170, 170, 170))
        parts = [photo, info] if first_column else [info]
        if mesh_on:
            if row.live:
                parts.append(row.live[1])
            else:
                mesh = np.full((TILE, TILE, 3), 18, np.uint8)
                put_text(mesh, 'fora de vista', (50, TILE // 2), 0.6, (120, 120, 120), 1)
                parts.append(mesh)
        lines.append(np.hstack(parts))
        lines.append(np.full((4, width, 3), 40, np.uint8))  # separador entre as linhas
    return to_jpeg(np.vstack(lines[:-1]))


def _photo_tile(jpeg: bytes | None, height: int) -> np.ndarray:
    tile = np.full((height, TILE, 3), 18, np.uint8)
    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
    if img is not None:
        tile[:TILE] = cv2.resize(img, (TILE, TILE))
    else:
        put_text(tile, 'sem foto', (70, TILE // 2), 0.7, (120, 120, 120), 2)
    return tile


def _centered(tile, msg, y, scale, color, thickness):
    width = cv2.getTextSize(msg, cv2.FONT_HERSHEY_SIMPLEX, scale, thickness)[0][0]
    put_text(tile, msg, (max(6, (TILE - width) // 2), y), scale, color, thickness)


def gallery_panel(entries: list[tuple[str, str, bytes | None]], columns: int = 4) -> bytes:
    """Todos os IDs cadastrados (foto, nome e ID), em grade."""
    if not entries:
        return empty_panel('Ninguém cadastrado')
    tiles = []
    for name, identity_id, jpeg in entries:
        name = 'Visitante' if name.startswith('Desconhecido (') else name
        tile = _photo_tile(jpeg, TILE + 64)
        color = (150, 150, 150) if name == 'Visitante' else name_color(name)
        cv2.rectangle(tile, (0, 0), (TILE - 1, TILE - 1), color, 3)
        _centered(tile, name, TILE + 28, 0.8, color, 2)
        _centered(tile, identity_id, TILE + 54, 0.55, (170, 170, 170), 1)
        tiles.append(tile)
    blank = np.full_like(tiles[0], 18)
    tiles += [blank] * (-len(tiles) % columns)
    rows = [np.hstack(tiles[i : i + columns]) for i in range(0, len(tiles), columns)]
    return to_jpeg(np.vstack(rows))
