"""Tempo de uso da placa de vídeo por este programa e pelos ffmpeg dele, pelo /proc do Linux (drivers i915 e xe recentes).

Só o que é do App: o HA e outros programas ficam de fora. Onde o sistema não informa, não há medida.
"""

from __future__ import annotations

import os
from collections.abc import Iterable

MODELS, VIDEO = 'modelos', 'vídeo'  # o que cada parte da placa faz no App
ENGINES = {'drm-engine-render': MODELS, 'drm-engine-compute': MODELS, 'drm-engine-video': VIDEO, 'drm-engine-video-enhance': VIDEO}


def _clients(pid: int | str) -> dict[tuple[str, str], int]:
    """Nanossegundos de cada uso aberto da placa: (uso, parte da placa) -> tempo. O mesmo uso aparece em vários arquivos."""
    found: dict[tuple[str, str], int] = {}
    folder = f'/proc/{pid}/fdinfo'
    try:
        names = os.listdir(folder)
    except OSError:
        return found
    for name in names:
        try:
            with open(f'{folder}/{name}') as f:
                fields = dict(line.split(':', 1) for line in f.read().splitlines() if line.startswith('drm-') and ':' in line)
            client = fields.get('drm-client-id', '').strip()
            for engine in ENGINES.keys() & fields.keys():
                found[f'{pid}/{client}', engine] = int(fields[engine].split()[0])
        except (OSError, ValueError, IndexError):
            continue  # o arquivo foi fechado no meio da leitura
    return found


class CardTime:
    def __init__(self) -> None:
        self._mark: dict[tuple[str, str], int] = {}
        self._started = False

    def take(self, pids: Iterable[int | str]) -> dict[str, float]:
        """Segundos de uso desde a última chamada, por parte; vazio na primeira e onde não há medida."""
        now: dict[tuple[str, str], int] = {}
        for pid in pids:
            now.update(_clients(pid))
        spent: dict[str, float] = {}
        if self._started:
            for key, value in now.items():
                part = ENGINES[key[1]]
                spent[part] = spent.get(part, 0.0) + max(0, value - self._mark.get(key, 0)) / 1e9
        self._mark, self._started = now, True
        return spent


def memory_mb(pid: int | str = 'self') -> float:
    """Memória em uso por um processo, em MB (0 fora do Linux)."""
    try:
        with open(f'/proc/{pid}/status') as f:
            return next((int(line.split()[1]) / 1024 for line in f if line.startswith('VmRSS:')), 0.0)
    except (OSError, ValueError, IndexError):
        return 0.0
