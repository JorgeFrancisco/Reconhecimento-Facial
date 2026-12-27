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
    if not isinstance(sample, list) or len(sample) != size or not all(map(_number, sample)):
        return None
    vector = np.asarray(sample, np.float64)
    norm = float(np.linalg.norm(vector))
    if not NORM_RANGE[0] <= norm <= NORM_RANGE[1]:
        return None
    return sample if abs(norm - 1) <= UNIT_TOLERANCE else (vector / norm).tolist()


def sample_size(items: list) -> int:
    """Tamanho da maioria das amostras (para quem não sabe qual é o modelo)."""
    sizes = Counter(len(s) for d in items if isinstance(d, dict) for key in ('prototypes', 'night_prototypes')
                    if isinstance(d.get(key), list) for s in d[key] if isinstance(s, list))
    return sizes.most_common(1)[0][0] if sizes else 0


def clean_item(item, size: int) -> tuple[dict | None, list[str]]:
    """(a pessoa só com o que serve, ou None se não sobrou amostra; os problemas achados)."""
    if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not VALID_ID.fullmatch(item['id']):
        return None, ['registro sem ID válido']
    fixed, problems = dict(item), []
    for key in ('prototypes', 'night_prototypes'):
        samples = item.get(key) or []
        cleaned = [clean_sample(s, size) for s in samples] if isinstance(samples, list) else [None]
        bad = cleaned.count(None)
        if bad:
            problems.append(f'{bad} {"amostras inválidas" if bad > 1 else "amostra inválida"}')
        if key in item:
            fixed[key] = [s for s in cleaned if s is not None]
    for key, (fits, default) in FIELDS.items():
        if key in item and not fits(item[key]):
            fixed[key] = default
            problems.append(f'campo {key} inválido')
    if not (fixed.get('prototypes') or fixed.get('night_prototypes')):
        return None, problems or ['sem amostras']
    return fixed, problems
