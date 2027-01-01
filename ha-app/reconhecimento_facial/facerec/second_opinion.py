"""Segundo modelo de reconhecimento, maior e bem mais lento, só para os rostos em dúvida (opção `second_model`).

O modelo de sempre continua em todas as leituras. Quando ele acha alguém parecido, mas sem certeza, o maior olha
os melhores rostos daquela passagem e pode confirmar o nome. Ele nunca dá o nome de outra pessoa, não ensina a
galeria e não conta para a pessoa confirmada.

- O cálculo roda numa thread própria: as câmeras não esperam. O resto (galeria, trilhas) fica em quem chama.
- As amostras do maior andam presas às da galeria: cada uma é da mesma imagem de uma amostra e é achada pela
  impressão digital dela. A que sai, volta ou muda de pessoa leva o par junto, sem nada para sincronizar.
- Sem a imagem não há como fazer o par: as amostras de antes de ligar a opção não têm. A imagem (112x112) fica só
  na memória, até o cálculo.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .gallery import EmbeddingModel, Gallery, Identity, Match, normalize
from .gallery.suspects import fingerprint
from .log import error_text, log

THREAD_NAME = 'segundo modelo'
DOUBT = 0.10  # semelhança do modelo de sempre até isto abaixo do limiar: dúvida (menos que isso, nem pergunta)
EASIER = 0.046  # o limiar do maior é este tanto menor: mesma taxa de pessoa errada, medida em 207 pessoas
SINGLE_PERSON_EXTRA = 0.08  # só uma pessoa com pares: exige mais semelhança, como no modelo de sempre
MAX_CALLS = 2  # por passagem; a terceira quase não acrescentou
MIN_READINGS = 2  # leituras antes da primeira pergunta (a segunda costuma resolver sozinha)
MIN_PAIRS = 10  # amostras do maior que a pessoa precisa ter para ele poder confirmar o nome dela
RENEW = 8.0  # s até perguntar de novo por quem ele já confirmou (o nome da trilha vale 10 s)
LOAD_RETRY = 600.0  # s até tentar carregar o modelo de novo (ex.: sem internet para baixar)
SAVE_INTERVAL = 30.0
FILE_VERSION = 1


@dataclass
class Job:
    crop: np.ndarray
    code: str = ''  # amostra da galeria de que este rosto é o par ('': é uma dúvida)
    result: np.ndarray | None = None
    done: bool = False


@dataclass
class Doubt:
    """A dúvida de uma trilha."""

    readings: int = 0
    waiting: list[tuple[float, np.ndarray]] = field(default_factory=list)  # (nitidez, rosto), o melhor por último
    seen: list[np.ndarray] = field(default_factory=list)  # o que o maior já calculou
    match: Match | None = None  # última comparação em dúvida do modelo de sempre
    job: Job | None = None
    calls: int = 0
    named_at: float = 0.0

    def clear(self, now: float) -> None:
        """A pessoa foi reconhecida: recomeça a contagem, e o que estiver sendo calculado é jogado fora."""
        self.named_at = now
        self.readings, self.waiting, self.seen, self.match, self.job, self.calls = 0, [], [], None, None, 0


class Worker:
    """Calcula um rosto por vez, em segundo plano; as dúvidas passam na frente dos pares."""

    def __init__(self, load: Callable[[], Callable[[np.ndarray], np.ndarray]]) -> None:
        self._load = load
        self._model: Callable[[np.ndarray], np.ndarray] | None = None
        self._retry_at = 0.0
        self.calls, self.ms = 0, 0.0  # quanto trabalhou, para as estatísticas
        self._doubts: deque[Job] = deque()
        self._pairs: deque[Job] = deque()
        self._news = threading.Condition()
        self._thread: threading.Thread | None = None

    @property
    def available(self) -> bool:
        return time.monotonic() >= self._retry_at

    def add(self, job: Job) -> Job:
        with self._news:
            (self._pairs if job.code else self._doubts).append(job)
            self._news.notify()
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)
                self._thread.start()
        return job

    def _run(self) -> None:
        while True:
            with self._news:
                self._news.wait_for(lambda: self._doubts or self._pairs)
                job = (self._doubts or self._pairs).popleft()
            self.compute(job)

    def compute(self, job: Job) -> None:
        try:
            if self._model is None and self.available:
                start = time.monotonic()
                self._model = self._load()
                log(f'Segundo modelo carregado em {time.monotonic() - start:.0f} s')
            if self._model is not None:
                start = time.perf_counter()
                job.result = self._model(job.crop)
                self.calls, self.ms = self.calls + 1, self.ms + (time.perf_counter() - start) * 1000
        except Exception as e:  # noqa: BLE001 - sem o segundo modelo, vale só o de sempre
            if self._model is None:
                self._retry_at = time.monotonic() + LOAD_RETRY
            if (text := error_text('segundo modelo', e)) is not None:
                log(text)
        job.done = True


class SecondOpinion:
    def __init__(self, gallery: Gallery, threshold: float, margin: float, model: EmbeddingModel, path: Path,
                 worker: Worker) -> None:
        self.gallery, self.margin, self.worker = gallery, margin, worker
        self.doubt_from, self.threshold = threshold - DOUBT, threshold - EASIER
        self.model, self.path = model, path
        self.pairs = self._read()  # impressão digital da amostra -> números do maior
        self._by_id: dict[str, np.ndarray] = {}  # ID -> os pares das amostras dele
        self._learning: list[Job] = []
        self._signature: tuple | None = None
        self._dirty, self._saved_at = False, 0.0

    # -------------------------------------------------------------- pares ---
    def _read(self) -> dict[str, np.ndarray]:
        if not self.path.exists():
            return {}
        try:
            content = json.loads(self.path.read_text(encoding='utf-8'))
            if content['version'] == FILE_VERSION and content['model'] == self.model.name:
                pairs = {str(code): np.asarray(v, np.float32) for code, v in content['pairs'].items()}
                if all(v.shape == (self.model.size,) and np.isfinite(v).all() for v in pairs.values()):
                    return pairs
            reason = 'de outro modelo ou formato'
        except (ValueError, KeyError, TypeError, AttributeError):
            reason = 'ilegíveis'
        aside = self.path.with_name(f'{self.path.name}.recusada-{time.strftime("%Y%m%d-%H%M%S")}')
        os.replace(self.path, aside)
        log(f'Amostras do segundo modelo {reason}: guardadas como {aside.name}. Ele será reiniciado sem amostras')
        return {}

    def save(self, force: bool = False) -> None:
        if not self._dirty or not force and time.monotonic() - self._saved_at < SAVE_INTERVAL:
            return
        self._saved_at = time.monotonic()
        tmp = self.path.with_name(self.path.name + '.tmp')
        try:
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump({'version': FILE_VERSION, 'model': self.model.name,
                           'pairs': {code: v.round(5).tolist() for code, v in self.pairs.items()}}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except OSError as e:  # disco cheio: tenta de novo no próximo intervalo
            if (text := error_text('gravar as amostras do segundo modelo', e)) is not None:
                log(text)
            return
        self._dirty = False

    def tick(self) -> None:
        """Uma vez por volta do laço: pede os pares das amostras novas, guarda os prontos e solta os sem dona."""
        done = [j for j in self._learning if j.done]
        self._learning = [j for j in self._learning if not j.done]
        for job in done:
            if job.result is not None:
                self.pairs[job.code] = job.result
                self._dirty = True
        samples = [(i, s) for i in self.gallery.identities for s in i.all_prototypes]
        signature = tuple((i.id, id(s), self.gallery.has_name(i)) for i, s in samples)
        if done or signature != self._signature:
            self._signature = signature
            self._match_up(samples)
        if done and not self._learning:
            counts = ', '.join(f'{self.gallery.display_name(i)} {self.count(i)}' for i in self.gallery.identities if self.count(i))
            log(f'Amostras do segundo modelo: {counts or "nenhuma"} (ele ajuda quem tem {MIN_PAIRS} ou mais)')
        self.save()

    def _match_up(self, samples: list[tuple[Identity, np.ndarray]]) -> None:
        asked = {j.code for j in self._learning}
        found: dict[str, list[np.ndarray]] = {}
        codes = {s.code for s in self.gallery.quarantine.samples}  # suspensa: pode ser restaurada
        for identity, sample in samples:
            code = fingerprint(sample)
            codes.add(code)
            crop = getattr(sample, 'crop', None)
            if code in self.pairs:
                found.setdefault(identity.id, []).append(self.pairs[code])
            elif crop is not None and code not in asked and self.gallery.has_name(identity):  # visitante: só com nome
                self._learning.append(self.worker.add(Job(crop, code)))
                sample.crop = None  # type: ignore[attr-defined]
        gone = self.pairs.keys() - codes
        for code in gone:
            del self.pairs[code]
        self._by_id = {identity_id: np.stack(v) for identity_id, v in found.items()}
        if gone:  # também de quem foi apagado: sai do disco agora
            self._dirty = True
            self.save(force=True)

    def count(self, identity: Identity) -> int:
        return len(self._by_id.get(identity.id, ()))

    # ------------------------------------------------------------- dúvida ---
    def reading(self, doubt: Doubt, match: Match, sharpness: float, crop: Callable[[], np.ndarray]) -> None:
        """Uma leitura que não deu nome. `crop`: recorta o rosto (só é chamado se ele puder ser perguntado)."""
        doubt.readings += 1
        if match.identity is None or match.sim < self.doubt_from or not self._can_judge(match):
            return
        doubt.match = match
        if len(doubt.waiting) < MAX_CALLS or sharpness > doubt.waiting[0][0]:
            doubt.waiting = sorted([*doubt.waiting, (sharpness, crop())], key=lambda w: w[0])[-MAX_CALLS:]

    def _can_judge(self, match: Match) -> bool:
        """O maior tem amostras da pessoa e, se a segunda está perto demais dela, também da segunda."""
        assert match.identity is not None
        if self.count(match.identity) < MIN_PAIRS:
            return False
        rival = self.gallery.by_name(match.runner_up)
        return rival is None or match.margin >= self.margin or self.count(rival) >= MIN_PAIRS

    def advance(self, doubt: Doubt, now: float) -> tuple[Identity, float] | None:
        """Lê a resposta que chegou e faz a próxima pergunta. Devolve quem é e a semelhança, se confirmou."""
        if doubt.job is not None:
            if not doubt.job.done:
                return None
            result, doubt.job = doubt.job.result, None
            if result is not None:
                doubt.seen.append(result)
                confirmed = self._judge(doubt)
                if confirmed is not None:
                    doubt.clear(now)
                    return confirmed
        if (doubt.waiting and doubt.calls < MAX_CALLS and doubt.readings >= MIN_READINGS
                and now - doubt.named_at >= RENEW and self.worker.available):
            doubt.calls += 1
            doubt.job = self.worker.add(Job(doubt.waiting.pop()[1]))
        return None

    def _judge(self, doubt: Doubt) -> tuple[Identity, float] | None:
        identity = doubt.match.identity if doubt.match is not None else None
        if identity is None or self.gallery.get(identity.id) is not identity or self.count(identity) < MIN_PAIRS:
            return None  # o ID foi apagado, ou perdeu amostras, enquanto o maior calculava
        mean, name = normalize(np.mean(doubt.seen, axis=0)), self.gallery.display_name(identity)
        own, others = -1.0, []
        for i in self.gallery.identities:
            if self.count(i):
                sim = float(np.max(self._by_id[i.id] @ mean))
                if self.gallery.display_name(i) == name:
                    own = max(own, sim)
                else:
                    others.append(sim)
        if own < self.threshold + (0.0 if others else SINGLE_PERSON_EXTRA) or others and own - max(others) < self.margin:
            return None
        return identity, own
