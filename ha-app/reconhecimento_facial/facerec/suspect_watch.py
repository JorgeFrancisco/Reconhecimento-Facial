"""Acompanha as amostras suspeitas da galeria: confere quando ela muda, registra, avisa e suspende.

Só é suspensa, e de forma reversível, a amostra que é de outra pessoa com evidências fortes
(`plan_suspensions`); as outras suspeitas são só aviso. Nada é apagado. O registro (suspects.json, ao lado da galeria) guarda cada alerta com a
justificativa e as amostras envolvidas, sem imagem e sem os números do rosto.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import replace
from collections import Counter
from collections.abc import Iterator

from .gallery import Gallery
from .gallery.suspects import (
    DARK, ENTRY, NORMAL, OTHER_PERSON, Pair, Row, Strong, Suspicion, alike_pairs, entry_evidence, fingerprint, inspect,
    plan_suspensions, snapshot,
)
from .gallery.suspended import FROM_GALLERY, SuspendedSample
from .log import error_text, log

CHECK_INTERVAL = 60.0  # s entre conferências, e só se alguma amostra mudou
MAX_HISTORY = 200  # alertas encerrados que ficam no registro
MIXED = 1 / 3  # com essa parte do cadastro sob suspeita, não dá para saber qual é a pessoa certa
ATTRIBUTES_MAX = 15000  # o HA não guarda atributos com mais de 16 KB
ONLY_WARNING = 'Apenas aviso: ela permanece em uso'
SUSPENDED = 'suspensa: fora do reconhecimento, guardada e pode ser restaurada'
LEGEND = 'As suspeitas permanecem em uso; as suspensas ficam guardadas, fora do reconhecimento, e podem ser restauradas'


class SuspectWatch:
    def __init__(self, gallery: Gallery) -> None:
        self.gallery = gallery
        self.path = gallery.store.path.with_name('suspects.json')
        self.alerts: dict[str, dict] = {}  # alertas em aberto
        self.history: list[dict] = []  # os encerrados, com a justificativa que tinham
        self.version = 0  # muda quando os alertas ou a conferência mudam (para publicar)
        self.checked_at = 0.0
        self.checked_samples = 0
        self.cost_ms = 0.0  # tempo de processamento da última conferência
        self._rows: list[Row] = []
        self._seen: list[tuple] | None = None  # amostras da última conferência
        self._work: Iterator[list[Suspicion]] | None = None
        self._found: list[Suspicion] = []
        self._pairs: list[Pair] = []  # cadastros parecidos demais, na última conferência
        self._new_pairs: list[Pair] = []  # ... e na que está em andamento
        self._spent = 0.0
        self._next_check = 0.0
        self._load()

    # --------------------------------------------------------- andamento ---
    def tick(self) -> str:
        """Uma volta do laço: confere no máximo uma pessoa (a imagem não espera). Devolve o aviso de uma
        entrada que não combina ('' se não houver). Um erro aqui nunca para o cadastro nem o reconhecimento."""
        try:
            warning = self.take_entries()
            if self._work is not None:
                self._step()
            elif time.monotonic() >= self._next_check:
                self._next_check = time.monotonic() + CHECK_INTERVAL
                self._start()
            return warning
        except Exception as e:  # noqa: BLE001
            self._work = None
            if (text := error_text('conferir as amostras', e)) is not None:
                log(text)
            return ''

    def check_now(self) -> None:
        """A conferência inteira de uma vez (comando do computador e testes)."""
        self.take_entries()
        self._seen = self._work = None
        self._start()
        while self._work is not None:
            self._step()

    def _start(self) -> None:
        rows = snapshot(self.gallery)
        # as amostras guardadas em _rows continuam vivas: o id() delas não é reaproveitado
        seen = [(r.identity_id, r.person, r.drawer, id(r.sample)) for r in rows]
        if seen == self._seen:
            return
        self._rows, self._seen, self._found, self._spent = rows, seen, [], 0.0
        self._new_pairs = []
        self._work = self._inspection(rows)

    def _inspection(self, rows: list[Row]) -> Iterator[list[Suspicion]]:
        yield from inspect(rows)
        for pairs in alike_pairs(rows, self._found):
            self._new_pairs += pairs
            yield []

    def _step(self) -> None:
        assert self._work is not None
        start = time.perf_counter()
        found = next(self._work, None)
        self._spent += time.perf_counter() - start
        if found is None:
            self._work = None
            self._finish()
        else:
            self._found += found

    # ----------------------------------------------------------- alertas ---
    def _finish(self) -> None:
        now, before = time.time(), self.alerts
        people = {r.identity_id: r.person for r in self._rows}
        self._found = [s for s in self._found if s.sample not in self.gallery.quarantine.released.get(s.identity_id, [])]
        self._pairs = self._new_pairs
        plan = self._suspend()
        current = self._current(now, plan)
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
            log(f'Suspeita encerrada em {alert["pessoa"]} ({alert["id"]}): {why}')
        self.history = [a for a in self.history if a['id'] in people][-MAX_HISTORY:]
        self.alerts, self.checked_at, self.checked_samples = current, now, len(self._rows)
        self.cost_ms = round(self._spent * 1000, 1)
        self.version += 1
        if current.keys() != before.keys() or not self.path.exists():
            log(f'Amostras conferidas: {self.checked_samples} em {self.cost_ms:.0f} ms, {self.count} sob suspeita')
        self._save()

    def _suspend(self) -> dict[tuple, Strong]:
        """Suspende o que tem evidências fortes. Devolve por que as outras não foram suspensas."""
        if not self.gallery.protect:
            return {}
        out = Counter(s.person for s in self.gallery.quarantine.samples if s.origin == FROM_GALLERY)
        plan = plan_suspensions(self._rows, self._found, out, self.gallery.different_from)
        rows = {(r.identity_id, r.drawer, r.position): r for r in self._rows}
        wanted = [(s.identity_id, s.drawer == DARK, rows[s.identity_id, s.drawer, s.position].sample, plan[s.key])
                  for s in self._found if s.key in plan and not plan[s.key].refusal]
        records = self.gallery.suspend(wanted) if wanted else []
        self._note_suspended(records)
        gone = {(r.identity_id, r.code) for r in records}
        self._found = [s for s in self._found if (s.identity_id, s.sample) not in gone]
        if records:  # as que ficaram mudaram de posição
            self._rows, people = snapshot(self.gallery), {s.identity_id for s in self._found}
            now_at = {(r.identity_id, r.drawer, fingerprint(r.sample)): r.position for r in self._rows if r.identity_id in people}
            self._found = [replace(s, position=now_at[s.identity_id, s.drawer, s.sample]) for s in self._found]
        return plan

    def _note_suspended(self, records: list[SuspendedSample]) -> None:
        for r in records:
            self.history.append({
                'id': r.identity_id, 'pessoa': r.person, 'tipo': OTHER_PERSON, 'parece_id': r.resembles_id,
                'parece': r.resembles, 'evidencias': r.evidence, 'medidas': r.measures, 'desde': r.since, 'ate': r.since,
                'amostras': [self._place(r)], 'fim': 'suspensa automaticamente', 'origem': r.origin})
            log(f'Amostra {r.code} de {r.person} ({r.identity_id}) {SUSPENDED}. Parece {r.resembles}: {"; ".join(r.evidence)}')

    def note_restored(self, records: list[SuspendedSample]) -> str:
        """Registra a restauração feita pelo usuário. Devolve a mensagem para ele."""
        for r in records:
            self.history.append({
                'id': r.identity_id, 'pessoa': r.person, 'tipo': OTHER_PERSON, 'parece_id': r.resembles_id,
                'parece': r.resembles, 'evidencias': r.evidence, 'medidas': r.measures, 'desde': r.since,
                'ate': time.time(), 'amostras': [self._place(r)], 'fim': 'restaurada pelo usuário', 'origem': r.origin})
            log(f'Amostra {r.code} de {r.person} ({r.identity_id}) restaurada: volta a ser usada e não será mais suspensa')
        self.version += 1
        self._save()
        n = len(records)
        if n == 1:
            return f'1 amostra restaurada em {records[0].person}. Ela volta a ser usada e não será mais suspensa'
        return f'{n} amostras restauradas em {records[0].person}. Elas voltam a ser usadas e não serão mais suspensas'

    @staticmethod
    def _place(r: SuspendedSample) -> dict:
        return {'amostra': r.code, 'gaveta': DARK if r.night else NORMAL, 'posicao': r.index + 1 if r.origin == FROM_GALLERY else None}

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
        every = {f'Todas de {who}': samples for who, samples in people.items() if len(samples) > 1}
        return every | {s.label: [s] for samples in people.values() for s in samples}

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: o registro dele sai agora, e a conferência recomeça sem ele."""
        self.gallery.entries = [e for e in self.gallery.entries if e[0].id != identity_id]
        self.alerts = {k: a for k, a in self.alerts.items() if identity_id not in (a['id'], a.get('parece_id'))}
        self.history = [a for a in self.history if a['id'] != identity_id]
        self._seen = self._work = None
        self._next_check = 0.0
        self.version += 1
        self._save()

    # -------------------------------------------- pessoas diferentes ---
    def _similar(self) -> list[tuple[tuple[str, str], float | None, bool]]:
        """Pares parecidos demais e pares já confirmados: (IDs, semelhança, confirmado?). Os sem resposta primeiro."""
        known = {(pair[0], pair[1]) for pair in self.gallery.quarantine.different}
        found = {(min(p.ids), max(p.ids)): p.similarity for p in self._pairs}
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
        return {f'{self._who(ids[0])} e {self._who(ids[1])}{": diferentes" if known else ""}': (ids, known)
                for ids, _, known in self._similar()}

    def pairs_report(self) -> dict:
        """Os pares parecidos, para o HA. O total conta só os que esperam resposta."""
        shown = [{'pessoas': [self._who(i, False) for i in ids], 'ids': list(ids), 'confirmado': known,
                  **({'semelhanca': round(value, 2)} if value is not None else {})}
                 for ids, value, known in self._similar()]
        waiting = sum(not p['confirmado'] for p in shown)
        return self._fit({'pares': shown, 'total': waiting}, shown)

    def set_different(self, ids: tuple[str, str], different: bool) -> str:
        """O usuário respondeu se os dois são pessoas diferentes. Devolve a mensagem para ele."""
        first, second = (self._who(i, False) for i in ids)
        if not self.gallery.set_different(ids, different):
            return 'Não foi possível gravar. Verifique o espaço em disco. Nenhuma alteração foi feita'
        self._seen = self._work = None  # confere de novo já, com a resposta
        self._next_check = 0.0
        self.version += 1
        if not different:
            text = f'Confirmação desfeita entre {first} e {second}. O que já está suspenso continua suspenso'
        elif self.gallery.protect:
            text = f'Confirmado: {first} e {second} são pessoas diferentes. Amostra de um no cadastro do outro pode ser suspensa'
        else:
            text = f'Confirmado: {first} e {second} são pessoas diferentes. A suspensão está desligada, então o App só avisa'
        log(f'{text} ({ids[0]} e {ids[1]})')
        return text

    def _current(self, now: float, plan: dict[tuple, Strong]) -> dict[str, dict]:
        """Os alertas desta conferência; os que já existiam mantêm a data, os novos vão para o log."""
        total, suspects = Counter(r.person for r in self._rows), Counter(s.person for s in self._found)
        current: dict[str, dict] = {}
        for s in self._found:
            key = '|'.join(str(part) for part in s.key)
            alert = {'id': s.identity_id, 'pessoa': s.person, 'tipo': s.kind, 'parece_id': s.resembles_id,
                     'parece': s.resembles, 'evidencias': list(s.evidence), 'medidas': s.measures,
                     'amostras': [{'amostra': s.sample, 'gaveta': s.drawer, 'posicao': s.position}],
                     'desde': self.alerts.get(key, {}).get('desde', now)}
            if suspects[s.person] >= total[s.person] * MIXED:
                alert['atencao'] = (f'{suspects[s.person]} das {total[s.person]} amostras deste cadastro estão sob '
                                    'suspeita: a certa pode ser a outra parte')
            if s.key in plan:
                alert['nao_suspensa'] = plan[s.key].refusal or 'não foi possível gravar em disco'
            current[key] = alert
            if key not in self.alerts:
                why = f'. Não foi suspensa: {alert["nao_suspensa"]}' if 'nao_suspensa' in alert else ''
                log(f'Amostra suspeita: {s.text()}{why}. {ONLY_WARNING}')
        return current

    def _still_there(self, alert: dict) -> list[dict]:
        """As amostras do alerta que continuam na galeria, com a posição de agora."""
        wanted = {a['amostra'] for a in alert['amostras']}
        return [{'amostra': mark, 'gaveta': r.drawer, 'posicao': r.position} for r in self._rows
                if r.identity_id == alert['id'] and (mark := fingerprint(r.sample)) in wanted]

    def take_entries(self) -> str:
        """Confere o que acabou de entrar num cadastro que já existia, comparado com o que havia antes."""
        entries, self.gallery.entries = self.gallery.entries, []
        warnings = []
        if entries and (blocked := self.gallery.blocked):
            self.gallery.blocked = []
            self._note_suspended(blocked)
            warnings.append(f'ATENÇÃO: {len(blocked)} {"amostra parece" if len(blocked) == 1 else "amostras parecem"} '
                            f'{blocked[0].resembles}, não {blocked[0].person}, e {"ficou suspensa" if len(blocked) == 1 else "ficaram suspensas"}')
        for identity, before, new in entries:
            name = self.gallery.display_name(identity)
            others: dict[str, list] = {}
            for other in self.gallery.identities:
                if (other_name := self.gallery.display_name(other)) != name:
                    others.setdefault(other_name, []).extend(other.all_prototypes)
            verdict = entry_evidence(new, before, others)
            if verdict is None:
                continue
            who, evidence, measures = verdict
            fresh = {id(e) for e in new}
            samples = [{'amostra': fingerprint(r.sample), 'gaveta': r.drawer, 'posicao': r.position}
                       for r in snapshot(self.gallery) if r.identity_id == identity.id and id(r.sample) in fresh]
            if not samples:
                continue
            resembles = self.gallery.by_name(who)
            self.alerts[f'{identity.id}|{samples[0]["amostra"]}|{ENTRY}|{who}'] = {
                'id': identity.id, 'pessoa': name, 'tipo': ENTRY, 'parece_id': resembles.id if resembles else None,
                'parece': who, 'evidencias': evidence, 'medidas': measures, 'amostras': samples, 'desde': time.time()}
            log(f'Amostras suspeitas: {len(samples)} novas em {name} ({identity.id}): {ENTRY}'
                f'{f" ({who})" if who else ""}. {"; ".join(evidence)}. {ONLY_WARNING}')
            like = f' e parecem {who}' if who else ''
            warnings.append(f'ATENÇÃO: as amostras novas não combinam com {name}{like}. Confira em Amostras suspeitas')
        if warnings:
            self.version += 1
            self._save()
        return '. '.join(warnings)

    # ---------------------------------------------------------- consulta ---
    @property
    def count(self) -> int:
        """Quantas amostras estão em algum alerta."""
        return len({(a['id'], s['amostra']) for a in self.alerts.values() for s in a['amostras']})

    def report(self) -> dict:
        """Os alertas em aberto, os mais novos primeiro, para o HA (cabe no limite de atributos dele)."""
        shown = []
        for a in sorted(self.alerts.values(), key=lambda a: -a['desde']):
            shown.append({**{k: v for k, v in a.items() if v is not None},
                          'desde': time.strftime('%d/%m/%Y %H:%M', time.localtime(a['desde']))})
        result = {
            'alertas': shown, 'total_de_alertas': len(shown), 'amostras_conferidas': self.checked_samples,
            'conferido_em': time.strftime('%d/%m/%Y %H:%M', time.localtime(self.checked_at)) if self.checked_at else None,
            'tempo_ms': self.cost_ms, 'observacao': LEGEND,
        }
        return self._fit(result, shown)

    @staticmethod
    def _fit(result: dict, shown: list) -> dict:
        while shown and len(json.dumps(result).encode()) > ATTRIBUTES_MAX:
            shown.pop()  # os que não couberam estão no registro e no log
        return result

    def suspended_report(self) -> dict:
        """As amostras suspensas, as mais novas primeiro, para o HA."""
        shown = [{'id': s.identity_id, 'pessoa': s.person, **self._place(s), 'parece': s.resembles,
                  'parece_id': s.resembles_id, 'evidencias': s.evidence, 'origem': s.origin,
                  'desde': time.strftime('%d/%m/%Y %H:%M', time.localtime(s.since))}
                 for s in sorted(self.gallery.quarantine.samples, key=lambda s: -s.since)]
        return self._fit({'suspensas': shown, 'total': len(shown), 'observacao': LEGEND}, shown)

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
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            needed = {'id', 'pessoa', 'tipo', 'parece', 'parece_id', 'evidencias', 'amostras', 'desde'}
            if not all(needed <= a.keys() for a in [*raw['alertas'].values(), *raw['historico']]):
                raise ValueError('alerta incompleto')
            self.alerts, self.history = raw['alertas'], raw['historico']
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log(f'Registro de amostras suspeitas ilegível ({type(e).__name__}): será reiniciado. A galeria não é afetada')
            try:
                os.replace(self.path, self.path.with_name(self.path.name + '.ilegivel'))
            except OSError:
                pass

    def _save(self) -> None:
        tmp = self.path.with_name(self.path.name + '.tmp')
        try:
            tmp.write_text(json.dumps({'alertas': self.alerts, 'historico': self.history}, ensure_ascii=False, indent=1),
                           encoding='utf-8')
            os.replace(tmp, self.path)
        except OSError as e:
            if (text := error_text('gravar o registro de amostras suspeitas', e)) is not None:
                log(text)
