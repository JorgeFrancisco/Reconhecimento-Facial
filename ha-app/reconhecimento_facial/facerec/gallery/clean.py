"""Confere o que veio do arquivo da galeria, antes de virar pessoa.

Uma amostra com NaN, com outro tamanho ou zerada estraga a comparação de todos os rostos com a galeria
toda. O que não serve sai (o arquivo original é guardado ao lado por quem chama), e o resto continua.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from typing import Any

import numpy as np

from ..i18n import count, t
from .sample import INFO_FIELDS

NORM_RANGE = (0.5, 2.0)  # fora disso a amostra está estragada; as gravadas pelo App têm norma 1
UNIT_TOLERANCE = 0.001  # diferença de norma do arredondamento (5 casas): a amostra fica como está
VALID_ID = re.compile(r'[\w-]+')  # o ID vira nome de arquivo (a foto)


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and abs(value) < 1e15  # NaN: falso


def _text(value) -> bool:
    return value is None or isinstance(value, str)


# campo -> (o valor serve?, o que entra no lugar se não servir)
FIELDS: dict[str, tuple[Callable[[Any], bool], Any]] = {
    'name': (_text, None), 'last_room': (_text, None),
    'recognitions': (_number, 1), 'created_at': (_number, 0.0), 'photo_score': (_number, 0.0),
    'last_seen': (lambda v: v is None or _number(v), None),
    'photo_score_version': (lambda v: v is None or _number(v), None),
    # a lista é o formato de antes da 0.25.6, descartada por Identity.from_dict
    'face_light': (lambda v: v is None or isinstance(v, list) or isinstance(v, dict) and all(
        isinstance(values, list) and all(map(_number, values)) for values in v.values()), {}),
}


def clean_sample(sample, size: int) -> list | None:
    """A amostra pronta para comparar (norma 1), ou None se não serve."""
    if not isinstance(sample, list) or len(sample) != size:
        return None
    if set(map(type, sample)) != {float} and not all(map(_number, sample)):  # só float: NaN e valor absurdo param na norma, abaixo
        return None
    vector = np.asarray(sample, np.float64)
    norm = float(np.linalg.norm(vector))
    if not NORM_RANGE[0] <= norm <= NORM_RANGE[1]:
        return None
    return sample if abs(norm - 1) <= UNIT_TOLERANCE else (vector / norm).tolist()


def clean_entry(entry, size: int) -> tuple[dict | None, bool]:
    """(o registro da amostra no formato atual, ou None se ela não serve; se todos os dados dela serviam).

    Dado inválido sai sozinho: saber de onde a amostra veio não vale perder a amostra.
    """
    raw = entry if isinstance(entry, dict) else {'v': entry}  # formato 3: só os números
    vector = clean_sample(raw.get('v'), size)
    if vector is None:
        return None, True
    given = {k: raw[k] for k in INFO_FIELDS if raw.get(k) is not None}
    info = {k: v for k, v in given.items() if (isinstance(v, str) if k in ('room', 'how') else _number(v))}
    return {'v': vector, **info}, len(info) == len(given)


def sample_size(items: list) -> int:
    """Tamanho da maioria das amostras (para quem não sabe qual é o modelo)."""
    samples = (s.get('v') if isinstance(s, dict) else s for d in items if isinstance(d, dict)
               for key in ('prototypes', 'night_prototypes') if isinstance(d.get(key), list) for s in d[key])
    sizes = Counter(len(s) for s in samples if isinstance(s, list))
    return sizes.most_common(1)[0][0] if sizes else 0


def _clean_samples(samples, size: int) -> tuple[list[dict], list[str]]:
    """(as amostras que servem, os problemas achados)."""
    entries = [clean_entry(s, size) for s in samples] if isinstance(samples, list) else [(None, True)]
    good = [entry for entry, _ in entries if entry is not None]
    problems = [] if all(whole for _, whole in entries) else [t('origem de amostra inválida')]
    if bad := len(entries) - len(good):
        problems.append(count(bad, 'amostra inválida', 'amostras inválidas'))
    return good, problems


def clean_item(item, size: int) -> tuple[dict | None, list[str]]:
    """(a pessoa só com o que serve, ou None se não sobrou amostra; os problemas achados)."""
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not VALID_ID.fullmatch(item['id']):
        return None, [t('registro sem ID válido')]
    fixed, problems = dict(item), []
    for key in ('prototypes', 'night_prototypes'):
        cleaned, found = _clean_samples(item.get(key) or [], size)
        problems += found
        if key in item:
            fixed[key] = cleaned
    for key, (fits, default) in FIELDS.items():
        if key in item and not fits(item[key]):
            fixed[key] = default
            problems.append(t('campo {key} inválido', key=key))
    if not (fixed.get('prototypes') or fixed.get('night_prototypes')):
        return None, problems or [t('sem amostras')]
    return fixed, problems
