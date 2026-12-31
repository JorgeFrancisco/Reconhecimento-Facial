"""Onde rodam os modelos de rosto no programa do computador: processador, placa de vídeo ou NPU, pelo OpenVINO.

Só os que procuram e reconhecem rostos, que rodam o tempo todo. A primeira resposta de cada tamanho de imagem é
comparada com a do processador: se diferir demais, ou se o dispositivo falhar, o modelo volta sozinho a ele.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import numpy as np

from facerec.log import log

CPU = 'cpu'
NAMES = {CPU: 'processador', 'gpu': 'placa de vídeo Intel', 'nvidia': 'placa de vídeo NVIDIA', 'npu': 'NPU'}
MAX_DIFFERENCE = 0.1  # da maior resposta do processador; a NPU, que só faz contas de 16 bits, chega a ~0,06 e acerta os mesmos nomes


def find_device(choice: str, core: Any) -> str | None:
    """Nome do dispositivo no OpenVINO (None: este computador não tem)."""
    if choice == 'npu':
        return next((d for d in core.available_devices if d.startswith('NPU')), None)
    brand = 'NVIDIA' if choice == 'nvidia' else 'Intel'
    return next((d for d in core.available_devices
                 if d.startswith('GPU') and brand in core.get_property(d, 'FULL_DEVICE_NAME')), None)


class DeviceSession:
    """No lugar da sessão do onnxruntime, com o mesmo `run`."""

    def __init__(self, original: Any, model_path: str, device: str, core: Any) -> None:
        self.original, self.path, self.device, self.core = original, model_path, device, core
        self.requests: dict[tuple, Any] = {}  # tamanho da entrada -> modelo pronto
        self.failed = ''  # por que voltou ao processador

    def run(self, names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        if self.failed:
            return self.original.run(names, feeds)
        [blob] = feeds.values()
        try:
            request = self.requests.get(blob.shape)
            if request is None:
                return self._first(names, feeds, blob)
            return self._infer(request, names, blob)
        except Exception as e:  # noqa: BLE001 - driver com problema: o processador continua
            return self._give_up(f'{type(e).__name__}: {str(e)[:150]}', names, feeds)

    def _first(self, names: list[str], feeds: dict[str, np.ndarray], blob: np.ndarray) -> list[np.ndarray]:
        model = self.core.read_model(self.path)
        model.reshape(list(blob.shape))
        request = self.core.compile_model(model, self.device, options(self.device)).create_infer_request()
        expected, found = self.original.run(names, feeds), self._infer(request, names, blob)
        gap = max(difference(a, b) for a, b in zip(expected, found, strict=True))
        if not gap <= MAX_DIFFERENCE:  # também recusa NaN
            return self._give_up(f'resposta {100 * gap:.0f}% diferente da do processador', names, feeds)
        self.requests[blob.shape] = request
        return found

    @staticmethod
    def _infer(request: Any, names: list[str], blob: np.ndarray) -> list[np.ndarray]:
        request.infer({0: blob})
        return [np.array(request.get_tensor(name).data, np.float32) for name in names]

    def _give_up(self, reason: str, names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        self.failed, self.requests = reason, {}
        log(f'Modelo de volta ao processador: {reason}')
        return self.original.run(names, feeds)


def options(device: str) -> dict[str, str]:
    """A placa de vídeo faz contas de 16 bits se ninguém pedir 32: mais rápida, mas com respostas um pouco diferentes."""
    return {'PERFORMANCE_HINT': 'LATENCY', **({'INFERENCE_PRECISION_HINT': 'f32'} if device.startswith('GPU') else {})}


def difference(expected: np.ndarray, found: np.ndarray) -> float:
    """Maior diferença entre duas respostas, em relação à maior esperada (no mínimo 1: numa foto sem rosto todas as
    notas são quase zero, e qualquer arredondamento pareceria enorme)."""
    return float(np.abs(expected - found).max() / max(float(np.abs(expected).max()), 1.0)) if expected.size else 0.0


class Devices:
    """O dispositivo em uso, trocado com o programa aberto."""

    def __init__(self, choice: str = CPU) -> None:
        self.choice = CPU
        self.wanted = 'gpu' if choice == CPU else choice  # para onde a tecla "g" vai
        self.core: Any = None
        self.name: str | None = None

    def choose(self, choice: str, models: Iterable[Any]) -> str:
        """Passa os modelos para outro dispositivo. Devolve o que dizer na tela."""
        if choice != CPU:
            if self.core is None:
                import openvino

                self.core = openvino.Core()
            self.name = find_device(choice, self.core)
            if self.name is None:
                return f'Este computador não tem {NAMES[choice]} para os modelos: continua em {NAMES[self.choice]}'
        self.choice = choice
        self.place(models)
        return f'Modelos em: {NAMES[choice]}'

    def toggle(self, models: Iterable[Any]) -> str:
        return self.choose(CPU if self.choice != CPU else self.wanted, models)

    def place(self, models: Iterable[Any]) -> None:
        """Põe no dispositivo em uso os modelos que ainda não estão nele."""
        for model in models:
            model = getattr(model, 'detector', model)  # o detector fica dentro do que ajusta a escala
            session = getattr(model, 'session', None)
            path = getattr(model, 'model_path', None) or getattr(model, '_model_path', None)
            original = getattr(session, 'original', session)
            if original is None or not isinstance(path, str):
                continue
            if self.choice == CPU:
                model.session = original
            elif getattr(session, 'device', None) != self.name:
                model.session = DeviceSession(original, path, str(self.name), self.core)
