"""Uma amostra da galeria: os números do rosto e, junto deles, de onde ela veio.

A amostra continua sendo um vetor do NumPy, e as contas não mudam. Os dados andam presos nela: quem move,
suspende, restaura ou apaga a amostra leva os dados junto, sem nada para sincronizar. O resultado de uma
conta (média, recorte, pilha de amostras) sai sem dados: quem cria uma amostra nova diz de onde ela veio.
"""

from __future__ import annotations

from ..i18n import joined, moment, number, stored, t
from collections import Counter
from dataclasses import dataclass, field, fields, replace
from typing import Any

import numpy as np

# como a amostra entrou na galeria
ENROLLED, VISITOR, GUIDED, LEARNED = 'cadastro', 'visitante', 'juntar amostras', 'aprendizado'
# conjuntos por ângulo: amostra só disputa lugar com outra do mesmo conjunto. O lado é o da imagem: com
# `yaw` positivo o nariz aponta para a esquerda dela
FRONT, LEFT, RIGHT, UNMEASURED = t('de frente'), t('virado para a esquerda'), t('virado para a direita'), t('sem ângulo')
SIDES = (FRONT, LEFT, RIGHT)
FRONT_LIMIT = 20.0  # graus para cada lado que ainda contam como de frente
# formato dos dados de cada amostra (o do arquivo é outro: store.SCHEMA_VERSION). A de formato antigo dá o lugar a
# uma nova quase igual: aumente o número quando a amostra passar a ter algo que as antigas não têm
OLD_FORMAT = 1  # sem ângulo ou sem nota de qualidade
SAMPLE_FORMAT = 2  # com ângulo e nota de qualidade
UNKNOWN_ROOM = t('origem desconhecida')  # amostras de antes da 1.3.33


@dataclass(frozen=True, slots=True)
class SampleInfo:
    """None: não foi medido, ou a amostra é de antes da 1.3.33."""

    room: str | None = None  # câmera (ambiente) que viu o rosto
    at: float | None = None  # quando
    how: str | None = None
    frames: int | None = None  # quadros da média (1: um quadro só)
    size: float | None = None  # lado do rosto, em px
    yaw: float | None = None  # ângulo lateral da cabeça, em graus
    pitch: float | None = None  # ângulo vertical
    bright: float | None = None  # brilho do rosto, de 0 a 255
    quality: float | None = None  # nota de qualidade (eDifFIQA)
    format: int | None = field(default=None, compare=False)  # não existia antes da 1.3.50 (ver format_of)

    def to_dict(self) -> dict:
        return {k: v for k in INFO_FIELDS if (v := getattr(self, k)) is not None}


INFO_FIELDS = tuple(f.name for f in fields(SampleInfo))
MEASURES = ('size', 'yaw', 'pitch', 'bright', 'quality')


class Sample(np.ndarray):
    """Os campos ficam em __slots__: com centenas de milhares de amostras, um dicionário em cada uma pesa. Os que não foram postos valem
    None, e por isso as contas criam vetores sem dados, e sem custo."""

    __slots__ = ('code', 'crop', 'info', 'place')
    info: SampleInfo | None
    crop: np.ndarray | None  # o rosto, para o segundo modelo (só na memória; ver second_opinion.py)
    code: str | None  # o de suspects.fingerprint, já conferido ao ler do banco
    place: tuple[np.ndarray, int] | None  # (bloco lido do banco, linha): a comparação usa o próprio bloco (ver matrix.py)

    def __getattr__(self, name: str) -> None:
        if name in Sample.__slots__:
            return None
        raise AttributeError(name)


def with_info(vector: np.ndarray, info: SampleInfo | None) -> Sample:
    """A mesma amostra (os mesmos números, sem copiar, e o mesmo rosto), com estes dados."""
    sample = np.asarray(vector).view(Sample)
    sample.info = info
    sample.crop, sample.place, sample.code = (getattr(vector, name, None) for name in ('crop', 'place', 'code'))
    return sample


def info_of(vector) -> SampleInfo | None:
    return getattr(vector, 'info', None)


def side_of(vector) -> str:
    """Conjunto da amostra pelo ângulo lateral (as de antes da 1.3.33 não têm ângulo)."""
    info = info_of(vector)
    if info is None or info.yaw is None:
        return UNMEASURED
    if abs(info.yaw) <= FRONT_LIMIT:
        return FRONT
    return LEFT if info.yaw > 0 else RIGHT


def quality_of(vector) -> float:
    """Nota de qualidade; sem medida vale menos que qualquer nota."""
    info = info_of(vector)
    return -np.inf if info is None or info.quality is None else info.quality


def format_of(vector) -> int:
    """Formato da amostra; nas gravadas antes da 1.3.50, pelo que ela tem medido."""
    info = info_of(vector)
    if info is None or info.yaw is None or info.quality is None:
        return OLD_FORMAT
    return SAMPLE_FORMAT if info.format is None else int(info.format)


def sides_text(samples: list) -> str:
    """Ex.: '3 de frente e 2 de lado'."""
    sides = Counter(map(side_of, samples))
    turned, unknown = sides[LEFT] + sides[RIGHT], sides[UNMEASURED]
    parts = [f'{n} ' + what for n, what in ((sides[FRONT], t('de frente')), (turned, t('de lado')), (unknown, t('sem ângulo'))) if n]
    return joined(t(' e '), [joined(', ', parts[:-1]), parts[-1]] if len(parts) > 1 else parts)


def came_by(vector: np.ndarray, how: str) -> Sample:
    info = replace(info_of(vector) or SampleInfo(), how=how, format=None)
    return with_info(vector, replace(info, format=format_of(with_info(vector, info))))


def merge_info(vectors: list) -> SampleInfo | None:
    """Dados da média de vários quadros: o ambiente da maioria, a hora do último e o valor do meio das medidas."""
    infos = [i for i in map(info_of, vectors) if i is not None]
    if not infos:
        return None
    measures: dict[str, Any] = {}
    for name in MEASURES:
        values = [v for i in infos if (v := getattr(i, name)) is not None]
        measures[name] = round(float(np.median(values)), 2) if values else None
    rooms = Counter(i.room for i in infos if i.room)
    return SampleInfo(rooms.most_common(1)[0][0] if rooms else None,
                      max((i.at for i in infos if i.at is not None), default=None), None, len(vectors), **measures)


def numbers(vector: np.ndarray) -> list[float]:
    """Os números com 5 casas. A conta é em float32, como em suspects.fingerprint; o float64 só evita escrever 0.014170000329613686."""
    return np.asarray(vector, np.float32).round(5).astype(np.float64).round(5).tolist()


def pack(sample: np.ndarray) -> dict:
    """Como vai para o arquivo: {'v': [números], 'room': ..., ...}."""
    info = info_of(sample)
    return {'v': numbers(sample), **(info.to_dict() if info is not None else {})}


def unpack(raw) -> Sample:
    """Do arquivo: o registro atual ou só a lista de números (formato 3). A que já está em números volta como está."""
    if isinstance(raw, Sample):
        return raw
    values, found = (raw['v'], {k: raw[k] for k in INFO_FIELDS if k in raw}) if isinstance(raw, dict) else (raw, {})
    return with_info(np.asarray(values, np.float32), SampleInfo(**found) if found else None)


def sides_count(samples: list) -> dict[str, int]:
    """Quantas amostras há em cada conjunto de ângulo, para o painel."""
    return dict(Counter(map(side_of, samples)).most_common())


def rooms_text(samples: list) -> dict[str, int]:
    """Quantas amostras vieram de cada ambiente, para o painel."""
    return dict(Counter((i.room if (i := info_of(s)) else None) or UNKNOWN_ROOM for s in samples).most_common())


def sample_rows(normal: list, night: list) -> list[dict]:
    """As amostras com câmera anotada, da mais nova para a mais antiga, para a tabela do painel.

    Só os dados: os números do rosto não saem da galeria.
    """
    found = [(info, light) for group, light in ((normal, 'normal'), (night, 'pouca')) for s in group
             if (info := info_of(s)) is not None and info.room]
    found.sort(key=lambda f: f[0].at or 0.0, reverse=True)
    return [{
        'data': moment(i.at, '%d/%m %H:%M') if i.at else None,
        'ambiente': i.room, 'entrada': stored(i.how) if i.how else None, 'luz': light, 'rosto_px': _whole(i.size), 'lateral': _whole(i.yaw),
        'vertical': _whole(i.pitch), 'brilho': _whole(i.bright),
        'qualidade': None if i.quality is None else number(round(i.quality, 2), 'g'),
    } for i, light in found]


def _whole(value: float | None) -> int | None:
    return None if value is None else round(value)
