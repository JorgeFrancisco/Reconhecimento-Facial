"""O cadastro: as pessoas no banco do App (app.db), as amostras num banco só delas (samples.db) e a foto em arquivo.

    app.db                 nome, cor e data de cada pessoa, quais amostras são dela e as suspensões
    samples.db             os números das amostras, de onde vieram e os do segundo modelo (ver sample_file.py)
    people/<ID>/photo.jpg  a melhor foto

Ordem de toda gravação: as amostras novas, o banco do App e, por último, a saída das que sobraram. Uma queda no meio deixa no máximo
amostras que o banco do App não conhece, apagadas ao abrir. Se ele vier da cópia, ou tiver recomeçado vazio, vale o contrário: as
amostras voltam para ele, e só o nome e as suspensões mais novas que a cópia precisam ser refeitos.

O arquivo único (gallery.json, com photos/, suspended.json e gallery_second.json) continua sendo o formato de troca: cópia para
outra instalação, cópia diária e backup antigo. Ele, as pastas da 1.8.0 e os arquivos de amostra da 1.9.0 à 1.11.0 são convertidos ao
abrir, conferidos, e ficam guardados 30 dias.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import threading
import time
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..database import Database
from ..log import error_text, log
from .clean import VALID_ID, clean_entry
from .photos import PhotoStore
from .sample import Sample, numbers, pack, unpack
from .sample_file import NAME as SAMPLES_DB
from .sample_file import Pair, SampleFile, Stored, info_values, to_blob
from .store import (
    OLD_COPY_KEEP, SCHEMA_VERSION, EmbeddingModel, GalleryStore, NewerGalleryError, OtherModelError, expired, forget_in,
)
from .suspects import fingerprint
from .suspended import Held, SuspendedSample, drop_suspended, file_text, read_file
from .suspended import NAME as SUSPENDED

DATABASE, FOLDER, PHOTO = 'app.db', 'people', 'photo.jpg'
SAMPLES, SAMPLE, SECOND = 'samples', 'sample.json', 'second.json'  # da 1.9.0 à 1.11.0: people/<ID>/samples/<código>/
SINGLE_SECOND = 'gallery_second.json'  # as do segundo modelo de todos, no formato de troca
KEPT = '.anterior'  # os do formato antigo, guardados para poder voltar
OLD_ENDINGS = (KEPT, '.formato3', '.migrada')  # os dois últimos, de versões mais antigas
SAMPLE_VERSION = 5  # do sample.json
CODE = re.compile(r'[0-9a-f]{10}')
DRAWERS = {'prototypes': 'normal', 'night_prototypes': 'baixa'}
READY = 'people_ready'  # o cadastro já está no banco
# muda a cada reconhecimento, e não é cadastro: fica no histórico; sem ele, num ajuste do banco, gravado ao sair
ACTIVITY = ('recognitions', 'last_seen', 'last_room', 'face_light')


class PeoplePhotos(PhotoStore):
    """As fotos dentro da pasta de cada pessoa; antes da conversão, na pasta única."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder.with_name('photos'))
        self.folder = folder

    def path(self, identity_id: str) -> Path:
        return self.folder / identity_id / PHOTO if self.folder.is_dir() else super().path(identity_id)


@dataclass
class _Person:
    """O que já está no disco."""

    row: tuple = ()
    light: dict[str, str] = field(default_factory=dict)  # código -> luminosidade
    original: str | None = None
    paired: set[str] = field(default_factory=set)  # com o par do segundo modelo
    active: set[str] = field(default_factory=set)  # em uso, como foi lido ou gravado pela última vez


def entries_of(item: dict) -> dict[str, tuple[str, Sample]]:
    """Código -> (luminosidade, amostra). Os mesmos números duas vezes são uma amostra só."""
    found: dict[str, tuple[str, Sample]] = {}
    for drawer, light in DRAWERS.items():
        for raw in item.get(drawer) or []:
            sample = unpack(raw)
            found.setdefault(fingerprint(sample), (light, sample))
    return found


class PeopleStore:
    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = (),
                 model: EmbeddingModel | None = None, database: Database | None = None) -> None:
        """`path`: onde ficava o arquivo único; os bancos e a pasta das pessoas ficam ao lado."""
        self._first_copy: threading.Thread | None = None
        self.path, self.model = path, model
        self.folder = path.with_name(FOLDER)
        self.database = database or Database(path.with_name(DATABASE))
        self.samples = SampleFile(path.with_name(SAMPLES_DB))
        self._built = path.with_name(SAMPLES_DB + '.novo')  # convertido e conferido, ainda fora do lugar
        self.single = GalleryStore(path, legacy_path, initial_paths, model)
        self.photos = PeoplePhotos(self.folder)
        self.held = Held(self.save_held)
        self.activity_apart = False  # a atividade é guardada no histórico
        self._single_suspended, self._single_second = path.with_name(SUSPENDED), path.with_name(SINGLE_SECOND)
        self._new = self.folder.with_name(FOLDER + '.tmp')
        self._people: dict[str, _Person] = {}
        self._items: list[dict] = []  # só até a conversão: as pessoas que ainda estão no formato anterior
        self._old_pairs: dict = {}  # idem, os números do segundo modelo
        self._touched: set[str] = set()  # com amostra nova que o banco do App ainda não conhece, ou com amostra suspensa
        self._unread: set[str] = set()  # sem nenhuma amostra legível: fora do reconhecimento, mas não apagadas

    # ----------------------------------------------------------- leitura ---
    @property
    def ready(self) -> bool:
        return bool(self.database.get(READY)) and self.samples.known

    def load(self) -> tuple[list[dict], bool]:
        """Devolve (pessoas, precisa gravar)."""
        if not self.database.get(READY):
            old = self._read_old()
            if old is None:  # as amostras já são as de agora: é o banco do App que se perdeu
                self.database.set(**{READY: True, 'recovered': True})
            else:
                self._items, held, self._old_pairs = old
                self.held.samples, self.held.released, self.held.different = held.samples, held.released, held.different
                try:
                    self._convert()
                except OSError as e:  # disco cheio: tudo continua nos arquivos de antes, e `save` tenta de novo
                    log(error_text('passar o cadastro para o banco do App', e) or '')
                    return self._items, True
        if not self.samples.known and not self._built.exists():
            stored, pairs = self._folder_samples()
            try:
                self._build(stored, pairs)
            except OSError as e:
                log(error_text('passar as amostras para o banco', e) or '')
                return self._read(stored), True
        self._open_samples()
        if self.database.get('recovered'):
            self._adopt()
        return self._read(), False

    def _open_samples(self) -> None:
        self._finish_conversion()
        self.samples.start()
        made_with = self.samples.get('model')
        if self.model is not None and made_with not in (None, self.model.name):
            raise OtherModelError(f'amostras feitas com outro modelo de reconhecimento ({made_with}; o deste App é {self.model.name}). Elas não se '
                                  'comparam: volte à versão anterior do App ou cadastre as pessoas novamente')
        if self.model is not None and made_with is None:
            self.samples.set(model=self.model.name)

    def _person_folders(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir() if p.is_dir() and VALID_ID.fullmatch(p.name)) if self.folder.is_dir() else []

    def _adopt(self) -> None:
        """O banco do App voltou da cópia, ou recomeçou: as amostras que ele não conhece são do cadastro."""
        known = {i for i, in self.database.rows('SELECT id FROM people')}
        found: dict[str, list[tuple]] = {}
        for person_id, *sample in self.samples.rows('SELECT person_id, code, at FROM samples'):
            found.setdefault(person_id, []).append(tuple(sample))
        with self.database.change() as db:
            for person_id, samples in found.items():
                if person_id not in known:
                    oldest = min((at for _, at in samples if at), default=time.time())
                    db.execute('INSERT INTO people (id, created_at) VALUES (?, ?)', (person_id, oldest))
                    log(f'{person_id}: cadastro refeito pelas {len(samples)} amostras guardadas. O nome precisa ser informado de novo')
                db.executemany('INSERT INTO samples (person_id, code) VALUES (?, ?) ON CONFLICT DO NOTHING', [(person_id, code) for code, _ in samples])
            self.database.set(recovered=None)

    def _read(self, source: list[Stored] | None = None, repair: bool = True) -> list[dict]:
        """Junta o que o banco do App diz das amostras com os números delas.

        `source`: as amostras, se ainda não estão no banco. `repair`: tira a sobra de uma gravação interrompida e traz da cópia as estragadas.
        """
        repair = repair and source is None
        stored = source if source is not None else list(self.samples.read(self.model.size if self.model is not None else None))
        if any(s.sample is None for s in stored):
            stored = self._heal(stored, repair)
        listed, mine = self._by_person(stored)
        activity = self.database.get('activity', {})
        self._people, self._items, self._unread, items = {}, [], set(), []
        self.held.samples, self.held.released = [], {}
        for row in self.database.rows('SELECT id, name, hue, created_at, photo_score, photo_version FROM people ORDER BY created_at, id'):
            person_id = row[0]
            chosen = self._read_person(row, mine.get(person_id, []))
            if not chosen:
                self._unread.add(person_id)
                log(f'{person_id}: nenhuma amostra legível, a pessoa ficou fora do reconhecimento. As outras não são afetadas')
                continue
            items.append({
                'id': person_id, 'name': row[1], 'hue': row[2], 'created_at': row[3], 'photo_score': row[4], 'photo_score_version': row[5],
                **{drawer: [s.sample for s in chosen if s.light == light] for drawer, light in DRAWERS.items()},
                **{k: v for k, v in activity.get(person_id, {}).items() if k in ACTIVITY}})
        self.held.different = [list(pair) for pair in self.database.rows('SELECT one, other FROM different_people')]
        self._touched = {s.identity_id for s in self.held.samples}
        if repair:
            self._clean({(s.person_id, s.code) for s in stored}, listed)
        return items

    def _by_person(self, stored: list[Stored]) -> tuple[Collection[tuple[str, str]], dict[str, list[tuple[Stored, tuple]]]]:
        """(as amostras que o banco do App conhece; as de cada pessoa, com o que ele diz delas)."""
        listed: dict[tuple[str, str], tuple] = {(person_id, code): tuple(rest) for person_id, code, *rest in self.database.rows(
            'SELECT s.person_id, code, original, released, since, origin, resembles_id, resembles, evidence, measures '
            'FROM samples s LEFT JOIN suspensions ON sample_id = s.id')}
        mine: dict[str, list[tuple[Stored, tuple]]] = {}
        for s in stored:
            if s.sample is not None and (rest := listed.get((s.person_id, s.code))) is not None:
                mine.setdefault(s.person_id, []).append((s, rest))
        return listed.keys(), mine

    def _read_person(self, row: tuple, samples: list[tuple[Stored, tuple]]) -> list[Stored]:
        """As amostras em uso de uma pessoa, na ordem; as suspensas vão para `held`."""
        person_id, name = row[0], row[1]
        person = self._people[person_id] = _Person(row)
        active: list[tuple[tuple, Stored]] = []
        set_aside: list[tuple[tuple, Stored]] = []
        for s, (original, released, since, origin, resembles_id, resembles, evidence, measures) in samples:
            assert s.sample is not None
            person.light[s.code] = s.light
            person.original = s.code if original else person.original
            if s.paired:
                person.paired.add(s.code)
            if released:
                self.held.released.setdefault(person_id, []).append(s.code)
            at = s.sample.info.at if s.sample.info is not None else None
            (active if since is None else set_aside).append(((not original, at or 0.0, s.code), s))
            if since is not None:
                self.held.samples.append(SuspendedSample(
                    s.code, person_id, name or f'Desconhecido ({person_id})', origin, s.light == 'baixa', since, resembles, resembles_id,
                    json.loads(evidence or '[]'), json.loads(measures or '{}'), s.sample, bool(original)))
        chosen = [s for _, s in sorted(active or set_aside, key=lambda a: a[0])]  # a única amostra de alguém continua em uso, mesmo suspensa
        person.active = {s.code for s in chosen}
        return chosen

    def _heal(self, stored: list[Stored], repair: bool) -> list[Stored]:
        """As que não conferem voltam da cópia. As que não puderem voltar ficam guardadas, sem uso."""
        size = self.model.size if self.model is not None else next((len(s.sample) for s in stored if s.sample is not None), 1)
        broken = [s.id for s in stored if s.sample is None]
        back = {s.id: s for s in self.samples.recover(broken, size)} if repair else {}
        if back:
            log(f'Banco das amostras: {len(back)} amostras estragadas recuperadas da cópia de segurança')
        if repair:
            for s in stored:
                if s.sample is None and s.id not in back:
                    log(f'{s.person_id}: a amostra {s.code} está ilegível e ficou sem uso, sem apagar nada. As outras continuam')
        return [back[s.id]._replace(paired=s.paired) if s.id in back else s for s in stored]

    def _clean(self, stored: set[tuple[str, str]], listed: Collection[tuple[str, str]]) -> None:
        """Tira as amostras que o banco do App não conhece, sobra de uma gravação interrompida, e dele as que não existem mais."""
        self.samples.remove(stored - set(listed))
        for person_id in self._person_folders():
            if person_id not in self._people:
                shutil.rmtree(self.folder / person_id, ignore_errors=True)
        if missing := sorted(set(listed) - stored):
            for person_id, code in missing:
                log(f'{person_id}: a amostra {code} não existe mais. As outras continuam')
            with self.database.change() as db:
                db.executemany('DELETE FROM samples WHERE person_id = ? AND code = ?', missing)

    # ---------------------------------------------------------- gravação ---
    def save(self, items: list[dict], everyone: Collection[str] | None = None) -> None:
        """Grava só o que mudou: `items`, as pessoas alteradas; `everyone`, os IDs de todas (sem ele, `items` é o cadastro inteiro).

        As amostras que chegam, o banco do App (tudo ou nada) e só então a saída das que sobraram.
        """
        if not self.database.get(READY):
            self._items = items
            self._convert()
            self._open_samples()
            self._read()
            return
        if not self.samples.known:
            self._convert_folders_again()
        everyone = {item['id'] for item in items} if everyone is None else everyone
        wanted = {item['id']: entries_of(item) for item in items}
        held: dict[str, set[str]] = {}
        for s in self.held.samples:
            held.setdefault(s.identity_id, set()).add(s.code)
        self._add_samples([*((i, code, *entry) for i, entries in wanted.items() for code, entry in entries.items()),
                           *((s.identity_id, s.code, 'baixa' if s.night else 'normal', s.vector) for s in self.held.samples)])  # barrada na entrada
        gone = self._left_over(wanted, held)
        gone_people = self._people.keys() - set(everyone) - self._unread
        self._save_people(items, wanted, gone, gone_people)
        self._touched = set(held)
        self._drop_samples({i: codes for i, codes in gone.items() if i not in gone_people}, gone_people)
        for person_id in gone_people:
            shutil.rmtree(self.folder / person_id, ignore_errors=True)  # a foto; se não der agora, sai na próxima partida
        if gone_people:
            self.tick(now=True)  # as cópias também não ficam com quem foi apagado

    def _save_people(self, items: list[dict], wanted: dict[str, dict], gone: dict[str, set[str]], gone_people: Collection[str]) -> None:
        """A parte do banco do App: tudo ou nada."""
        with self.database.change() as db:
            saved = [self._save_row(db, item, next(iter(wanted[item['id']]), None)) for item in items]
            self._save_decisions(db)
            db.executemany('DELETE FROM samples WHERE person_id = ? AND code = ?', [(i, code) for i, codes in gone.items() for code in codes])
            db.executemany('DELETE FROM people WHERE id = ?', [(i,) for i in gone_people])
            if gone_people and (activity := self.database.get('activity')):
                self.database.set(activity={i: a for i, a in activity.items() if i not in gone_people})
        for item, (row, original) in zip(items, saved, strict=True):  # só agora: o banco pode ter recusado
            person = self._people[item['id']]
            person.row, person.original, person.active = row, original, set(wanted[item['id']])

    def _convert_folders_again(self) -> None:
        """A conversão das pastas não coube no disco ao abrir. O que mudou desde então, e está só na memória, continua valendo."""
        decided = self.held.samples, self.held.released, self.held.different
        self._build(*self._folder_samples())
        self._open_samples()
        self._read()
        self.held.samples, self.held.released, self.held.different = decided

    def tick(self, now: bool = False) -> None:
        """Atualiza as cópias de segurança dos dois bancos, se algo mudou.

        A primeira depois de abrir confere a cópia inteira, ou a cria: com muita gente leva segundos, e o reconhecimento não espera por ela.
        """
        if self._first_copy is None and not now:
            self._first_copy = threading.Thread(target=self._copy, name='primeira cópia', daemon=True)
            self._first_copy.start()
            return
        if self._first_copy is not None and self._first_copy.is_alive():
            if not now:
                return
            self._first_copy.join()
        self._copy(now)

    def _copy(self, now: bool = False) -> None:
        self.database.tick(now)
        if self.ready:
            self.samples.tick(now)

    def _left_over(self, wanted: dict[str, dict], held: dict[str, set[str]]) -> dict[str, set[str]]:
        """As amostras que não estão em uso nem suspensas, só das pessoas que podem ter alguma."""
        gone = {}
        for identity_id in (wanted.keys() | held.keys() | self._touched) & self._people.keys():
            person = self._people[identity_id]
            kept = wanted[identity_id].keys() if identity_id in wanted else person.active
            gone[identity_id] = person.light.keys() - kept - held.get(identity_id, set())
        return gone

    def _add_samples(self, samples: Sequence[tuple[str, str, str, np.ndarray]]) -> None:
        """(pessoa, código, luminosidade, amostra): grava as que ainda não estão no banco."""
        for person_id, *_ in samples:
            self._people.setdefault(person_id, _Person())
        new = {(person_id, code): (light, sample) for person_id, code, light, sample in samples if self._people[person_id].light.get(code) != light}
        if not new:
            return
        with self.samples.change() as db:
            paired = {place for place, (light, sample) in new.items() if self.samples.put(db, *place, light, sample)}
        for place, (light, _) in new.items():
            person, code = self._people[place[0]], place[1]
            person.light[code] = light
            (person.paired.add if place in paired else person.paired.discard)(code)
            self._touched.add(place[0])

    def _save_row(self, db, item: dict, first: str | None, even_suspended: bool = False) -> tuple[tuple, str | None]:
        """Devolve (linha, amostra original), para valerem quando o banco confirmar."""
        identity_id, person = item['id'], self._people[item['id']]
        row = (identity_id, item.get('name'), item.get('hue'), item.get('created_at') or 0.0, item.get('photo_score') or 0.0, item.get('photo_score_version'))
        if row != person.row:
            db.execute('INSERT INTO people VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET name = excluded.name, hue = excluded.hue, '
                       'created_at = excluded.created_at, photo_score = excluded.photo_score, photo_version = excluded.photo_version', row)
        db.executemany('INSERT INTO samples (person_id, code) VALUES (?, ?) ON CONFLICT DO NOTHING', [(identity_id, code) for code in person.light])
        if person.original != first and (even_suspended or not any(s.original for s in self.held.of(identity_id))):  # suspensa, ela continua sendo a original
            db.execute('UPDATE samples SET original = 0 WHERE person_id = ? AND original = 1', (identity_id,))
            db.execute('UPDATE samples SET original = 1 WHERE person_id = ? AND code = ?', (identity_id, first))
            return row, first
        return row, person.original

    def _drop_samples(self, gone: dict[str, set[str]], people: Collection[str]) -> None:
        for person_id, codes in gone.items():
            person = self._people[person_id]
            for code in codes:
                person.light.pop(code, None)
                person.paired.discard(code)
        for person_id in people:
            del self._people[person_id]
        try:
            self.samples.remove([(i, code) for i, codes in gone.items() for code in codes], people)
        except OSError as e:  # o banco do App já não as conhece: saem na próxima partida
            if (text := error_text('apagar amostras', e)) is not None:
                log(text)

    def save_held(self) -> None:
        """Grava as suspensas e as decisões do usuário, com o cadastro como está no disco."""
        self.save([] if self.ready else self._items, self._people.keys())

    def _save_decisions(self, db) -> None:
        places = {(s.identity_id, s.code): s for s in self.held.samples}
        db.executemany('INSERT INTO samples (person_id, code) VALUES (?, ?) ON CONFLICT DO NOTHING', places)
        known = {place: db.execute('SELECT id FROM samples WHERE person_id = ? AND code = ?', place).fetchone()[0] for place in places}
        named = {i for pair in self.held.different for i in pair} | {s.resembles_id for s in self.held.samples if s.resembles_id}
        people = {i for i in named if db.execute('SELECT 1 FROM people WHERE id = ?', (i,)).fetchone()}
        db.executemany('DELETE FROM suspensions WHERE sample_id = ?', [
            (ident,) for ident, person_id, code in db.execute(
                'SELECT s.id, s.person_id, s.code FROM suspensions JOIN samples s ON s.id = sample_id').fetchall() if (person_id, code) not in places])
        db.executemany('INSERT INTO suspensions VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING', [
            (known[place], s.since, s.origin, s.resembles_id if s.resembles_id in people else None, s.resembles,
             json.dumps(s.evidence, ensure_ascii=False), json.dumps(s.measures)) for place, s in places.items()])
        released = {(i, code) for i, codes in self.held.released.items() for code in codes}
        db.executemany('UPDATE samples SET released = 1 WHERE person_id = ? AND code = ? AND released = 0', sorted(released))
        pairs = {tuple(sorted(pair)) for pair in self.held.different if people.issuperset(pair)}
        saved = set(db.execute('SELECT one, other FROM different_people').fetchall())
        db.executemany('DELETE FROM different_people WHERE one = ? AND other = ?', saved - pairs)
        db.executemany('INSERT INTO different_people VALUES (?, ?)', sorted(pairs - saved))

    def save_activity(self, activity: dict[str, dict] | None) -> None:
        """Sem o histórico, os contadores ficam no banco do App. None: o histórico já os tem."""
        try:
            self.database.set(activity=activity)
        except OSError as e:
            log(error_text('gravar os contadores', e) or '')

    # --------------------------------------------------- segundo modelo ---
    def read_pairs(self, model: EmbeddingModel) -> dict[str, np.ndarray]:
        """Código -> números do segundo modelo. Os de outro modelo, ou ilegíveis, ficam de fora e dão lugar aos novos."""
        pairs: dict[str, np.ndarray] = {}
        refused = set()
        for code, made_with, vector in self.samples.pairs() if self.ready else ():
            if made_with == model.name and vector.shape == (model.size,) and bool(np.isfinite(vector).all()):
                pairs[code] = vector
            else:
                refused.add(code)
        if refused:
            for person in self._people.values():
                person.paired -= refused - pairs.keys()
            log(f'Segundo modelo: {len(refused)} amostras ilegíveis ou de outro modelo não serão usadas')
        return pairs

    def save_pairs(self, pairs: dict[str, np.ndarray], model: EmbeddingModel) -> bool:
        """Grava os pares novos, cada um junto da amostra. Falso: alguma amostra ainda não está no banco."""
        known = [(person_id, code) for person_id, person in self._people.items() for code in person.light.keys() & pairs.keys()]
        new = [(person_id, code) for person_id, code in known if code not in self._people[person_id].paired]
        if new and self.ready:
            with self.samples.change() as db:
                for person_id, code in new:
                    self.samples.put_pair(db, person_id, code, (model.name, pairs[code]))
            for person_id, code in new:
                self._people[person_id].paired.add(code)
        return self.ready and {code for _, code in known} == pairs.keys()

    # --------------------------------------------------------- conversão ---
    def _read_old(self) -> tuple[list[dict], Held, dict] | None:
        """(pessoas, suspensas, pares) do formato anterior. None: não há, e as amostras já são as de agora."""
        files = [self.folder / i / 'person.json' for i in self._person_folders()]
        if any(p.exists() or p.with_name(p.name + '.bak').exists() for p in files):  # da 1.8.0: uma pasta por pessoa, com tudo num arquivo
            items = [item for p in files for item in GalleryStore(p, model=self.model).load()]
        elif (self.samples.known or any((self.folder / i / SAMPLES).is_dir() for i in self._person_folders())) and not self.path.exists():
            return None
        else:  # com amostras e arquivo único, é uma cópia que acabou de ser restaurada
            items = self.single.load()
        pairs: dict = {}
        if self._single_second.exists():
            try:
                pairs = json.loads(self._single_second.read_text(encoding='utf-8'))
                pairs = pairs if isinstance(pairs['pairs'], dict) and pairs['model'] else {}
            except (ValueError, KeyError, TypeError):
                log(f'{SINGLE_SECOND} ilegível: o segundo modelo recomeça sem amostras')
        return items, read_file(self._single_suspended), pairs

    def _convert(self) -> None:
        """Monta o banco das amostras e as pastas das fotos ao lado, confere, e só então grava o do App. Até aí, vale o de antes."""
        if self._new.exists():
            shutil.rmtree(self._new)  # de uma tentativa que não terminou
        people = {item['id'] for item in self._items}
        self.held.samples = [s for s in self.held.samples if s.identity_id in people]
        self._people, stored = {}, []
        self._new.mkdir(parents=True)
        for item in self._items:
            entries = entries_of(item)
            for s in self.held.of(item['id']):
                entries.setdefault(s.code, ('baixa' if s.night else 'normal', unpack(pack(s.vector))))
            stored += [Stored(0, item['id'], code, light, sample) for code, (light, sample) in entries.items()]
            self._people[item['id']] = _Person(light={code: light for code, (light, _) in entries.items()})
            self._copy_photo(item['id'])
        pairs = self._old_pairs
        self._build(stored, {code: (pairs['model'], np.asarray(v, np.float32)) for code, v in pairs.get('pairs', {}).items()})
        with self.database.change() as db:
            db.execute('DELETE FROM people')
            for item in self._items:
                first = next((s.code for s in self.held.of(item['id']) if s.original), None) or next(iter(entries_of(item)), None)
                self._save_row(db, item, first, even_suspended=True)
            self._save_decisions(db)
            self.database.set(**{READY: True, 'activity': {d['id']: {k: d[k] for k in ACTIVITY if d.get(k) is not None} for d in self._items}})
        self._old_pairs = {}
        if self._items:
            log(f'Cadastro: {len(self._items)} pessoas e {len(stored)} amostras no banco do App, com as mesmas fotos')

    def _folder_samples(self) -> tuple[list[Stored], dict[str, Pair]]:
        """(amostras, pares do segundo modelo) das pastas da 1.9.0 à 1.11.0."""
        stored: list[Stored] = []
        pairs: dict[str, Pair] = {}
        for person_id in self._person_folders():
            samples = self.folder / person_id / SAMPLES
            for folder in sorted(samples.iterdir()) if samples.is_dir() else ():
                if not CODE.fullmatch(folder.name) or not (folder / SAMPLE).exists():
                    continue
                if (found := self._read_folder(folder)) is None:
                    log(f'{person_id}: a amostra {folder.name} está ilegível e não foi para o banco. O arquivo dela fica guardado')
                    continue
                stored.append(Stored(0, person_id, folder.name, *found, (folder / SECOND).exists()))
                with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
                    raw = json.loads((folder / SECOND).read_text(encoding='utf-8'))
                    vector = np.asarray(raw['v'], np.float32)
                    if isinstance(raw['model'], str) and vector.ndim == 1 and len(vector):
                        pairs[folder.name] = (raw['model'], vector)
        return stored, pairs

    def _read_folder(self, folder: Path) -> tuple[str, Sample] | None:
        try:
            raw = json.loads((folder / SAMPLE).read_text(encoding='utf-8'))
        except ValueError:
            return None
        if not isinstance(raw, dict) or not isinstance(raw.get('version'), int):
            return None
        if raw['version'] > SAMPLE_VERSION:
            raise NewerGalleryError(f'amostra no formato {raw["version"]}, mais novo que o deste App ({SAMPLE_VERSION}). Atualize o App')
        if self.model is not None and isinstance(made_with := raw.get('model'), str) and made_with != self.model.name:
            raise OtherModelError(f'amostras feitas com outro modelo de reconhecimento ({made_with}; o deste App é {self.model.name}). Elas não se '
                                  'comparam: volte à versão anterior do App ou cadastre as pessoas novamente')
        values = raw.get('v')
        entry, _ = clean_entry(raw, self.model.size if self.model is not None else len(values) if isinstance(values, list) else 0)
        if entry is None or raw.get('light') not in DRAWERS.values() or fingerprint(sample := unpack(entry)) != folder.name:
            return None
        return raw['light'], sample

    def _build(self, stored: list[Stored], pairs: dict[str, Pair]) -> None:
        """Um samples.db novo, ao lado, com estas amostras. Só fica pronto depois de lido de volta e conferido."""
        part = SampleFile(self._built.with_name(self._built.name + '.parte'))
        for old in (self._built, part.path, part.path.with_name(part.path.name + '-journal')):
            old.unlink(missing_ok=True)
        part.start()
        if self.model is not None:
            part.set(model=self.model.name)
        with part.change() as db:
            for s in stored:
                assert s.sample is not None
                part.put(db, s.person_id, s.code, s.light, s.sample, pairs.get(s.code))
        again = {(s.person_id, s.code): s for s in part.read(self.model.size if self.model is not None else None)}
        for s in stored:
            found = again.pop((s.person_id, s.code), None)
            if (found is None or found.sample is None or found.light != s.light or to_blob(found.sample) != to_blob(s.sample)
                    or info_values(found.sample.info) != info_values(s.sample.info if s.sample is not None else None)):
                raise OSError(f'{s.person_id}: a amostra {s.code} gravada não confere com a de antes')
        written = {code: (model, to_blob(vector)) for code, model, vector in part.pairs()}
        if again or written != {code: (model, to_blob(v)) for code, (model, v) in pairs.items() if code in {s.code for s in stored}}:
            raise OSError('o banco das amostras gravado não confere com os arquivos de antes')
        os.replace(part.path, self._built)

    def _copy_photo(self, identity_id: str) -> None:
        old = PhotoStore.path(self.photos, identity_id)  # a pasta única vale primeiro: numa cópia restaurada, a das pessoas é a de antes
        source = old if old.exists() else self.photos.path(identity_id)
        if source.exists():
            photo = source.read_bytes()
            target = self._new / identity_id / PHOTO
            target.parent.mkdir()
            target.write_bytes(photo)
            if target.read_bytes() != photo:
                raise OSError(f'{identity_id}: a foto gravada não confere')

    def _finish_conversion(self) -> None:
        """O que foi convertido toma o lugar, e os arquivos de antes ficam guardados. Pode continuar de onde parou."""
        if self._built.exists():
            for stale in (self.samples.copy, *(p.with_name(p.name + '-journal') for p in (self.samples.path, self.samples.copy))):
                stale.unlink(missing_ok=True)  # são do banco que sai
            os.replace(self._built, self.samples.path)
        if self._new.exists():
            if self.folder.exists():
                self._put_away(self.folder)
            os.replace(self._new, self.folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        source = next((p for p in (self.path, self.single.backup) if p.exists()), None)
        if source is not None:
            self._put_away(source, self.path.name)
        for old in (self.single.legacy_path, self.photos.directory, self._single_suspended):
            if old is not None and old.exists():
                self._put_away(old)
        self._put_sample_folders_away()
        for copy in (self.single.backup, self._single_suspended.with_name(SUSPENDED + '.bak'), self._single_second):
            copy.unlink(missing_ok=True)

    def _put_sample_folders_away(self) -> None:
        """Os arquivos de amostra da 1.9.0 à 1.11.0 vão para people.anterior; a foto continua onde está."""
        kept, moved = self.folder.with_name(FOLDER + KEPT), False
        for person_id in self._person_folders():
            source, target = self.folder / person_id / SAMPLES, kept / person_id / SAMPLES
            if source.is_dir():
                if target.exists():
                    shutil.rmtree(target)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(source, target)
                moved = True
        if moved:
            os.utime(kept)
            log(f'As amostras passaram para o banco. Os arquivos de antes ficam em {kept.name} por {OLD_COPY_KEEP // 86400} dias')

    def _put_away(self, old: Path, name: str = '') -> None:
        kept = old.with_name((name or old.name) + KEPT)
        if kept.exists():
            shutil.rmtree(kept) if kept.is_dir() else kept.unlink()
        os.replace(old, kept)
        os.utime(kept)  # o prazo conta da conversão
        log(f'O cadastro no formato anterior ficou em {kept.name} por {OLD_COPY_KEEP // 86400} dias')

    # ------------------------------------------------------------- troca ---
    def read(self) -> list[dict]:
        """As pessoas como estão no disco, sem abrir a galeria nem mudar nada no banco."""
        if not self.ready:
            return []
        return [{**item, **{drawer: [pack(s) for s in item[drawer]] for drawer in DRAWERS}} for item in self._read(repair=False)]

    def bundle(self) -> str:
        """Todas as pessoas num arquivo só, no formato de troca."""
        items = self.read()
        model = self.model.name if self.model is not None else self.samples.get('model') if self.ready else None
        return json.dumps({'version': SCHEMA_VERSION, **({'model': model} if model else {}), 'items': items})

    def exchange(self) -> Iterator[tuple[str, str]]:
        """Os arquivos de todas as pessoas, no formato de troca: (nome, conteúdo). A galeria vem por último."""
        if not self.ready:
            raise OSError('o cadastro ainda não foi convertido')
        whole = self.bundle()
        if self.held.samples or self.held.released or self.held.different:
            yield SUSPENDED, file_text(self.held)
        found = {code: (model, vector) for code, model, vector in self.samples.pairs()}
        for model in list(dict.fromkeys(model for model, _ in found.values()))[-1:]:  # o arquivo tem lugar para um modelo só: o mais novo
            yield SINGLE_SECOND, json.dumps({'version': 1, 'model': model, 'pairs': {c: numbers(v) for c, (m, v) in found.items() if m == model}})
        yield self.path.name, whole

    def reset(self) -> None:
        """Uma cópia foi posta no lugar (arquivo único): na próxima partida, ela é convertida."""
        with self.database.change() as db:
            db.execute('DELETE FROM people')
            self.database.set(**{READY: None, 'activity': None, 'recovered': None})
        self.database.tick(now=True)

    def photo_files(self) -> dict[str, Path]:
        """As fotos com o nome do formato de troca: photos/<ID>.jpg."""
        return {f'photos/{i}.jpg': self.photos.path(i) for i in self._person_folders() if self.photos.exists(i)}

    def remove_old_copy(self) -> None:
        """Apaga os arquivos do formato anterior vencidos, com o banco em uso."""
        if not self.ready:
            return
        for path in [*(p for end in OLD_ENDINGS for p in self.path.parent.glob(f'*{end}')), *self._broken_files()]:
            if expired(path):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
                log(f'Arquivo do formato anterior apagado ({path.name})')

    def _broken_files(self) -> list[Path]:
        """Bancos de amostras estragados, guardados: o que dava para ler deles já foi aproveitado."""
        return list(self.path.parent.glob(f'{SAMPLES_DB}.corrompido-*'))

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as amostras dele também saem dos arquivos antigos guardados."""
        for path in [self.path, *(p for end in OLD_ENDINGS for p in self.path.parent.glob(f'gal*.json{end}'))]:
            forget_in(path, identity_id)
        forget_in(self._single_suspended.with_name(SUSPENDED + KEPT), identity_id, drop_suspended)
        for directory in (self.photos.directory.with_name(self.photos.directory.name + KEPT), self.photos.directory):
            PhotoStore(directory).delete(identity_id)
        shutil.rmtree(self.folder.with_name(FOLDER + KEPT) / identity_id, ignore_errors=True)
        for path in self._broken_files():  # não dá para tirar só uma pessoa deles
            path.unlink(missing_ok=True)


def folder_item(folder: Path) -> tuple[dict | None, str | None]:
    """(pessoa, modelo) de uma pasta tirada de um backup da 1.8.0 à 1.11.0. None: nenhuma amostra."""
    old = folder / 'person.json'
    if old.exists():
        raw = json.loads(old.read_text(encoding='utf-8'))
        found = [*raw.get('items', []), None]
        return found[0], raw.get('model')
    item: dict = {'id': folder.name, 'prototypes': [], 'night_prototypes': []}
    made_with = None
    drawers = {light: drawer for drawer, light in DRAWERS.items()}
    for path in sorted((folder / SAMPLES).glob(f'*/{SAMPLE}')):
        raw = json.loads(path.read_text(encoding='utf-8'))
        made_with = raw.get('model')
        item[drawers[raw['light']]].append(raw)
    return (item if item['prototypes'] or item['night_prototypes'] else None), made_with


def file_items(path: Path) -> list[tuple[dict, str | None]]:
    """(pessoa, modelo) de cada uma que tem amostras num samples.db tirado de um backup."""
    source = SampleFile(path)
    people: dict[str, dict] = {}
    drawers = {light: drawer for drawer, light in DRAWERS.items()}
    for s in source.read():
        if s.sample is not None:
            people.setdefault(s.person_id, {'id': s.person_id, 'prototypes': [], 'night_prototypes': []})[drawers[s.light]].append(pack(s.sample))
    made_with = source.get('model')
    return [(item, made_with) for item in people.values()]
