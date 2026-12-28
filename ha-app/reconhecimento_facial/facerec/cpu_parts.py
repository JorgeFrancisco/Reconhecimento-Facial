"""CPU de cada parte do App no último minuto, para saber o que vale otimizar.

O laço principal mede as etapas dele (cada modelo, análise, painel) pelo CPU da própria thread. As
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


class CpuParts:
    """Criado na thread do laço principal; só o que roda nela é medido por etapa."""

    def __init__(self) -> None:
        self._owner, self._owner_tid = threading.get_ident(), threading.get_native_id()
        self._spent: dict[str, float] = {}
        self._models: set[str] = set()
        self._open: list[str] = []  # etapas abertas, uma dentro da outra: o tempo vai só para a de dentro
        self._since = 0.0
        self._mark: tuple[dict[int, float], float] | None = None  # (CPU por thread, CPU do processo)

    def _charge(self) -> None:
        now = time.thread_time()
        if self._open:
            self._spent[self._open[-1]] = self._spent.get(self._open[-1], 0.0) + now - self._since
        self._since = now

    @contextmanager
    def part(self, name: str):
        if threading.get_ident() != self._owner:
            yield
            return
        self._charge()
        self._open.append(name)
        try:
            yield
        finally:
            self._charge()
            self._open.pop()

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
        self._charge()
        steps, self._spent = self._spent, {}
        threads, total = thread_cpu_seconds(), process_cpu_seconds()
        mark, self._mark = self._mark, (threads, total) if total is not None and threads else None
        if mark is None or total is None or self._mark is None:
            return None
        used = {tid: spent - mark[0].get(tid, 0.0) for tid, spent in threads.items()}
        names = {t.native_id: t.name for t in threading.enumerate()}
        parts = dict(steps)
        parts[LOOP] = max(0.0, used.pop(self._owner_tid, 0.0) - sum(steps.values()))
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
