"""CPU de cada parte do App no último minuto, para saber o que vale otimizar.

O laço principal e as threads de análise (ver together.py) medem as etapas deles (cada modelo, análise,
painel) pelo CPU da própria thread. As
threads dos modelos (onnxruntime e OpenCV) não têm nome no Python: o gasto delas é dividido entre os
modelos na proporção do que cada um gastou no laço. O que sobra do total do processo aparece em "outras".
"""

from __future__ import annotations

import functools
import os
import threading
import time
from contextlib import contextmanager

from .vision.camera import process_cpu_seconds

LOOP, OTHERS = 'laço', 'outras threads'


def thread_cpu_seconds() -> dict[int, float]:
    """CPU gasta até agora por cada thread deste processo; vazio fora do Linux."""
    try:
        ids = [int(name) for name in os.listdir('/proc/self/task')]
    except OSError:
        return {}
    found = {tid: process_cpu_seconds(f'self/task/{tid}') for tid in ids}
    return {tid: spent for tid, spent in found.items() if spent is not None}


class _Steps:
    """Etapas de uma thread."""

    def __init__(self) -> None:
        self.tid = threading.get_native_id()
        self.spent: dict[str, float] = {}
        self.open: list[str] = []  # etapas abertas, uma dentro da outra: o tempo vai só para a de dentro
        self.since = 0.0

    def charge(self) -> None:
        now = time.thread_time()
        if self.open:
            self.spent[self.open[-1]] = self.spent.get(self.open[-1], 0.0) + now - self.since
        self.since = now


class CpuParts:
    """Criado na thread do laço principal; só o que roda nela e nas que chamaram `join` é medido por etapa."""

    def __init__(self) -> None:
        self._models: set[str] = set()
        self._mark: tuple[dict[int, float], float] | None = None  # (CPU por thread, CPU do processo)
        self._steps: dict[int, _Steps] = {}
        self.join()

    def join(self) -> None:
        """Mede também as etapas desta thread. Quem chama `take` garante que ela está parada nessa hora."""
        self._steps[threading.get_ident()] = _Steps()

    @contextmanager
    def part(self, name: str):
        steps = self._steps.get(threading.get_ident())
        if steps is None:
            yield
            return
        steps.charge()
        steps.open.append(name)
        try:
            yield
        finally:
            steps.charge()
            steps.open.pop()

    def model(self, obj, name: str, *methods: str):
        """Passa a medir esses métodos do modelo; devolve o próprio objeto."""
        self._models.add(name)
        for method in methods:
            setattr(obj, method, self._timed(getattr(obj, method), name))
        return obj

    def _timed(self, action, name: str):
        @functools.wraps(action)
        def run(*args, **kwargs):
            with self.part(name):
                return action(*args, **kwargs)
        return run

    def take(self) -> dict[str, float] | None:
        """Segundos de CPU de cada parte desde a última chamada; None na primeira e fora do Linux."""
        self._steps[threading.get_ident()].charge()
        steps: dict[str, float] = {}
        for thread in self._steps.values():
            for step, spent in thread.spent.items():
                steps[step] = steps.get(step, 0.0) + spent
            thread.spent = {}
        threads, total = thread_cpu_seconds(), process_cpu_seconds()
        mark, self._mark = self._mark, (threads, total) if total is not None and threads else None
        if mark is None or total is None or self._mark is None:
            return None
        used = {tid: spent - mark[0].get(tid, 0.0) for tid, spent in threads.items()}
        names = {t.native_id: t.name for t in threading.enumerate()}
        parts = dict(steps)
        measured = sum(used.pop(thread.tid, 0.0) for thread in self._steps.values())
        parts[LOOP] = max(0.0, measured - sum(steps.values()))
        workers = 0.0
        for tid, spent in used.items():
            name = names.get(tid)
            if name is None:
                workers += spent
            elif not name.startswith(('Thread-', 'paho')):  # sem nome próprio: fica em "outras"
                parts[name] = parts.get(name, 0.0) + spent
        in_models = sum(steps.get(name, 0.0) for name in self._models)
        if in_models > 0:
            for name in self._models & steps.keys():
                parts[name] += workers * steps[name] / in_models
        parts[OTHERS] = max(0.0, total - mark[1] - sum(parts.values()))
        return parts
