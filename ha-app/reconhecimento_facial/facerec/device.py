"""Onde rodam os modelos de rosto: processador, placa de vídeo ou NPU, pelo OpenVINO.

Só os que procuram e reconhecem rostos, que rodam o tempo todo. Se o dispositivo falhar, o modelo volta sozinho ao
processador. Duas proteções a mais, escolhidas por quem usa (no App, vêm desligadas):
- `check`: a primeira resposta de cada tamanho de imagem, e depois uma a cada `RECHECK`, é comparada com a do processador.
- `spare`: o modelo do processador fica pronto na memória. Sem isso, ele só é carregado na hora de conferir ou de assumir.

A entrada tem sempre tamanho fixo (`reshape`): com o tamanho variável dos arquivos dos modelos, o OpenVINO 2025.4 dava
respostas erradas, sem nenhum erro, em placas Intel antigas (openvino#36831). Nelas o driver também importa: ver o Dockerfile.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from functools import partial
from typing import Any

import numpy as np

from .i18n import t
from .database import Database
from .log import error_text, log

CPU = 'cpu'
RECHECK = 500  # respostas entre uma conferência e outra
NAMES = {CPU: t('processador'), 'gpu': t('placa de vídeo Intel'), 'nvidia': t('placa de vídeo NVIDIA'), 'npu': 'NPU'}
MAX_DIFFERENCE = 0.1  # da maior resposta do processador; a NPU, que só faz contas de 16 bits, chega a ~0,06 e acerta os mesmos nomes


def find_device(choice: str, core: Any) -> str | None:
    """Nome do dispositivo no OpenVINO (None: este computador não tem)."""
    if choice == 'npu':
        return next((d for d in core.available_devices if d.startswith('NPU')), None)
    brand = 'NVIDIA' if choice == 'nvidia' else 'Intel'
    return next((d for d in core.available_devices
                 if d.startswith('GPU') and brand in core.get_property(d, 'FULL_DEVICE_NAME')), None)


class DeviceSession:
    """No lugar da sessão do onnxruntime, com o mesmo `run`. As câmeras podem chamar ao mesmo tempo: uma espera a outra."""

    def __init__(self, original: Any, model_path: str, device: str, core: Any, check: bool = True,
                 load: Callable[[], Any] | None = None) -> None:
        """`original`: o modelo no processador; None: `load` o carrega quando for preciso."""
        self.original, self.path, self.device, self.core = original, model_path, device, core
        self.check, self.load = check, load
        self.requests: dict[tuple, Any] = {}  # tamanho da entrada -> modelo pronto
        self.failed = ''  # por que voltou ao processador
        self.answers = 0
        self._lock, self._loading = threading.Lock(), threading.Lock()

    def run(self, names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        if self.failed:
            return self.processor().run(names, feeds)
        [blob] = feeds.values()
        try:
            with self._lock:
                request = self.requests.get(blob.shape)
                new = request is None
                if request is None:
                    request = self.requests[blob.shape] = self._compile(blob.shape)
                found = self._infer(request, names, blob)
                self.answers += 1
                check = self.check and (new or self.answers % RECHECK == 0)
            return self._checked(found, names, feeds) if check else found
        except Exception as e:  # noqa: BLE001 - driver com problema: o processador continua
            return self._give_up(f'{type(e).__name__}: {str(e)[:150]}', names, feeds)

    def processor(self, keep: bool = True) -> Any:
        """O modelo no processador. Se ele não estava pronto, `keep` diz se fica na memória depois de carregado."""
        with self._loading:  # com duas câmeras, só uma carrega
            if self.original is not None or self.load is None:
                return self.original
            session = self.load()
            if keep:
                self.original = session
            return session

    def _compile(self, shape: tuple) -> Any:
        model = self.core.read_model(self.path)
        model.reshape(list(shape))
        return self.core.compile_model(model, self.device, options(self.device)).create_infer_request()

    def _checked(self, found: list[np.ndarray], names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        expected = self.processor(keep=False).run(names, feeds)
        gap = max(difference(a, b) for a, b in zip(expected, found, strict=True))
        if not gap <= MAX_DIFFERENCE:  # também recusa NaN
            return self._give_up(t('resposta {gap:.0f}% diferente da do processador', gap=100 * gap), names, feeds)
        return found

    @staticmethod
    def _infer(request: Any, names: list[str], blob: np.ndarray) -> list[np.ndarray]:
        request.infer({0: blob})
        return [np.array(request.get_tensor(name).data, np.float32) for name in names]

    def _give_up(self, reason: str, names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        if not self.failed:  # com duas câmeras, a outra pode ter visto a mesma falha
            log(t('Modelo de volta ao processador: {reason}', reason=reason))
        self.failed, self.requests = reason, {}
        return self.processor().run(names, feeds)


def options(device: str) -> dict[str, str]:
    """A placa de vídeo faz contas de 16 bits se ninguém pedir 32: mais rápida, mas com respostas um pouco diferentes.
    Com `GPU_QUEUE_THROTTLE` baixo, o processador dorme enquanto a espera, no lugar de ficar perguntando."""
    card = {'INFERENCE_PRECISION_HINT': 'f32', 'GPU_QUEUE_THROTTLE': 'LOW'} if device.startswith('GPU') else {}
    return {'PERFORMANCE_HINT': 'LATENCY', **card}


def difference(expected: np.ndarray, found: np.ndarray) -> float:
    """Maior diferença entre duas respostas, em relação à maior esperada (no mínimo 1: numa foto sem rosto todas as
    notas são quase zero, e qualquer arredondamento pareceria enorme)."""
    return float(np.abs(expected - found).max() / max(float(np.abs(expected).max()), 1.0)) if expected.size else 0.0


class Devices:
    """O dispositivo em uso, trocado com o programa aberto."""

    def __init__(self, choice: str = CPU, check: bool = True, spare: bool = True) -> None:
        self.choice, self.check, self.spare = CPU, check, spare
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
                return t('Este computador não tem {wanted} para os modelos: continua em {current}', wanted=NAMES[choice], current=NAMES[self.choice])
        self.choice = choice
        self.place(models)
        return t('Modelos em: {device}', device=NAMES[choice])

    def toggle(self, models: Iterable[Any]) -> str:
        return self.choose(CPU if self.choice != CPU else self.wanted, models)

    def place(self, models: Iterable[Any]) -> None:
        """Põe no dispositivo em uso os modelos que ainda não estão nele."""
        for model in models:
            model = getattr(model, 'detector', model)  # o detector fica dentro do que ajusta a escala
            session = getattr(model, 'session', None)
            path = getattr(model, 'model_path', None) or getattr(model, '_model_path', None)
            if session is None or not isinstance(path, str):
                continue
            if self.choice == CPU:
                model.session = session.processor() if isinstance(session, DeviceSession) else session
            elif getattr(session, 'device', None) != self.name:
                original = session.original if isinstance(session, DeviceSession) else session
                model.session = self.session(original if self.spare else None, path, partial(processor_session, path))

    def session(self, original: Any, path: str, load: Callable[[], Any]) -> DeviceSession:
        return DeviceSession(original, path, str(self.name), self.core, self.check, load)


def processor_session(path: str) -> Any:
    """O modelo no processador, como o uniface o abre."""
    from uniface.onnx_utils import create_onnx_session

    return create_onnx_session(path)


def warm_up(models: Iterable[Any]) -> None:
    """Uma imagem de ruído em cada modelo: ele é preparado agora (e conferido, com `check`), e não com alguém na câmera."""
    noise = np.random.default_rng(0).integers(0, 256, (720, 1280, 3), np.uint8)
    for model in models:
        if hasattr(model, 'detect'):
            model.detect(noise)
        else:
            model.get_embedding(np.ascontiguousarray(noise[:112, :112]))


TRIAL = 'testing_card'  # no banco do App


def start_on_card(wanted: bool, models: Iterable[Any], database: Database, check: bool = False, spare: bool = False) -> Devices | None:
    """Liga a placa de vídeo na partida do App. None: vale o processador.

    O banco do App guarda uma marca só durante o teste da placa. Se ela já está lá, o driver derrubou o App na partida
    anterior: sem isso, o Home Assistant o reiniciaria para sempre. Desligar a opção apaga a marca.
    """
    if not wanted:
        if database.get(TRIAL):
            database.set(**{TRIAL: None})
        return None
    if database.get(TRIAL):
        log(t('Placa de vídeo não usada: o App parou enquanto a testava, na partida anterior. Para testar de novo, desligue e ligue a opção'))
        return None
    models = list(models)
    devices = Devices(check=check, spare=spare)
    try:
        database.set(**{TRIAL: True})  # só segue depois de estar no disco
        text = devices.choose('gpu', models)
        warm_up(models)
        log(t('{text}. Conferência das respostas: {check}. Modelos de reserva no processador: {spare}', text=text, check=t('ligada') if check else t('desligada'),
              spare=t('prontos na memória') if spare else t('só se a placa falhar')))
    except Exception as e:  # noqa: BLE001 - sem a placa, o processador
        log(t('Placa de vídeo não usada: {error}: {e}', error=type(e).__name__, e=str(e)[:150]))
        devices.choose(CPU, models)
    try:
        database.set(**{TRIAL: None})
    except OSError as e:
        log(error_text(t('apagar a marca do teste da placa'), e) or '')
    return devices if devices.choice != CPU else None
