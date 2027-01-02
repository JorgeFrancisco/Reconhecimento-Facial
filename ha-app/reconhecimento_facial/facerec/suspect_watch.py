"""Acompanha as amostras suspeitas da galeria: confere quando ela muda, registra, avisa e suspende.

Só é suspensa, e de forma reversível, a amostra que é de outra pessoa com evidências fortes
(`plan_suspensions`); as outras suspeitas são só aviso. Nada é apagado. O registro, no banco do App, guarda cada alerta com a
justificativa e as amostras envolvidas, sem imagem e sem os números do rosto.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import replace
from collections import Counter
from collections.abc import Iterator
from functools import partial
from pathlib import Path

from .i18n import joined, t
from .gallery import Gallery
from .gallery.checks import Checks
from .gallery.crowd import DARK, NORMAL, Crowd
from .gallery.suspects import (
    ENTRY, OTHER_PERSON, Checked, Pair, Strong, Suspicion, alike_pairs, entry_evidence, fingerprint, inspect, plan_suspensions,
)
from .gallery.suspended import FROM_GALLERY, SuspendedSample
from .log import error_text, log, note

CHECK_INTERVAL = 60.0  # s entre conferências, e só se alguma amostra mudou
MAX_REST = 0.5  # s de pausa, no máximo, depois de cada pessoa: metade do tempo fica para o reconhecimento
SAVE_EVERY = 30.0  # s entre gravações do que já foi conferido: é o que se perde se o App parar no meio
THREAD_NAME = 'suspeitas'
MAX_HISTORY = 200  # alertas encerrados que ficam no registro
MIXED = 1 / 3  # com essa parte do cadastro sob suspeita, não dá para saber qual é a pessoa certa
ONLY_WARNING = 'Apenas aviso: ela permanece em uso'
SUSPENDED = 'suspensa: fora do reconhecimento, guardada e pode ser restaurada'
LEGEND = 'As suspeitas permanecem em uso; as suspensas ficam guardadas, fora do reconhecimento, e podem ser restauradas'


class Round:
    """Uma conferência: só de quem mudou desde a anterior e de quem isso pode afetar. Não muda nada na galeria."""

    def __init__(self, gallery: Gallery, crowd: Crowd, before: Round | None, kept: Checks) -> None:
        """`kept`: onde guardar o resultado."""
        self.gallery, self.crowd, self.kept, self.first = gallery, crowd, kept, before is None
        self.changed = crowd.changed_since(before.crowd if before is not None else None)
        self.gone = before is not None and any(name not in crowd.at for name in before.crowd.names)
        self.known: dict[str, Checked] = {k: c for k, c in before.known.items() if k in crowd.at} if before is not None else {}
        self.pairs: dict[tuple[str, str], Pair] = before.pairs if before is not None else {}
        self.found: list[Suspicion] = []
        self.plan: dict[tuple, Strong] = {}
        self.spent, self.cancelled = 0.0, False
        self.error: Exception | None = None
        self._steps = self._inspection()
        self._thread: threading.Thread | None = None

    def _inspection(self) -> Iterator[bool]:
        unpaired = self._recall()
        fresh: dict[str, Checked] = {}
        if self.changed or self.gone:
            for part in self._keeping(inspect(self.crowd, self.changed, again := {k for k, c in self.known.items() if c.near}), again):
                fresh |= part
                yield True
        names = {*unpaired, *self.changed, *(k for k, c in fresh.items() if k not in self.known or self.known[k].found != c.found)}
        self.known |= fresh
        self.pairs = {k: p for k, p in self.pairs.items() if all(name in self.crowd.at and name not in names for name in k)}
        for pairs in alike_pairs(self.crowd, self.known, names):
            self.pairs |= pairs
            yield True
        if names or fresh:
            self.kept.save_pairs({*names, *fresh}, self.pairs)
        self._conclude()

    def _recall(self) -> set[str]:
        """Na primeira conferência, aproveita o que ficou guardado. Devolve quem ficou sem a comparação dos pares."""
        if not self.first:
            return set()
        self.known, self.pairs, unpaired, self.gone = self.kept.load(self.crowd)
        self.changed = [name for name in self.crowd.names if name not in self.known]
        return unpaired

    def _keeping(self, parts: Iterator[dict[str, Checked]], again: set[str]) -> Iterator[dict[str, Checked]]:
        """Repassa cada resultado e grava de tempos em tempos."""
        self.kept.keep_only(self.crowd)
        self.kept.save(self.crowd, {}, [*self.changed, *again])
        waiting: dict[str, Checked] = {}
        done, saved_at = set(self.changed), time.monotonic()
        for part in parts:
            waiting |= part
            done |= part.keys()
            if time.monotonic() - saved_at >= SAVE_EVERY:
                self.kept.save(self.crowd, waiting, again - done)
                waiting, saved_at = {}, time.monotonic()
            yield part
        self.kept.save(self.crowd, waiting, again - done)

    def _conclude(self) -> None:
        """O que há de suspeito, sem as que o usuário já liberou, e o que pode ser suspenso."""
        held = self.gallery.quarantine
        found = [s for name in sorted((k for k, c in self.known.items() if c.found), key=self.crowd.at.__getitem__) for s in self.known[name].found]
        self.found = [s for s in found if s.sample not in held.released.get(s.identity_id, [])]
        if self.gallery.protect and self.found:
            out = Counter(s.person for s in held.samples if s.origin == FROM_GALLERY)
            self.plan = plan_suspensions(self.crowd, self.found, out, self.gallery.different_from)

    def step(self) -> bool:
        """Confere mais uma pessoa. Falso: terminou."""
        start = time.perf_counter()
        more = next(self._steps, False)
        self.spent += time.perf_counter() - start
        return more

    def advance(self) -> bool:
        """Uma volta do laço principal, que só espera: a conferência roda em outra linha de execução. Falso: terminou."""
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name=THREAD_NAME, daemon=True)
            self._thread.start()
        if self._thread.is_alive():
            return True
        if self.error is not None:
            raise self.error
        return False

    def _run(self) -> None:
        try:
            before = 0.0
            while not self.cancelled and self.step():
                time.sleep(min(self.spent - before, MAX_REST))
                before = self.spent
        except Exception as e:  # noqa: BLE001 - quem avisa é o laço principal
            self.error = e


class SuspectWatch:
    def __init__(self, gallery: Gallery) -> None:
        self.gallery = gallery
        self.database = gallery.store.database
        self._saved: list[tuple] | None = None  # como está no banco
        self.alerts: dict[str, dict] = {}  # alertas em aberto
        self.history: list[dict] = []  # os encerrados, com a justificativa que tinham
        self.version = 0  # muda quando os alertas ou a conferência mudam (para publicar)
        self.checked_at = 0.0
        self.checked_samples = 0
        self.cost_ms = 0.0  # tempo de processamento da última conferência
        self._last: Round | None = None  # a última conferência que terminou
        self._work: Round | None = None  # a que está em andamento
        self._again = False  # confere de novo mesmo sem mudança nas amostras: o usuário decidiu algo
        self._crowd: Crowd | None = None  # as amostras, já sem as que a última conferência suspendeu
        self._found: list[Suspicion] = []
        self._next_check = 0.0
        self._load()

    # --------------------------------------------------------- andamento ---
    def tick(self) -> str:
        """Uma volta do laço: começa uma conferência, se algo mudou, e recolhe a que terminou (a imagem não espera). Devolve o aviso de uma
        entrada que não combina ('' se não houver). Um erro aqui nunca para o cadastro nem o reconhecimento."""
        try:
            warning = self.take_entries()
            if self._work is not None:
                self._advance(self._work.advance())
            elif time.monotonic() >= self._next_check:
                self._next_check = time.monotonic() + CHECK_INTERVAL
                self._start()
            return warning
        except Exception as e:  # noqa: BLE001
            self._stop()
            if (text := error_text(t('conferir as amostras'), e)) is not None:
                log(text)
            return ''

    def check_now(self) -> None:
        """A conferência inteira de uma vez (comando do computador e testes)."""
        self.take_entries()
        self._recheck()
        self._start()
        while self._work is not None:
            self._advance(self._work.step())

    def _stop(self) -> None:
        if self._work is not None:
            self._work.cancelled = True
            self._work.kept.close()
            self._work = None

    def _recheck(self) -> None:
        """Recomeça já, mesmo que as amostras sejam as mesmas."""
        self._stop()
        self._again, self._next_check = True, 0.0

    def _start(self) -> None:
        before = self._last.crowd if self._last is not None else None
        if before is not None and before.stamp == self.gallery.index.stamp and not self._again:
            return
        work = Round(self.gallery, Crowd(self.gallery, before), self._last, Checks(self.gallery.checks_path))
        if before is None or work.changed or work.gone or self._again:
            self._work = work

    def _advance(self, more: bool) -> None:
        if not more and (work := self._work) is not None:
            self._work, self._last, self._again = None, work, False
            self._finish(work)
            work.crowd.release()

    # ----------------------------------------------------------- alertas ---
    def _finish(self, work: Round) -> None:
        now, before = time.time(), self.alerts
        people = {m.identity_id: m.person for m in work.crowd.members.values()}
        self._found, self._crowd = work.found, work.crowd
        self._suspend(work)
        current = self._current(now, work.plan)
        for key, alert in before.items():
            if key in current or alert['id'] not in people:
                continue  # ID apagado (ou juntado a outro): o registro dele também sai
            left = self._still_there(alert)
            if left and alert['tipo'] == ENTRY:  # vale enquanto alguma das que entraram estiver na galeria
                current[key] = {**alert, 'pessoa': people[alert['id']], 'amostras': left}
                continue
            if self._is_suspended(alert):
                continue  # já está no histórico como suspensa
            why = 'as evidências não existem mais' if left else 'a amostra não está mais na galeria'
            self.history.append({**alert, 'ate': now, 'fim': why})
            note(f'Suspeita encerrada em {alert["pessoa"]} ({alert["id"]}): {why}')
        self.history = [a for a in self.history if a['id'] in people][-MAX_HISTORY:]
        first, self.alerts, self.checked_at, self.checked_samples = not self.checked_at, current, now, self._crowd.total
        self.cost_ms = round(work.spent * 1000, 1)
        self.version += 1
        if current.keys() != before.keys() or first:
            note(f'Amostras conferidas: {self.checked_samples} em {self.cost_ms:.0f} ms, {self.count} sob suspeita')
        self._save()

    def _suspend(self, work: Round) -> None:
        """Suspende o que tem evidências fortes."""
        strong = [s for s in self._found if s.key in work.plan and not work.plan[s.key].refusal]
        if not strong or not self.gallery.protect:
            return
        rows = {(r.identity_id, r.drawer, r.position): r for name in {s.person for s in strong} for r in work.crowd.rows(name)}
        records = self.gallery.suspend([(s.identity_id, s.drawer == DARK, rows[s.identity_id, s.drawer, s.position].sample, work.plan[s.key])
                                        for s in strong])
        self._note_suspended(records)
        gone = {(r.identity_id, r.code) for r in records}
        self._found = [s for s in self._found if (s.identity_id, s.sample) not in gone]
        if records:  # as que ficaram mudaram de posição
            self._crowd = now = Crowd(self.gallery, work.crowd)
            now_at = {(r.identity_id, r.drawer, fingerprint(r.sample)): r.position
                      for person_id in {s.identity_id for s in self._found} for r in now.rows_of(person_id)}
            self._found = [replace(s, position=now_at[s.identity_id, s.drawer, s.sample]) for s in self._found]

    def _note_suspended(self, records: list[SuspendedSample]) -> None:
        for r in records:
            self.history.append({
                'id': r.identity_id, 'pessoa': r.person, 'tipo': OTHER_PERSON, 'parece_id': r.resembles_id,
                'parece': r.resembles, 'evidencias': r.evidence, 'medidas': r.measures, 'desde': r.since, 'ate': r.since,
                'amostras': [self._place(r)], 'fim': 'suspensa automaticamente', 'origem': r.origin})
            note(f'Amostra {r.code} de {r.person} ({r.identity_id}) {SUSPENDED}. Parece {r.resembles}: {"; ".join(r.evidence)}')

    def note_restored(self, records: list[SuspendedSample]) -> str:
        """Registra a restauração feita pelo usuário. Devolve a mensagem para ele."""
        for r in records:
            self.history.append({
                'id': r.identity_id, 'pessoa': r.person, 'tipo': OTHER_PERSON, 'parece_id': r.resembles_id,
                'parece': r.resembles, 'evidencias': r.evidence, 'medidas': r.measures, 'desde': r.since,
                'ate': time.time(), 'amostras': [self._place(r)], 'fim': 'restaurada pelo usuário', 'origem': r.origin})
            note(f'Amostra {r.code} de {r.person} ({r.identity_id}) restaurada: volta a ser usada e não será mais suspensa')
        self.version += 1
        self._save()
        n = len(records)
        if n == 1:
            return t('1 amostra restaurada em {person}. Ela volta a ser usada e não será mais suspensa', person=records[0].person)
        return t('{n} amostras restauradas em {person}. Elas voltam a ser usadas e não serão mais suspensas', n=n, person=records[0].person)

    @staticmethod
    def _place(r: SuspendedSample) -> dict:
        return {'amostra': r.code, 'gaveta': DARK if r.night else NORMAL, 'posicao': None}

    def _is_suspended(self, alert: dict) -> bool:
        held = {s.code for s in self.gallery.quarantine.of(alert['id'])}
        return all(a['amostra'] in held for a in alert['amostras'])

    def suspended_options(self) -> dict[str, list[SuspendedSample]]:
        """As escolhas da lista de restaurar: cada amostra, e todas de uma pessoa quando há mais de uma."""
        people: dict[str, list[SuspendedSample]] = {}
        for s in self.gallery.quarantine.samples:
            identity = self.gallery.get(s.identity_id)
            if identity is not None:
                people.setdefault(f'{self.gallery.display_name(identity)} ({s.identity_id})', []).append(s)
        every = {t('Todas de {who}', who=who): samples for who, samples in people.items() if len(samples) > 1}
        return every | {s.label: [s] for samples in people.values() for s in samples}

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: o registro dele sai agora, e a conferência recomeça sem ele."""
        self.gallery.entries = [e for e in self.gallery.entries if e[0].id != identity_id]
        self.alerts = {k: a for k, a in self.alerts.items() if identity_id not in (a['id'], a.get('parece_id'))}
        self.history = [a for a in self.history if a['id'] != identity_id]
        self._recheck()
        Checks(self.gallery.checks_path).forget(identity_id)  # de novo: a que foi cancelada agora podia ter gravado
        self.version += 1
        self._save()

    # -------------------------------------------- pessoas diferentes ---
    def _similar(self) -> list[tuple[tuple[str, str], float | None, bool]]:
        """Pares parecidos demais e pares já confirmados: (IDs, semelhança, confirmado?). Os sem resposta primeiro."""
        known = {(pair[0], pair[1]) for pair in self.gallery.quarantine.different}
        found = {(min(p.ids), max(p.ids)): p.similarity for p in (self._last.pairs.values() if self._last is not None else ())}
        pairs = [(ids, found.get(ids), ids in known) for ids in dict.fromkeys([*found, *sorted(known)])]
        alive = [p for p in pairs if len({self._who(i, False) for i in p[0]} - {None}) == 2]
        return sorted(alive, key=lambda p: (p[2], -(p[1] or 0)))

    def _who(self, identity_id: str, with_id: bool = True) -> str | None:
        identity = self.gallery.get(identity_id)
        if identity is None:
            return None
        return self.gallery.display_name(identity) + (f' ({identity.id})' if with_id else '')

    def pair_options(self) -> dict[str, tuple[tuple[str, str], bool]]:
        """As escolhas da lista de pares: texto -> (IDs, já confirmado?)."""
        return {t('{first} e {second}: diferentes' if known else '{first} e {second}', first=self._who(ids[0]), second=self._who(ids[1])): (ids, known)
                for ids, _, known in self._similar()}

    def set_different(self, ids: tuple[str, str], different: bool) -> str:
        """O usuário respondeu se os dois são pessoas diferentes. Devolve a mensagem para ele."""
        first, second = (self._who(i, False) for i in ids)
        if not self.gallery.set_different(ids, different):
            return t('Não foi possível gravar. Verifique o espaço em disco. Nenhuma alteração foi feita')
        self._recheck()
        self.version += 1
        if not different:
            text = t('Confirmação desfeita entre {first} e {second}. O que já está suspenso continua suspenso', first=first, second=second)
        elif self.gallery.protect:
            text = t('Confirmado: {first} e {second} são pessoas diferentes. Amostra de um no cadastro do outro pode ser suspensa', first=first, second=second)
        else:
            text = t('Confirmado: {first} e {second} são pessoas diferentes. A suspensão está desligada, então o App só avisa', first=first, second=second)
        note(f'{text} ({ids[0]} e {ids[1]})')
        return text

    def _current(self, now: float, plan: dict[tuple, Strong]) -> dict[str, dict]:
        """Os alertas desta conferência; os que já existiam mantêm a data, os novos vão para o log."""
        assert self._crowd is not None
        suspects = Counter(s.person for s in self._found)
        total = {name: int(self._crowd.sizes[self._crowd.at[name]]) for name in suspects}
        current: dict[str, dict] = {}
        for s in self._found:
            key = '|'.join(str(part) for part in s.key)
            alert = {'id': s.identity_id, 'pessoa': s.person, 'tipo': s.kind, 'parece_id': s.resembles_id,
                     'parece': s.resembles, 'evidencias': list(s.evidence), 'medidas': s.measures,
                     'amostras': [{'amostra': s.sample, 'gaveta': s.drawer, 'posicao': s.position}],
                     'desde': self.alerts.get(key, {}).get('desde', now)}
            if suspects[s.person] >= total[s.person] * MIXED:
                alert['atencao'] = (t('{suspects} das {total} amostras deste cadastro estão sob suspeita: a certa pode ser a outra parte',
                                      suspects=suspects[s.person], total=total[s.person]))
            if s.key in plan:
                alert['nao_suspensa'] = plan[s.key].refusal or t('não foi possível gravar em disco')
            current[key] = alert
            if key not in self.alerts:
                why = f'. Não foi suspensa: {alert["nao_suspensa"]}' if 'nao_suspensa' in alert else ''
                note(f'Amostra suspeita: {s.text()}{why}. {ONLY_WARNING}')
        return current

    def _still_there(self, alert: dict) -> list[dict]:
        """As amostras do alerta que continuam na galeria, com a posição de agora."""
        wanted = {a['amostra'] for a in alert['amostras']}
        assert self._crowd is not None
        return [{'amostra': mark, 'gaveta': r.drawer, 'posicao': r.position} for r in self._crowd.rows_of(alert['id'])
                if (mark := fingerprint(r.sample)) in wanted]

    def take_entries(self) -> str:
        """Confere o que acabou de entrar num cadastro que já existia, comparado com o que havia antes."""
        entries, self.gallery.entries = self.gallery.entries, []
        warnings = []
        if entries and (blocked := self.gallery.blocked):
            self.gallery.blocked = []
            self._note_suspended(blocked)
            warnings.append(t('ATENÇÃO: {n} amostra parece {who}, não {person}, e ficou suspensa' if len(blocked) == 1
                              else 'ATENÇÃO: {n} amostras parecem {who}, não {person}, e ficaram suspensas', n=len(blocked), who=blocked[0].resembles,
                              person=blocked[0].person))
        for identity, before, new in entries:
            name = self.gallery.display_name(identity)
            verdict = entry_evidence(new, before, partial(self.gallery.closest_other, name))
            if verdict is None:
                continue
            who, evidence, measures = verdict
            fresh = {id(e) for e in new}
            samples = [{'amostra': fingerprint(r.sample), 'gaveta': r.drawer, 'posicao': r.position}
                       for r in Crowd.rows_in(identity, name) if id(r.sample) in fresh]
            if not samples:
                continue
            resembles = self.gallery.by_name(who)
            self.alerts[f'{identity.id}|{samples[0]["amostra"]}|{ENTRY}|{who}'] = {
                'id': identity.id, 'pessoa': name, 'tipo': ENTRY, 'parece_id': resembles.id if resembles else None,
                'parece': who, 'evidencias': evidence, 'medidas': measures, 'amostras': samples, 'desde': time.time()}
            note(f'Amostras suspeitas: {len(samples)} novas em {name} ({identity.id}): {ENTRY}'
                f'{f" ({who})" if who else ""}. {"; ".join(evidence)}. {ONLY_WARNING}')
            warnings.append(t('ATENÇÃO: as amostras novas não combinam com {name} e parecem {who}. Confira em Amostras suspeitas' if who
                              else 'ATENÇÃO: as amostras novas não combinam com {name}. Confira em Amostras suspeitas', name=name, who=who))
        if warnings:
            self.version += 1
            self._save()
        return joined('. ', warnings) if warnings else ''

    # ---------------------------------------------------------- consulta ---
    @property
    def count(self) -> int:
        """Quantas amostras estão em algum alerta."""
        return len({(a['id'], s['amostra']) for a in self.alerts.values() for s in a['amostras']})

    def text(self) -> str:
        """Os alertas em aberto, por extenso (comando --suspects do computador)."""
        lines = [f'{self.checked_samples} amostras conferidas em {self.cost_ms:.0f} ms: {self.count} sob suspeita. '
                 f'{len(self.gallery.quarantine.samples)} suspensas. {LEGEND}']
        for a in sorted(self.alerts.values(), key=lambda a: (a['pessoa'], -a['desde'])):
            who = f' ({a["parece"]}, {a["parece_id"]})' if a['parece'] else ''
            lines.append(f'\n{a["pessoa"]} ({a["id"]}): {a["tipo"]}{who}, desde '
                         f'{time.strftime("%d/%m/%Y %H:%M", time.localtime(a["desde"]))}')
            lines += [f'  - {e}' for e in a['evidencias'] + [a[k] for k in ('atencao', 'nao_suspensa') if k in a]]
            lines += [f'  amostra {s["amostra"]}: a {s["posicao"]}ª de {s["gaveta"]}' for s in a['amostras']]
        for ids, value, known in self._similar():
            like = f', semelhança {value:.2f}'.replace('.', ',') if value is not None else ''
            lines.append(f'\nPAR PARECIDO {self._who(ids[0])} e {self._who(ids[1])}{like}: '
                         + ('confirmado como pessoas diferentes' if known else 'possivelmente a mesma pessoa com dois nomes, ou parentes'))
        for r in self.gallery.quarantine.samples:
            lines += [f'\nSUSPENSA {r.label}, {r.identity_id}, desde '
                      f'{time.strftime("%d/%m/%Y %H:%M", time.localtime(r.since))}'] + [f'  - {e}' for e in r.evidence]
        return '\n'.join(lines)

    # ---------------------------------------------------------- registro ---
    def _load(self) -> None:
        old = self.gallery.store.path.with_name('suspects.json')  # até a 1.8.0
        if old.exists():
            self._bring(old)
            return
        for person_id, key, since, until, content in self.database.rows('SELECT person_id, key, since, until, content FROM alerts ORDER BY id'):
            alert = {'id': person_id, 'desde': since, **({} if until is None else {'ate': until}), **json.loads(content)}
            if key is None:
                self.history.append(alert)
            else:
                self.alerts[key] = alert
        self._saved = self._rows_to_save()

    def _bring(self, old: Path) -> None:
        """Passa o arquivo antigo para o banco."""
        try:
            raw = json.loads(old.read_text(encoding='utf-8'))
            needed = {'id', 'pessoa', 'tipo', 'parece', 'parece_id', 'evidencias', 'amostras', 'desde'}
            if not all(needed <= a.keys() for a in [*raw['alertas'].values(), *raw['historico']]):
                raise ValueError(t('alerta incompleto'))
            self.alerts, self.history = raw['alertas'], raw['historico']
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log(t('Registro de amostras suspeitas ilegível ({error}): será reiniciado. A galeria não é afetada', error=type(e).__name__))
            old.unlink()  # os alertas são refeitos pela conferência
            return
        if self._save():
            old.unlink()  # os alertas são refeitos pela conferência: não há o que guardar

    def _rows_to_save(self) -> list[tuple]:
        people = {i.id for i in self.gallery.identities}
        listed = [(None, a) for a in self.history] + list(self.alerts.items())
        return [(a['id'], key, a['desde'], a.get('ate'), json.dumps({k: v for k, v in a.items() if k not in ('id', 'desde', 'ate')}, ensure_ascii=False))
                for key, a in listed if a['id'] in people]

    def _save(self) -> bool:
        """Grava, se algo mudou. Falso: não deu, e a próxima conferência tenta de novo."""
        rows = self._rows_to_save()
        if rows == self._saved:
            return True
        self._saved = None
        try:
            with self.database.change() as db:
                db.execute('DELETE FROM alerts')
                db.executemany('INSERT INTO alerts (person_id, key, since, until, content) VALUES (?, ?, ?, ?, ?)', rows)
        except (OSError, sqlite3.IntegrityError) as e:  # a pessoa pode ainda não ter sido gravada
            if (text := error_text(t('gravar o registro de amostras suspeitas'), e)) is not None:
                log(text)
            return False
        self._saved = rows
        return True
