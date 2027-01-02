"""Qualidade do rosto: nota da foto, rosto de frente e filtro para o aprendizado."""

from __future__ import annotations

import threading
import time
from typing import TYPE_CHECKING

import cv2
import numpy as np

from ..gallery import MIN_PHOTO_SCORE, PHOTO_IMPROVEMENT
from ..i18n import t
from ..log import error_text, log
from ..render import TILE, square_crop, to_jpeg

if TYPE_CHECKING:  # só para os tipos: em uso, cada modelo é importado na primeira vez
    from uniface import EDifFIQA, FaceAttribNet, FairFace, FaceMesh, HeadPose
    from uniface.spoofing import MiniFASNet

GOOD_PHOTO_SCORE = 400.0  # foto boa: as boas ficam entre 400 e 800
LEARN_MIN_QUALITY = 0.35  # eDifFIQA mínimo para aprender (padrão da opção learn_min_quality; 0,75 ou mais = ótima)
MIN_LIVE = 0.8  # probabilidade (MiniFASNet) a partir da qual é rosto de verdade, não foto ou tela
MIN_SURROUNDINGS = 1.8  # imagem / rosto: com menos que isso, a borda do celular fica de fora e a tela passa por rosto
LIVE_RETRY = 600.0  # s até tentar carregar a prova de vida de novo, se falhou (ex.: sem internet para baixar)
# métodos do QualityModels que rodam modelos (podem rodar em várias câmeras ao mesmo tempo, ver together.py)
MODEL_METHODS = ('angles', 'live', 'is_child', 'covered', 'photo_score', 'face_quality', 'learn_check')
# cada olho nos 478 pontos da malha: os dois cantos e o centro da íris
EYES = ((33, 133, 468), (362, 263, 473))
# altura da íris em relação à linha dos cantos, em larguras do olho (positivo = abaixo). Medido em 2.500 rostos
# de frente (29/12/2026): 95% dos que olham para a câmera ficam abaixo de -0,028; dos que olham para
# baixo (20 graus ou mais), 2 em cada 3 passam de -0,036. Os outros não dá para separar por aqui
IRIS_AHEAD, IRIS_DOWN = -0.035, -0.005
LOOKING_DOWN = 0.1  # peso da foto de quem olha para baixo: quase descarta, como piscando
COVERED = 0.5  # probabilidade (FaceAttribNet) a partir da qual o rosto conta como coberto (máscara, mão na boca)


def face_side(face) -> float:
    x1, y1, x2, y2 = face.bbox[:4]
    return float(max(x2 - x1, y2 - y1))


def too_close(frame: np.ndarray, face) -> bool:
    """O rosto enche a imagem: a prova de vida não vê o que há em volta dele e não vale.

    Medido com foto e vídeo no celular, na webcam (27/12/2026): com a imagem até 1,7 vez o rosto, a tela às
    vezes passou por rosto de verdade; acima disso, nunca. O rosto real, na distância normal, fica de 2 para cima.
    """
    x1, y1, x2, y2 = face.bbox[:4]
    height, width = frame.shape[:2]
    return bool(height < MIN_SURROUNDINGS * (y2 - y1) or width < MIN_SURROUNDINGS * (x2 - x1))


def is_frontal(face) -> bool:
    """Rosto razoavelmente de frente (olhos afastados e nariz no meio)."""
    points = np.asarray(face.landmarks)[:5]
    left_eye, right_eye, nose = points[0], points[1], points[2]
    eye_distance = abs(right_eye[0] - left_eye[0])
    width = face.bbox[2] - face.bbox[0]
    if width <= 0 or eye_distance < 0.28 * width:
        return False
    return abs(nose[0] - (left_eye[0] + right_eye[0]) / 2) < 0.35 * eye_distance


def face_sharpness(gray: np.ndarray) -> float:
    """Nitidez (0 a 1) do rosto em cinza, reduzido a 112 px: a mesma escala para rostos grandes e pequenos."""
    standard = cv2.resize(gray, (112, 112), interpolation=cv2.INTER_AREA)
    return float(min(cv2.Laplacian(standard, cv2.CV_64F).var() / 400.0, 1.0))


def sharpness_of(frame: np.ndarray, face) -> float:
    """Nitidez do rosto no quadro (0 se ele ficou fora da imagem)."""
    x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
    region = frame[max(0, y1) : max(0, y2), max(0, x1) : max(0, x2)]
    return face_sharpness(cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)) if region.size else 0.0


def face_score(frame: np.ndarray, face) -> float:
    """Nota da imagem do rosto (0 a 1000). Cada critério vale de 0 a 1 e eles se multiplicam:
    se QUALQUER um for ruim (borrada, escura, estourada, de lado), a foto toda fica ruim."""
    x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
    side = max(x2 - x1, y2 - y1)
    region = frame[max(0, y1) : max(0, y2), max(0, x1) : max(0, x2)]
    if region.size == 0 or side < 8:
        return 0.0
    gray = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    center = gray[int(h * 0.25) : int(h * 0.8), int(w * 0.2) : int(w * 0.8)]  # olhos, nariz e boca, sem fundo
    if center.size == 0:
        return 0.0
    # tamanho: cresce até ~100 px e para (rosto grande e borrado não vence mais)
    size = min(side / 100.0, 1.0) ** 0.5
    sharpness = face_sharpness(gray)
    # luz no centro do rosto: ideal perto de 150; cai rápido para escuro ou estourado
    mean = float(center.mean())
    light = float(np.exp(-(((mean - 150.0) / 60.0) ** 2))) * max(0.0, 1.0 - 4.0 * float((center > 240).mean()))
    contrast = min(float(center.std()) / 40.0, 1.0)
    # de frente: olhos bem afastados e nariz no meio deles
    points = np.asarray(face.landmarks)[:5]
    eye_distance = abs(points[1][0] - points[0][0])
    width = max(x2 - x1, 1)
    opening = min(eye_distance / (0.38 * width), 1.0)
    offset = abs(points[2][0] - (points[0][0] + points[1][0]) / 2) / max(eye_distance, 1.0)
    frontal = opening * max(0.0, 1.0 - offset / 0.5)
    return float(1000.0 * size * sharpness**1.5 * light**1.5 * contrast * frontal * float(face.confidence))


def gaze_factor(head_pose, frame: np.ndarray, face) -> tuple[float, float, float]:
    """1.0 olhando para a câmera; cai rápido olhando para baixo ou para os lados.

    Os ângulos são medidos em relação à câmera, então olhar para ela dá perto de zero
    mesmo com a câmera no alto. pitch positivo = olhando para baixo.
    """
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
    m = int(max(x2 - x1, y2 - y1) * 0.15)
    crop = frame[max(0, y1 - m) : min(h, y2 + m), max(0, x1 - m) : min(w, x2 + m)]
    if crop.size == 0:
        return 0.0, 0.0, 0.0
    pose = head_pose.estimate(crop)
    factor = float(np.exp(-((pose.yaw / 25.0) ** 2)) * np.exp(-(((pose.pitch + 5.0) / 18.0) ** 2)))
    return factor, pose.pitch, pose.yaw


def iris_height(points: np.ndarray) -> float:
    """Altura média das íris em relação à linha dos cantos dos olhos (positivo = abaixo dela).

    A linha acompanha a cabeça inclinada para o ombro. Mede o olhar, que o ângulo da cabeça não vê:
    quem lê na tela embaixo da câmera fica com a cabeça reta e os olhos para baixo.
    """
    heights = []
    for start, end, iris in EYES:
        a, b, center = points[start][:2], points[end][:2], points[iris][:2]
        dx, dy = float(b[0] - a[0]), float(b[1] - a[1])
        width = max(float(np.hypot(dx, dy)), 1e-6)
        x, y = float(center[0] - (a[0] + b[0]) / 2), float(center[1] - (a[1] + b[1]) / 2)
        heights.append((y * dx - x * dy) / width**2)
    return sum(heights) / len(heights)


def looking_factor(height: float) -> float:
    """Peso do olhar na nota da foto: 1 olhando para a câmera, caindo até LOOKING_DOWN olhando para baixo."""
    return float(np.interp(height, (IRIS_AHEAD, IRIS_DOWN), (1.0, LOOKING_DOWN)))


def quality_factor(q: float) -> float:
    """Peso da qualidade (eDifFIQA) na nota da foto: sobe de 0,4 até 1 em 0,75 ou mais.

    Abaixo de 0,4 fica um peso pequeno (até 0,05) em vez de zero: a foto continua ruim (nunca
    chega à nota aceitável), mas a melhor das ruins ainda vence as outras. Antes todas davam 0,
    e a pessoa nova vista sempre de longe ficava sem nenhuma foto para conferir quem era.
    """
    return max(min(max((q - 0.4) / 0.35, 0.0), 1.0), max(q, 0.0) / 8.0)


def photo_label(score: float) -> str:
    return t('boa') if score >= GOOD_PHOTO_SCORE else t('aceitável') if score >= MIN_PHOTO_SCORE else t('ruim')


def face_crop_jpeg(frame: np.ndarray, face) -> bytes:
    x0, y0, side = square_crop(face.bbox, frame.shape, 1.6)
    return to_jpeg(cv2.resize(frame[y0 : y0 + side, x0 : x0 + side], (TILE, TILE)))


class QualityModels:
    """HeadPose, eDifFIQA, FaceAttribNet e FaceMesh, carregados só na primeira vez que forem necessários."""

    def __init__(self) -> None:
        self._head_pose: HeadPose | None = None
        self._quality: EDifFIQA | None = None
        self._attributes: FaceAttribNet | None = None
        self._mesh: FaceMesh | None = None
        self._spoofer: MiniFASNet | None = None
        self._spoofer_loading: threading.Thread | None = None
        self._spoofer_retry_at = 0.0
        self._age: FairFace | None = None
        self._loading = threading.Lock()  # duas câmeras precisando do mesmo modelo: ele é carregado uma vez

    @property
    def head_pose(self):
        with self._loading:
            if self._head_pose is None:
                from uniface import HeadPose
                from uniface.constants import HeadPoseWeights

                self._head_pose = HeadPose(model_name=HeadPoseWeights.MOBILENET_V2)
            return self._head_pose

    @property
    def quality(self):
        with self._loading:
            if self._quality is None:
                from uniface import EDifFIQA

                self._quality = EDifFIQA()  # variante T (a menor): ~15 ms
            return self._quality

    @property
    def attributes(self):
        with self._loading:
            if self._attributes is None:
                from uniface import FaceAttribNet

                self._attributes = FaceAttribNet()  # olhos abertos, óculos escuros, máscara
            return self._attributes

    @property
    def mesh(self):
        with self._loading:
            if self._mesh is None:
                from ..models import load_mesher

                self._mesh = load_mesher()[0]  # posição das íris
            return self._mesh

    def angles(self, frame: np.ndarray, face) -> tuple[float, float]:
        """Ângulo da cabeça em relação à câmera, em graus: (vertical, lateral)."""
        _, pitch, yaw = gaze_factor(self.head_pose, frame, face)
        return pitch, yaw

    def _load_spoofer(self) -> None:
        try:
            from uniface.spoofing import MiniFASNet

            self._spoofer = MiniFASNet()
        except Exception as e:  # noqa: BLE001 - sem o modelo, nada é aprendido, mas o reconhecimento segue
            if (text := error_text(t('carregar a prova de vida'), e)) is not None:
                log(text)

    def live(self, frame: np.ndarray, face) -> float | None:
        """Probabilidade de ser um rosto de verdade, não foto ou tela (MiniFASNet). None: ainda sem o modelo.

        Ele carrega numa thread: na primeira vez é baixado, e uma internet lenta pararia as câmeras.
        """
        if self._spoofer is None:
            with self._loading:
                now = time.monotonic()
                if self._spoofer_loading is None or (not self._spoofer_loading.is_alive() and now >= self._spoofer_retry_at):
                    self._spoofer_retry_at = now + LIVE_RETRY
                    self._spoofer_loading = threading.Thread(target=self._load_spoofer, daemon=True)
                    self._spoofer_loading.start()
            return None
        result = self._spoofer.predict(frame, face.bbox)
        return float(result.confidence) if result.is_real else 0.0

    def is_child(self, frame: np.ndarray, face) -> bool:
        """Parece ter menos de 10 anos (FairFace). A idade exata do AgeGender erra muito em criança."""
        with self._loading:
            if self._age is None:
                from uniface import FairFace

                self._age = FairFace()
        return self._age.predict(frame, face).age_group in ('0-2', '3-9')

    def covered(self, frame: np.ndarray, face) -> float:
        """Probabilidade de boca/nariz cobertos (máscara, mão na boca)."""
        return float(self.attributes.predict(frame, face).mask)

    def photo_score(self, frame: np.ndarray, face, current: float) -> tuple[float, str]:
        """Nota final = nota da imagem x cabeça para a câmera x qualidade (eDifFIQA) x olhos abertos
        x rosto descoberto x olhar (quem olha para baixo quase zera a nota).

        Os modelos extras só rodam enquanto a foto ainda pode vencer a atual (custo quase zero).
        """
        limit = current * PHOTO_IMPROVEMENT
        score = face_score(frame, face)
        if score <= limit:
            return score, ''
        factor, pitch, yaw = gaze_factor(self.head_pose, frame, face)
        score *= factor
        pose_txt = f'cabeça: {pitch:+.0f}° vertical, {yaw:+.0f}° lateral'
        if score <= limit:
            return float(score), pose_txt
        q = float(self.quality.predict(frame, face.landmarks).score)
        score *= quality_factor(q)
        if score <= limit:
            return float(score), f'{pose_txt}, qualidade {q:.2f}'
        state = self.attributes.predict(frame, face)
        eyes = min(state.left_eye_open, state.right_eye_open)
        score *= eyes if eyes >= 0.5 else 0.1  # piscando: quase descarta
        if state.sunglasses >= 0.5:
            score *= 0.2
        if state.mask >= COVERED:
            score *= 0.1  # mão ou máscara na frente do rosto: quase descarta, como piscando
        text = f'{pose_txt}, qualidade {q:.2f}, olhos abertos {eyes:.0%}, coberto {state.mask:.0%}'
        if score <= limit:
            return float(score), text
        looking = looking_factor(iris_height(self.mesh.get_landmarks(frame, face.bbox)))
        return float(score * looking), f'{text}, olhar {looking:.0%}'

    def face_quality(self, frame: np.ndarray, face) -> float:
        """Nota de qualidade do rosto (eDifFIQA, ~15 ms): luz, foco e ângulo juntos."""
        return float(self.quality.predict(frame, face.landmarks).score)

    def learn_check(self, frame: np.ndarray, face, min_quality: float = LEARN_MIN_QUALITY) -> tuple[bool, str]:
        """O rosto serve para aprender? Recusa qualidade baixa, rosto coberto e óculos escuros."""
        q = float(self.quality.predict(frame, face.landmarks).score)
        if q < min_quality:
            return False, f'qualidade {q:.2f}, mínimo {min_quality:.2f}'
        state = self.attributes.predict(frame, face)
        if state.mask >= COVERED:
            return False, 'rosto coberto'
        if state.sunglasses >= 0.5:
            return False, 'óculos escuros'
        return True, ''
