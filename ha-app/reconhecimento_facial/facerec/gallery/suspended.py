"""Amostras suspensas: ficam guardadas inteiras, fora do reconhecimento e do aprendizado, até serem restauradas.

A amostra não sai do lugar: suspender acrescenta uma linha no banco do App (ver people_store.py), e restaurar a tira. O arquivo
suspended.json, com as de todos, é o formato de troca e o das versões até a 1.8.0.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np

from ..log import error_text, log
from .sample import SampleInfo, format_of, info_of, with_info

NAME = 'suspended.json'
FROM_GALLERY, FROM_ENTRY = 'galeria', 'entrada'  # estava valendo; ou foi barrada antes de entrar


@dataclass
class SuspendedSample:
    code: str  # impressão digital da amostra (ver suspects.fingerprint)
    identity_id: str
    person: str
    origin: str
    night: bool  # gaveta de pouca luz
    since: float
    resembles: str
    resembles_id: str | None
    evidence: list[str]
    measures: dict[str, float]
    vector: np.ndarray = field(repr=False)
    original: bool = False  # era a do cadastro original, que vem primeiro

    @property
    def place(self) -> tuple[str, bool, str, str]:
        return self.identity_id, self.night, self.origin, self.code

    @property
    def label(self) -> str:
        """Como aparece na lista para restaurar."""
        return f'{self.person}: {self.code} (parece {self.resembles})'


class Held:
    """As suspensas e o que o usuário já decidiu sobre elas. `write`: quem as grava (o cadastro)."""

    def __init__(self, write: Callable[[], None] = lambda: None) -> None:
        self.samples: list[SuspendedSample] = []
        self.released: dict[str, list[str]] = {}  # ID -> amostras que o usuário restaurou: nunca mais suspensas
        self.different: list[list[str]] = []  # pares de IDs que o usuário confirmou serem pessoas diferentes
        self._write = write

    def save(self) -> bool:
        """Devolve se gravou. Se não, nada mudou no disco."""
        try:
            self._write()
        except OSError as e:
            if (text := error_text('gravar as amostras suspensas', e)) is not None:
                log(text)
            return False
        return True

    def of(self, identity_id: str, origin: str | None = None, night: bool | None = None) -> list[SuspendedSample]:
        return [s for s in self.samples if s.identity_id == identity_id and origin in (None, s.origin)
                and night in (None, s.night)]

    def move(self, source: str, target: str) -> None:
        """O visitante era uma pessoa cadastrada: o que estava suspenso ou decidido no ID dele passa para o dela."""
        known = {s.code for s in self.of(target)}
        self.samples = [replace(s, identity_id=target, original=False) if s.identity_id == source else s
                        for s in self.samples if s.identity_id != source or s.code not in known]
        if codes := self.released.pop(source, None):
            self.released[target] = [*dict.fromkeys(self.released.get(target, []) + codes)]
        self.forget(source)

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as suspensas e as confirmações dele também saem."""
        self.samples = [s for s in self.samples if s.identity_id != identity_id]
        self.released.pop(identity_id, None)
        self.different = [pair for pair in self.different if identity_id not in pair]


# ------------------------------------------------- arquivo único (troca) ---
def _vector(numbers: list[float], info: dict | None) -> np.ndarray:
    sample = with_info(np.asarray(numbers, np.float32), SampleInfo(**info) if info else None)
    if sample.ndim != 1 or not np.isfinite(sample).all():
        raise ValueError('amostra inválida')
    if info:  # o formato não ia para este arquivo: é refeito pelo que ela tem medido
        sample.info = SampleInfo(**{**info, 'format': format_of(sample)})
    return sample


def _parse(raw: dict) -> tuple[Held, dict[str, list[tuple[int, int]]]]:
    held = Held()
    places: dict[str, list[tuple[int, int]]] = {}
    for d in raw['suspended']:
        held.samples.append(SuspendedSample(
            d['code'], d['identity_id'], d['person'], d['origin'], bool(d['night']), float(d['since']), d['resembles'], d['resembles_id'],
            list(d['evidence']), dict(d['measures']), _vector(d['sample'], d.get('info'))))
        places.setdefault(d['identity_id'], []).append((int(d['batch']), int(d['index'])))
    held.released = {str(k): [str(c) for c in v] for k, v in raw['released'].items()}
    held.different = [sorted(str(i) for i in pair) for pair in raw.get('different', [])]  # não existia na 1.3.28
    if any(len(pair) != 2 for pair in held.different):
        raise ValueError('par inválido')
    _mark_originals(held, places)
    return held, places


def _mark_originals(held: Held, places: dict[str, list[tuple[int, int]]]) -> None:
    """A do cadastro original era a da posição 0 da gaveta de luz normal, contando as suspensas de trás para a frente."""
    for identity_id, positions in places.items():
        mine = [(position, s) for position, s in zip(positions, held.of(identity_id), strict=True) if s.origin == FROM_GALLERY and not s.night]
        first = None
        for (_, index), sample in sorted(mine, key=lambda m: (-m[0][0], m[0][1])):
            if index == 0:
                first = sample
        if first is not None:
            first.original = True


def read_file(path: Path) -> Held:
    """As suspensas de todos, do arquivo ou da versão anterior dele. Ilegível: guardado ao lado, sem apagar nada."""
    for source in (path, path.with_name(path.name + '.bak')):
        if not source.exists():
            continue
        try:
            return _parse(json.loads(source.read_text(encoding='utf-8')))[0]
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            aside = source.with_name(source.name + '.ilegivel')
            log(f'{source.name} ilegível ({type(e).__name__}): guardado como {aside.name}, sem apagar nada')
            try:
                os.replace(source, aside)
            except OSError:
                pass
    return Held()


def file_text(held: Held) -> str:
    """O conteúdo do arquivo único, como até a 1.8.0."""
    def row(s: SuspendedSample) -> dict:
        info = info_of(s.vector)
        return {'code': s.code, 'identity_id': s.identity_id, 'person': s.person, 'origin': s.origin, 'night': s.night, 'index': 0 if s.original else 1,
                'batch': 1, 'since': s.since, 'resembles': s.resembles, 'resembles_id': s.resembles_id, 'evidence': s.evidence, 'measures': s.measures,
                'sample': [float(v) for v in s.vector], **({'info': {k: v for k, v in info.to_dict().items() if k != 'format'}} if info is not None else {})}
    return json.dumps({'version': 1, 'suspended': [row(s) for s in held.samples], 'released': held.released, 'different': held.different})


def drop_suspended(content: dict, identity_id: str) -> None:
    """Tira uma pessoa do conteúdo de um arquivo de suspensas."""
    content['suspended'] = [d for d in content['suspended'] if d['identity_id'] != identity_id]
    content['released'].pop(identity_id, None)
    content['different'] = [pair for pair in content.get('different', []) if identity_id not in pair]
