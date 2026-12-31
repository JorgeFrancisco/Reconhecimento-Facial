"""Várias câmeras analisadas ao mesmo tempo (opção `parallel_cameras`).

Só os modelos (procurar rostos, reconhecer, qualidade) rodam ao mesmo tempo. O resto da análise mexe na
galeria e no cadastro, comuns às câmeras, e continua uma de cada vez: cada análise corre com a vez dela
(um cadeado) e só a passa adiante enquanto espera um modelo. Por isso, depois de um modelo a galeria pode ter
mudado: quem decide com ela a consulta depois dele, nunca antes.
"""

from __future__ import annotations

import functools
import os
import threading
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor

THREAD_NAME = 'análise'


def cameras_at_once(parallel: bool, cameras: int) -> int:
    """Quantas câmeras analisar ao mesmo tempo: uma por núcleo; com uma câmera só, não há o que dividir."""
    return max(1, min(cameras, os.cpu_count() or 1)) if parallel else 1


def cores_per_model(threads: int, at_once: int) -> int:
    """Núcleos de cada modelo: os da opção `threads`, sem passar da parte de cada câmera analisada ao mesmo tempo."""
    return threads if at_once == 1 else max(1, min(threads, (os.cpu_count() or 1) // at_once))


class Together:
    def __init__(self, limit: int, on_thread: Callable[[], None] | None = None) -> None:
        """`limit`: câmeras analisadas ao mesmo tempo (1: em fila). `on_thread`: roda no começo de cada thread."""
        self._turn = threading.Lock()
        self._mine = threading.local()  # .held: esta thread está com a vez
        self._pool = (ThreadPoolExecutor(limit, thread_name_prefix=THREAD_NAME, initializer=on_thread or (lambda: None))
                      if limit > 1 else None)

    def model(self, obj, *methods: str):
        """Enquanto estes métodos rodam, a análise de outra câmera pode seguir; devolve o próprio objeto.

        Só para modelo que não guarda nada de uma chamada para a outra.
        """
        if self._pool is not None:
            for method in methods:
                setattr(obj, method, self._passing(getattr(obj, method)))
        return obj

    def _passing(self, action):
        @functools.wraps(action)
        def run(*args, **kwargs):
            if not getattr(self._mine, 'held', False):  # fora da análise das câmeras
                return action(*args, **kwargs)
            self._mine.held = False  # um modelo que usa outro não passa a vez de novo
            self._turn.release()
            try:
                return action(*args, **kwargs)
            finally:
                self._turn.acquire()
                self._mine.held = True
        return run

    def run(self, tasks: Sequence[Callable[[], object]]) -> None:
        """Roda as tarefas e espera todas; o primeiro erro, se houver, sobe depois que todas terminam."""
        if self._pool is None or len(tasks) < 2:
            for task in tasks:
                task()
            return
        running = [self._pool.submit(self._in_turn, task) for task in tasks]
        errors = [e for e in (r.exception() for r in running) if e is not None]
        if errors:
            raise errors[0]

    def _in_turn(self, task: Callable[[], object]) -> None:
        with self._turn:
            self._mine.held = True
            try:
                task()
            finally:
                self._mine.held = False
