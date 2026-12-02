"""Carga dos modelos do uniface com uso de CPU limitado.

Os imports do uniface ficam dentro das funções: eles precisam acontecer depois de
`limit_cpu`, para que as sessões ONNX nasçam com o limite de threads.
"""

from __future__ import annotations

import cv2
import onnxruntime as ort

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


def load_detector(input_size: int):
    """RetinaFace MNET_025: 320 px leva ~7 ms (webcam); 640 px acha rostos pequenos (sala inteira)."""
    from uniface import RetinaFace
    from uniface.constants import RetinaFaceWeights

    return RetinaFace(
        model_name=RetinaFaceWeights.MNET_025, input_size=(input_size, input_size), confidence_threshold=0.6
    )


def load_recognizer():
    from uniface import ArcFace

    return ArcFace()


def load_mesher():
    """FaceMesh de 478 pontos e a função que desenha a malha."""
    from uniface import FaceMesh
    from uniface.constants import FaceMeshWeights
    from uniface.draw import draw_mesh

    return FaceMesh(model_name=FaceMeshWeights.V2_478), draw_mesh
