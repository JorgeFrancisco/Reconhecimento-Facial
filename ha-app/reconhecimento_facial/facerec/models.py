"""Carga dos modelos do uniface com uso de CPU limitado.

Os imports do uniface ficam dentro das funções: eles precisam acontecer depois de
`limit_cpu`, para que as sessões ONNX nasçam com o limite de threads.
"""

from __future__ import annotations

from functools import partial

import numpy as np

import cv2
import onnxruntime as ort

from .i18n import t
from .device import Devices, DeviceSession
from .gallery import EmbeddingModel
from .log import error_text, log

_ORIGINAL_SESSION_OPTIONS = ort.SessionOptions


def limit_cpu(threads: int) -> None:
    """Limita as threads do onnxruntime e do OpenCV e desliga a espera ativa.

    Por padrão cada sessão ONNX usa todos os núcleos e deixa as threads girando entre
    inferências, o que satura a CPU. O uniface não expõe SessionOptions, então a fábrica
    é trocada antes de criar os modelos.
    """

    def options() -> ort.SessionOptions:
        opts = _ORIGINAL_SESSION_OPTIONS()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = 1
        opts.add_session_config_entry('session.intra_op.allow_spinning', '0')
        opts.add_session_config_entry('session.inter_op.allow_spinning', '0')
        return opts

    ort.SessionOptions = options
    cv2.setNumThreads(threads)


REFINE_SIZE = 320  # entrada do detector do recorte do principal: o rosto ocupa boa parte dele
DETECTORS = ('scrfd', 'retinaface')  # opção `detector`
MIN_CONFIDENCE = 0.6  # na escala do RetinaFace
# Nota do SCRFD -> nota do RetinaFace com a mesma quantidade de alarmes falsos (6.054 fotos). As regras do
# App (mínimo para analisar, cadastrar...) são uma só, nesta escala; um modelo novo precisa da tabela dele.
SCRFD_SCALE = ((0.0, 0.358, 0.398, 0.442, 0.492, 0.528, 0.59, 1.0), (0.0, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99, 1.0))
WIDE = 16 / 9  # proporção das câmeras de rede (o principal e o secundário esticado)


def detector_shape(input_size: int, aspect: float = 1.0) -> tuple[int, int]:
    """Entrada do detector (largura, altura) para imagens na proporção `aspect`.

    A imagem é encaixada na entrada mantendo a proporção; numa entrada quadrada, uma imagem 16:9
    ocupa só 56% dela e o resto é faixa preta, que custa o mesmo para processar. A altura vira
    múltiplo de 32 (exigência do modelo) e a resolução no rosto é a mesma da entrada quadrada.
    """
    height = min(input_size, int(np.ceil(input_size / aspect / 32) * 32)) if aspect > 1 else input_size
    return input_size, height


class ScaledDetector:
    """Detector com a confiança convertida para a escala que o App usa."""

    def __init__(self, detector, scale: tuple) -> None:
        self.detector, self.scale = detector, scale

    def detect(self, image: np.ndarray) -> list:
        faces = self.detector.detect(image)
        for face in faces:
            face.confidence = float(np.interp(face.confidence, *self.scale))
        return faces


def load_detector(input_size: int, aspect: float = 1.0, model: str = DETECTORS[0]):
    """O modelo escolhido. Se o SCRFD não carregar (é baixado na primeira vez), vale o RetinaFace."""
    if model == 'retinaface':
        return load_retinaface(input_size, aspect)
    if model != 'scrfd':
        log(t('Modelo de detecção "{model}" não existe: usando scrfd', model=model))
    try:
        return load_scrfd(input_size, aspect)
    except Exception as e:  # noqa: BLE001 - sem o modelo novo, o App segue com o anterior
        if (text := error_text(t('carregar o detector SCRFD, usando o RetinaFace'), e)) is not None:
            log(text)
        return load_retinaface(input_size, aspect)


def load_scrfd(input_size: int, aspect: float = 1.0) -> ScaledDetector:
    """SCRFD 500M: acha mais rostos de perfil que o RetinaFace, com um pouco menos de CPU."""
    from uniface import SCRFD
    from uniface.constants import SCRFDWeights

    minimum = float(np.interp(MIN_CONFIDENCE, SCRFD_SCALE[1], SCRFD_SCALE[0]))
    detector = SCRFD(model_name=SCRFDWeights.SCRFD_500M_KPS, input_size=detector_shape(input_size, aspect),
                     confidence_threshold=minimum)
    return ScaledDetector(detector, SCRFD_SCALE)


def load_retinaface(input_size: int, aspect: float = 1.0):
    """RetinaFace MNET_025: 320 px leva ~7 ms (webcam); 640 px acha rostos pequenos (ambiente inteiro).

    Com `aspect` > 1 (câmera 16:9), a entrada é retangular (640x384): os mesmos rostos com ~40%
    menos tempo (medido nas imagens do Escritório).
    """
    from uniface import RetinaFace
    from uniface.common import generate_anchors
    from uniface.constants import RetinaFaceWeights

    width, height = detector_shape(input_size, aspect)
    detector = RetinaFace(model_name=RetinaFaceWeights.MNET_025, input_size=(width, height),
                          confidence_threshold=MIN_CONFIDENCE)
    if width != height:
        # a biblioteca gera as âncoras com largura e altura trocadas (só aparece fora do quadrado:
        # rostos repetidos e caixas no lugar errado); aqui vão na ordem que ela de fato usa
        detector._priors = generate_anchors(image_size=(height, width))
    return detector


def recognizer_model() -> EmbeddingModel:
    """Identificação do modelo de `load_recognizer` (nome e hash dos pesos), gravada com a galeria."""
    from uniface.constants import MODEL_REGISTRY, ArcFaceWeights

    weights = ArcFaceWeights.MNET
    return EmbeddingModel(f'{weights.value}:{MODEL_REGISTRY[weights].sha256[:12]}', 512)


def load_recognizer():
    from uniface import ArcFace
    from uniface.constants import ArcFaceWeights

    return ArcFace(model_name=ArcFaceWeights.MNET)


def face_crop(frame: np.ndarray, landmarks) -> np.ndarray:
    """O rosto alinhado, do jeito que os modelos de reconhecimento recebem (112x112)."""
    from uniface.face_utils import face_alignment

    return face_alignment(frame, landmarks, image_size=(112, 112))[0]


def second_recognizer_model() -> EmbeddingModel:
    from uniface.constants import MODEL_REGISTRY, ArcFaceWeights

    weights = ArcFaceWeights.RESNET
    return EmbeddingModel(f'{weights.value}:{MODEL_REGISTRY[weights].sha256[:12]}', 512)


class OpenVinoSession:
    """O modelo no processador pelo OpenVINO, com o `run` da sessão do onnxruntime."""

    def __init__(self, core, path: str, shape: list[int], threads: int) -> None:
        model = core.read_model(path)
        model.reshape(shape)
        self.request = core.compile_model(model, 'CPU', {'PERFORMANCE_HINT': 'LATENCY',
                                                         'INFERENCE_NUM_THREADS': threads}).create_infer_request()

    def run(self, names: list[str], feeds: dict[str, np.ndarray]) -> list[np.ndarray]:
        [blob] = feeds.values()
        self.request.infer({0: blob})
        return [np.array(self.request.get_tensor(name).data, np.float32) for name in names]


def load_second_recognizer(threads: int, devices: Devices | None = None):
    """ArcFace ResNet-50 (174 MB, baixado na primeira vez): função que recebe o `face_crop` e devolve o embedding.

    Pelo OpenVINO: num Celeron J4125, 1,0 s por rosto (2,5 s no onnxruntime), e 0,15 s na placa de vídeo (`devices`).
    """
    import openvino as ov
    from uniface.constants import ArcFaceWeights
    from uniface.model_store import verify_model_weights

    path = verify_model_weights(ArcFaceWeights.RESNET)
    core, shape = ov.Core(), [1, 3, 112, 112]
    session: OpenVinoSession | DeviceSession
    if devices is None:
        session = OpenVinoSession(core, path, shape, threads)
    else:
        load = partial(OpenVinoSession, core, path, shape, threads)
        session = devices.session(load() if devices.spare else None, path, load)
    names = [core.read_model(path).output(0).any_name]

    def embed(crop: np.ndarray) -> np.ndarray:
        rgb = np.ascontiguousarray(crop[:, :, ::-1], np.float32)
        raw = session.run(names, {'': ((rgb - 127.5) / 127.5).transpose(2, 0, 1)[None]})[0].ravel()
        return raw / max(float(np.linalg.norm(raw)), 1e-9)

    return embed


def face_embedding(recognizer, frame: np.ndarray, landmarks) -> tuple[np.ndarray, float]:
    """Embedding normalizado do rosto e o tamanho do vetor antes disso (cai quando o rosto está borrado)."""
    raw = np.asarray(recognizer.get_embedding(frame, landmarks)).ravel()
    norm = float(np.linalg.norm(raw))
    return (raw / norm if norm > 0 else raw), norm


def load_mesher():
    """FaceMesh de 478 pontos e a função que desenha a malha."""
    from uniface import FaceMesh
    from uniface.constants import FaceMeshWeights
    from uniface.draw import draw_mesh

    return FaceMesh(model_name=FaceMeshWeights.V2_478), draw_mesh
