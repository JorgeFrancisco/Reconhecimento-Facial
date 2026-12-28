"""Imagem do stream principal como sai da placa de vídeo (nv12), convertida para BGR só onde é usada.

O nv12 tem o brilho de cada pixel e uma cor a cada 2x2, que é tudo o que a câmera manda: ocupa metade do
BGR, com a mesma resolução. Converter a imagem inteira, para usar só o rosto de vez em quando, era boa parte
da CPU do vídeo. A conversão é a mesma do ffmpeg, com o padrão de cor que ele informa para cada câmera.
"""

from __future__ import annotations

import functools

import cv2
import numpy as np

FACE_MARGIN = 3.0  # folga convertida em volta do rosto, em lados dele: a prova de vida usa até 4 lados ao todo
# peso do vermelho e do azul no brilho, pelo nome do padrão no ffmpeg; os outros usam o do BT.601, como nele
RED_BLUE = {'bt709': (0.2126, 0.0722), 'bt2020nc': (0.2627, 0.0593), 'bt2020c': (0.2627, 0.0593)}
BT601 = (0.299, 0.114)


@functools.lru_cache(maxsize=8)
def color_matrix(full_range: bool, space: str) -> np.ndarray:
    """Matriz 3x4 de (Y, U, V) para (B, G, R)."""
    red, blue = RED_BLUE.get(space, BT601)
    green = 1 - red - blue
    light, color, black = (1.0, 1.0, 0.0) if full_range else (255 / 219, 255 / 224, 16.0)
    v_red, u_blue = 2 * (1 - red) * color, 2 * (1 - blue) * color
    u_green, v_green = -u_blue * blue / green, -v_red * red / green
    trim = 0.45  # o ffmpeg corta a parte decimal, e o OpenCV arredonda
    rows = [(u_blue, 0.0), (u_green, v_green), (0.0, v_red)]
    return np.array([[light, u, v, -light * black - 128 * (u + v) - trim] for u, v in rows], np.float32)


class CompactImage:
    """Uma imagem nv12 com a cara de uma imagem BGR: `shape` igual, e as partes pedidas em BGR."""

    def __init__(self, data, width: int, height: int, full_range: bool = False, space: str = '') -> None:
        raw = np.frombuffer(data, np.uint8)
        self.light = raw[: width * height].reshape(height, width)
        self.color = raw[width * height :].reshape(height // 2, width // 2, 2)
        self.shape = (height, width, 3)
        self._matrix = color_matrix(full_range, space)
        self._canvas: np.ndarray | None = None

    @staticmethod
    def size(width: int, height: int) -> int:
        """Bytes de uma imagem (largura e altura pares, como o ffmpeg entrega)."""
        return width * height * 3 // 2

    def _bgr(self, light: np.ndarray, color: np.ndarray) -> np.ndarray:
        return cv2.transform(cv2.merge([light, color[..., 0], color[..., 1]]), self._matrix)

    def crop(self, x1: int, y1: int, x2: int, y2: int) -> np.ndarray:
        """Esse pedaço em BGR (x2 e y2 de fora, como num recorte do numpy)."""
        left, top = x1 // 2, y1 // 2
        color = self.color[top : (y2 + 1) // 2, left : (x2 + 1) // 2].repeat(2, axis=0).repeat(2, axis=1)
        color = color[y1 - 2 * top : y2 - 2 * top, x1 - 2 * left : x2 - 2 * left]
        return self._bgr(self.light[y1:y2, x1:x2], color)

    def around(self, bbox) -> np.ndarray:
        """Imagem BGR do tamanho da inteira, mas só com o rosto e a volta dele: o resto fica preto."""
        height, width = self.shape[:2]
        x1, y1, x2, y2 = (float(v) for v in bbox[:4])
        margin = FACE_MARGIN * max(x2 - x1, y2 - y1)
        x1, y1 = max(0, int(x1 - margin)), max(0, int(y1 - margin))
        x2, y2 = min(width, int(x2 + margin) + 1), min(height, int(y2 + margin) + 1)
        if self._canvas is None:
            self._canvas = np.zeros(self.shape, np.uint8)
        if x2 > x1 and y2 > y1:
            self._canvas[y1:y2, x1:x2] = self.crop(x1, y1, x2, y2)
        return self._canvas

    def full(self) -> np.ndarray:
        return self.crop(0, 0, self.shape[1], self.shape[0])

    def sample(self, step: int) -> np.ndarray:
        """Um pixel a cada `step` (par), em BGR."""
        light = self.light[::step, ::step]
        color = self.color[:: step // 2, :: step // 2]
        return self._bgr(np.ascontiguousarray(light), np.ascontiguousarray(color[: light.shape[0], : light.shape[1]]))


def crop_of(image, x1: int, y1: int, x2: int, y2: int) -> np.ndarray:
    return image.crop(x1, y1, x2, y2) if isinstance(image, CompactImage) else image[y1:y2, x1:x2]


def around_face(image, bbox) -> np.ndarray:
    return image.around(bbox) if isinstance(image, CompactImage) else image


def whole(image) -> np.ndarray | None:
    return image.full() if isinstance(image, CompactImage) else image
