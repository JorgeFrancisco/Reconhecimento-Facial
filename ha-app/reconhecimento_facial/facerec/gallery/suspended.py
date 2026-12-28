"""Amostras suspensas: ficam guardadas inteiras, fora do reconhecimento e do aprendizado, até serem restauradas.

Vão para um arquivo à parte (suspended.json, ao lado da galeria): uma versão antiga do App apagaria um campo
que não conhece do gallery.json. A ordem das gravações garante que uma queda no meio nunca perde uma amostra:
no pior caso ela fica nos dois arquivos, e ao abrir vale o que está aqui.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import numpy as np

from ..log import error_text, log
from .sample import SampleInfo, format_of, with_info

FROM_GALLERY, FROM_ENTRY = 'galeria', 'entrada'  # estava valendo; ou foi barrada antes de entrar


@dataclass
class SuspendedSample:
    code: str  # impressão digital da amostra (ver suspects.fingerprint)
    identity_id: str
    person: str
    origin: str
    night: bool  # gaveta de pouca luz
    index: int  # posição que tinha na gaveta (FROM_GALLERY)
    batch: int  # as suspensas juntas têm o mesmo número: a posição vale para a gaveta daquele momento
    since: float
    resembles: str
    resembles_id: str | None
    evidence: list[str]
    measures: dict[str, float]
    sample: list[float] = field(repr=False)  # os números exatos, sem arredondar
    info: dict | None = None  # de onde a amostra veio (ver sample.SampleInfo); não existia antes da 1.3.33

    @property
    def vector(self) -> np.ndarray:
        sample = with_info(np.asarray(self.sample, np.float32), SampleInfo(**self.info) if self.info else None)
        if sample.info is not None:  # o formato não vai para este arquivo: é refeito pelo que ela tem medido
            sample.info = replace(sample.info, format=format_of(sample))
        return sample

    @property
    def place(self) -> tuple[str, bool, str, str]:
        """Qual amostra é, sem a posição, que muda quando outra é restaurada."""
        return self.identity_id, self.night, self.origin, self.code

    @property
    def label(self) -> str:
        """Como aparece na lista para restaurar."""
        return f'{self.person}: {self.code} (parece {self.resembles})'


class SuspendedStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.backup = path.with_name(path.name + '.bak')
        self.samples: list[SuspendedSample] = []
        self.released: dict[str, list[str]] = {}  # ID -> amostras que o usuário restaurou: nunca mais suspensas
        self.different: list[list[str]] = []  # pares de IDs que o usuário confirmou serem pessoas diferentes
        for source in (path, self.backup):
            if source.exists() and self._load(source):
                break

    def _load(self, source: Path) -> bool:
        try:
            raw = json.loads(source.read_text(encoding='utf-8'))
            samples = [SuspendedSample(**d) for d in raw['suspended']]
            if any(not np.isfinite(s.vector).all() or s.vector.ndim != 1 for s in samples):
                raise ValueError('amostra inválida')
            different = [sorted(str(i) for i in pair) for pair in raw.get('different', [])]  # não existia na 1.3.28
            if any(len(pair) != 2 for pair in different):
                raise ValueError('par inválido')
            released = {str(k): [str(c) for c in v] for k, v in raw['released'].items()}
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as e:
            aside = source.with_name(source.name + '.ilegivel')
            log(f'{source.name} ilegível ({type(e).__name__}): guardado como {aside.name}, sem apagar nada')
            try:
                os.replace(source, aside)
            except OSError:
                pass
            return False
        self.samples, self.released, self.different = samples, released, different
        return True

    def save(self) -> bool:
        """Grava de uma vez, com a versão anterior ao lado. Devolve se gravou."""
        tmp = self.path.with_name(self.path.name + '.tmp')
        suspended = [{k: v for k, v in asdict(s).items() if k != 'info' or v} for s in self.samples]
        data = json.dumps({'version': 1, 'suspended': suspended, 'released': self.released,
                           'different': self.different})
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            if self.path.exists():
                os.replace(self.path, self.backup)
            os.replace(tmp, self.path)
        except OSError as e:
            if (text := error_text('gravar as amostras suspensas', e)) is not None:
                log(text)
            return False
        return True

    def of(self, identity_id: str, origin: str | None = None, night: bool | None = None) -> list[SuspendedSample]:
        return [s for s in self.samples if s.identity_id == identity_id and origin in (None, s.origin)
                and night in (None, s.night)]

    def next_batch(self) -> int:
        return max((s.batch for s in self.samples), default=0) + 1

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as suspensas e as confirmações dele também saem, inclusive da cópia anterior."""
        if (not self.of(identity_id) and identity_id not in self.released
                and all(identity_id not in pair for pair in self.different)):
            return
        self.samples = [s for s in self.samples if s.identity_id != identity_id]
        self.released.pop(identity_id, None)
        self.different = [pair for pair in self.different if identity_id not in pair]
        self.save()
        self.save()  # a segunda gravação tira os dados também do .bak
