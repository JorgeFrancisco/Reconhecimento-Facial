"""Pouca luz: rosto no escuro (ou no infravermelho) é bem diferente do rosto com luz normal.

Para o reconhecimento, a mesma pessoa com pouca luz, ou com a câmera no infravermelho (imagem
sem cor), é quase outra pessoa. Por isso as amostras de cada luz ficam em conjuntos separados
na galeria, e as de uma luz nunca tiram o lugar das da outra.
"""

from __future__ import annotations

from ..i18n import t
import numpy as np

# Medido na iM4 da Sala (média dos canais, 0 a 255):
# - infravermelho ligado: cor 0,00 (imagem cinza) e brilho ~90;
# - pouca luz ainda colorida (luz do ambiente ao lado): cor 2,2 a 4,0 e brilho 28 a 72;
# - Escritório só com a luz dos monitores: cor 12 a 15 e brilho 85 a 96 (rosto escuro e
#   iluminado de lado: o reconhecimento perde a certeza, como no escuro);
# - Escritório com a luz da manhã: cor ~8 e brilho 98 a 103 (oscila em volta de 100);
# - luz normal (Escritório com a luz acesa): cor ~6 e brilho ~113.
INFRARED_MAX_COLOR = 1.0  # cor abaixo disso: imagem sem cor (infravermelho)
# Sem referência de dia ainda (câmera nova): histerese pela média do quadro, como antes. Só passa
# para pouca luz abaixo de 95 e só volta para luz normal acima de 105; no meio, fica como estava.
# Não serve como regra fixa: no Escritório a média fica entre 100 e 109 o dia inteiro.
LOW_LIGHT_ENTER = 95.0
LOW_LIGHT_LEAVE = 105.0
# Com referência de dia (LightReference): pouca luz quando a parte clara do quadro cai abaixo de
# REF_LOW da referência; só volta para luz normal acima de REF_NORMAL. Medido em 01/12: no fim da
# tarde a parte clara estava em ~90% da do meio do dia, com o rosto tão iluminado quanto de manhã.
REF_LOW = 0.60
REF_NORMAL = 0.70
REF_DAYS = 5  # dias guardados para a referência
REF_PERCENTILE = 75  # pico do dia: o valor que só 25% dos minutos passam (nunca a noite; a câmera virada
# para a janela ou a varanda por 1 ou 2 horas não muda o pico)
REF_MIN_MINUTES = 30  # dia com menos minutos que isso não vira pico (ainda não dá para saber)
STEP = 24  # lê um pixel a cada 24 (1920x1080 -> 80x45): custo desprezível


def light_level(frame: np.ndarray) -> tuple[float, float]:
    """(cor, brilho) do quadro: cor ~0 no infravermelho; brilho médio de 0 a 255."""
    small = frame[::STEP, ::STEP].astype(np.int16)
    b, g, r = small[..., 0], small[..., 1], small[..., 2]
    color = float((np.abs(b - g).mean() + np.abs(g - r).mean()) / 2)
    return color, float(small.mean())


BRIGHT_PERCENTILE = 75  # brilho da parte clara: o valor que só os 25% de pixels mais claros passam


def bright_part(frame: np.ndarray) -> float:
    """Brilho da parte mais clara do quadro, esteja ela onde estiver (a câmera da Sala gira).

    A média do quadro mistura a parte iluminada com a escura: com o corredor apagado ocupando
    metade da Sala, a média dava ~94 com o resto do ambiente claro (~156).
    """
    small = frame[::STEP, ::STEP]
    return float(np.percentile(small.mean(axis=2), BRIGHT_PERCENTILE))


def face_brightness(frame: np.ndarray, face) -> float:
    """Brilho médio dentro da caixa do rosto (a luz que de fato chega na pessoa)."""
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
    crop = frame[max(y1, 0):min(y2, h), max(x1, 0):min(x2, w)]
    return float(crop.mean()) if crop.size else 0.0


class LightReference:
    """Quanto a parte clara do quadro costuma ter de dia nesta câmera, aprendido sozinho.

    Cada minuto com cor (sem infravermelho) entra no dia dele. O pico de cada dia é o valor que só
    25% dos minutos passam: de dia, nunca a noite. A referência é a mediana dos picos dos últimos
    REF_DAYS dias, então um dia de sol forte ou muito nublado sozinho não muda a régua. Nada fixo por
    câmera ou ambiente: cada câmera aprende a sua, com a exposição automática dela.
    """

    def __init__(self, days: dict[str, list[float]] | None = None) -> None:
        self.days: dict[str, list[float]] = {str(d): [float(v) for v in vals] for d, vals in (days or {}).items()}
        self._trim()
        self.dirty = False

    def add_minute(self, day: str, value: float) -> None:
        self.days.setdefault(day, []).append(round(float(value), 1))
        self._trim()
        self.dirty = True

    def _trim(self) -> None:
        for old in sorted(self.days)[:-REF_DAYS]:
            del self.days[old]

    @property
    def value(self) -> float | None:
        """Referência de dia (parte clara), ou None enquanto nenhum dia tem minutos suficientes."""
        peaks = [float(np.percentile(v, REF_PERCENTILE)) for v in self.days.values() if len(v) >= REF_MIN_MINUTES]
        return float(np.median(peaks)) if peaks else None


def face_light(frame: np.ndarray, face) -> tuple[float, float, float]:
    """(brilho, lados, contraste) do rosto: só para o registro das passagens, ainda não decide nada.

    - brilho: média de 0 a 255 dentro da caixa do rosto;
    - lados: diferença entre o lado esquerdo e o direito do rosto (divididos pelo nariz), como fração
      do brilho; luz de um lado só (monitor, janela) dá valor alto;
    - contraste: desvio padrão / brilho. Os dois últimos são relativos, então não dependem do tom de pele.
    """
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = (int(v) for v in face.bbox[:4])
    x1, y1, x2, y2 = max(x1, 0), max(y1, 0), min(x2, w), min(y2, h)
    crop = frame[y1:y2, x1:x2]
    if crop.size == 0:
        return 0.0, 0.0, 0.0
    gray = crop.mean(axis=2)
    mean = float(gray.mean())
    nose = int(np.asarray(face.landmarks)[2][0]) - x1
    nose = min(max(nose, 1), gray.shape[1] - 1)
    left, right = float(gray[:, :nose].mean()), float(gray[:, nose:].mean())
    return mean, abs(left - right) / max(mean, 1.0), float(gray.std()) / max(mean, 1.0)


NORMAL, LOW, INFRARED = t('Luminosidade normal'), t('Luminosidade baixa'), t('Infravermelho ligado')


def _hysteresis(value: float, enter: float, leave: float, previous: str | None) -> str:
    if value < enter:
        return LOW
    if value > leave:
        return NORMAL
    if previous is None:
        return LOW if value < (enter + leave) / 2 else NORMAL
    return NORMAL if previous == NORMAL else LOW


def light_mode(color: float, brightness: float, previous: str | None = None, bright: float | None = None,
               reference: float | None = None) -> str:
    """Luminosidade normal, Luminosidade baixa (colorida, mas escura) ou Infravermelho ligado (imagem sem cor).

    Com `reference` (referência de dia da câmera) e `bright` (parte clara do quadro), decide pela
    fração da referência: abaixo de REF_LOW é pouca luz, acima de REF_NORMAL é luz normal. Sem
    referência, pela média do quadro (`brightness`) entre LOW_LIGHT_ENTER e LOW_LIGHT_LEAVE.
    `previous` é a luz do quadro anterior: no meio da faixa ela se mantém (saindo do infravermelho
    com brilho no meio, fica pouca luz). Sem anterior, o meio da faixa decide.
    """
    if color < INFRARED_MAX_COLOR:
        return INFRARED
    if reference and bright is not None:
        return _hysteresis(bright / reference, REF_LOW, REF_NORMAL, previous)
    return _hysteresis(brightness, LOW_LIGHT_ENTER, LOW_LIGHT_LEAVE, previous)
