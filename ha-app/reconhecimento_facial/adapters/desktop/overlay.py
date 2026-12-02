"""Desenho da janela do computador: rosto, malha e painel com nomes, presença e cadastro."""

from __future__ import annotations

import cv2
import numpy as np

from facerec.enrollment import READY
from facerec.render import name_color, put_text

PANEL = 480  # lado de cada painel (quadrado)
MESH_MODES = ('full', 'partial', 'points')

# (tecla, rótulo, chave do estado ligado/desligado ou None para ação)
BASE_KEYS = [('v', 'vídeo', 'video'), ('1', 'rosto', 'face'), ('2', 'malha', 'mesh')]
ACTION_KEYS = [('m', 'modo', None), ('n', 'nome', None), ('q', 'sair', None)]


def title(img, text):
    cv2.rectangle(img, (0, 0), (img.shape[1], 30), (40, 40, 40), -1)
    put_text(img, text, (10, 21), 0.6, (255, 255, 255), 1)


def square_roi(bbox, shape, margin: float = 0.35) -> tuple[int, int, int]:
    x1, y1, x2, y2 = bbox[:4]
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    side = int(min(max(x2 - x1, y2 - y1) * (1 + 2 * margin), shape[0], shape[1]))
    x0 = int(np.clip(cx - side / 2, 0, shape[1] - side))
    y0 = int(np.clip(cy - side / 2, 0, shape[0] - side))
    return x0, y0, side


def video_panel(frame: np.ndarray, boxes: list) -> np.ndarray:
    """O vídeo inteiro (na altura dos painéis) com um retângulo em cada rosto: (caixa, nome, conhecido)."""
    h, w = frame.shape[:2]
    k = PANEL / h
    panel = cv2.resize(frame, (int(round(w * k)), PANEL))
    for bbox, label, known in boxes:
        x1, y1, x2, y2 = (int(round(float(v) * k)) for v in bbox[:4])
        color = name_color(label) if known else (150, 150, 150)
        cv2.rectangle(panel, (x1, y1), (x2, y2), color, 2)
        if not label:
            continue
        (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 1)
        top = max(y1 - th - 8, 0)
        cv2.rectangle(panel, (x1, top), (x1 + tw + 8, top + th + 8), color, -1)
        put_text(panel, label, (x1 + 4, top + th + 3), 0.55, (0, 0, 0), 1)
    return panel


def whole_frame(frame: np.ndarray, msg: str) -> np.ndarray:
    """Sem rosto: mostra a imagem inteira, para ver que o vídeo está chegando."""
    panel = np.full((PANEL, PANEL, 3), 18, np.uint8)
    h, w = frame.shape[:2]
    k = PANEL / max(h, w)
    small = cv2.resize(frame, (int(w * k), int(h * k)))
    yo = (PANEL - small.shape[0]) // 2
    panel[yo : yo + small.shape[0], : small.shape[1]] = small
    put_text(panel, msg, (10, PANEL - 14), 0.6, (0, 200, 255))
    return panel


def _key_rows(keys: list[tuple], width: int) -> list[list[tuple]]:
    rows, row, x = [], [], 8
    for key, label, flag in keys:
        w = 18 + cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.4, 1)[0][0] + 10
        if x + w > width - 8 and row:
            rows.append(row)
            row, x = [], 8
        row.append((x, w, key, label, flag))
        x += w + 5
    if row:
        rows.append(row)
    return rows


def key_bar_height(keys: list[tuple]) -> int:
    return 6 + len(_key_rows(keys, PANEL)) * 22 + 10


def draw_key_bar(img: np.ndarray, keys: list[tuple], active: dict) -> None:
    rows = _key_rows(keys, img.shape[1])
    top = img.shape[0] - 6 - len(rows) * 22
    cv2.line(img, (8, top - 6), (img.shape[1] - 8, top - 6), (70, 70, 70), 1)
    for i, row in enumerate(rows):
        y = top + i * 22
        for x, w, key, label, flag in row:
            on = bool(flag and active.get(flag))
            border = (90, 200, 90) if on else (85, 85, 85)
            cv2.rectangle(img, (x, y), (x + w, y + 18), (35, 60, 35) if on else (30, 30, 30), -1)
            cv2.rectangle(img, (x, y), (x + w, y + 18), border, 1)
            cv2.rectangle(img, (x, y), (x + 16, y + 18), border, -1)  # a tecla em destaque
            put_text(img, key, (x + 4, y + 14), 0.45, (20, 20, 20) if on else (230, 230, 230), 1)
            put_text(img, label, (x + 21, y + 13), 0.4, (190, 240, 190) if on else (170, 170, 170), 1)


def _wrap(text: str, width: int, scale: float) -> list[str]:
    lines, line = [], ''
    for word in text.split():
        trial = f'{line} {word}'.strip()
        if cv2.getTextSize(trial, cv2.FONT_HERSHEY_SIMPLEX, scale, 1)[0][0] > width and line:
            lines.append(line)
            line = word
        else:
            line = trial
    return lines + ([line] if line else [])


COVERED = 0.5  # a partir daqui o rosto aparece como coberto
COVERED_COLOR = (0, 140, 255)  # laranja


def covered_bar(panel: np.ndarray, covered: float | None) -> None:
    """Faixa "rosto coberto (87%)" no pé do painel do rosto."""
    if covered is None or covered < COVERED:
        return
    cv2.rectangle(panel, (0, PANEL - 34), (PANEL - 1, PANEL - 1), COVERED_COLOR, -1)
    put_text(panel, f'rosto coberto ({covered:.0%})', (12, PANEL - 11), 0.65, (255, 255, 255), 2)


def _covered_badge(img: np.ndarray, covered: float | None) -> None:
    """Selo no título do painel (aparece mesmo com o painel do rosto escondido)."""
    if covered is None or covered < COVERED:
        return
    badge = f'rosto coberto {covered:.0%}'
    width = cv2.getTextSize(badge, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)[0][0]
    cv2.rectangle(img, (PANEL - width - 20, 4), (PANEL - 6, 26), COVERED_COLOR, -1)
    put_text(img, badge, (PANEL - width - 13, 20), 0.5, (255, 255, 255), 1)


def info_panel(header: str, views: list, presence, enroll_status: str, gallery_size: int,
               typing: dict | None, message: str, lab_lines: list[str], keys: list[tuple], active: dict,
               covered: float | None = None) -> np.ndarray:
    img = np.full((PANEL, PANEL, 3), 18, np.uint8)
    title(img, f'Reconhecimento{header}')
    _covered_badge(img, covered)
    y = 58
    if typing is not None:
        # digitando um nome (Enter salva, Esc cancela)
        cv2.rectangle(img, (10, 40), (PANEL - 10, 110), (0, 200, 255), 2)
        put_text(img, typing['prompt'], (20, 63), 0.5, (0, 200, 255))
        put_text(img, typing['text'] + '_', (20, 97), 0.9, (255, 255, 255), 2)
        y = 135
    elif not views:
        put_text(img, 'Nenhum rosto', (20, 80), 0.9, (90, 90, 90), 2)
        y = 115
    else:
        for view in views[:3]:
            color = name_color(view.title) if view.known else (150, 150, 150)
            put_text(img, view.title, (15, y + 6), 0.85, color, 2)
            put_text(img, f'{view.detail}  |  similaridade {view.sim:.2f}', (15, y + 28), 0.45, (170, 170, 170))
            y += 50
    put_text(img, f'No cômodo: {presence.text} ({presence.countdown})', (12, y), 0.55)
    y += 22
    # o estado de repouso ("Pronto para cadastrar") não aparece: só ofertas e mensagens do cadastro
    enroll_lines = [] if enroll_status == READY else _wrap(f'Cadastro: {enroll_status}', PANEL - 24, 0.45)[:3]
    for line in enroll_lines:
        put_text(img, line, (12, y), 0.45, (170, 210, 255))
        y += 17
    if message:
        for line in _wrap(message, PANEL - 24, 0.45)[:2]:
            put_text(img, line, (12, y), 0.45, (0, 200, 255))
            y += 17
    put_text(img, f'IDs na galeria: {gallery_size}', (12, y + 6), 0.55)
    y += 30
    limit = PANEL - key_bar_height(keys)
    step = 15 if len(lab_lines) > 7 else 17
    for line in lab_lines:
        if y > limit:
            break
        put_text(img, line, (12, y), 0.42, (120, 220, 255))
        y += step
    draw_key_bar(img, keys, active)
    return img
