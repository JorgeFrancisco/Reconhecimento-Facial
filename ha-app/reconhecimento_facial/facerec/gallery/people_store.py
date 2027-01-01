"""O cadastro: no banco do App, o que muda (nome, cor, suspensões); em arquivo, o que nunca muda depois de gravado.

    people/<ID>/photo.jpg                     a melhor foto
    people/<ID>/samples/<código>/sample.json  os números de uma amostra e de onde ela veio
    people/<ID>/samples/<código>/second.json  os do segundo modelo, se houver (ver ../second_opinion.py)

Ordem de toda gravação: os arquivos novos, o banco e, por último, os arquivos que saíram. Uma queda no meio deixa no máximo um
arquivo que o banco não conhece, apagado ao abrir. Se o banco vier da cópia, ou tiver recomeçado vazio, vale o contrário: o que está
nas pastas volta para ele, e só o nome e as suspensões mais novas que a cópia precisam ser refeitos.

O arquivo único (gallery.json, com photos/, suspended.json e gallery_second.json) continua sendo o formato de troca: cópia para
outra instalação, cópia diária e backup antigo. Ele e as pastas da 1.8.0 são convertidos ao abrir, conferidos, e ficam guardados 30 dias.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from ..database import Database
from ..log import error_text, log
from .clean import VALID_ID, clean_entry
from .photos import PhotoStore
from .sample import numbers, pack, unpack
from .store import (
    OLD_COPY_KEEP, SCHEMA_VERSION, EmbeddingModel, GalleryStore, NewerGalleryError, OtherModelError, Unreadable, aside_name, expired, forget_in,
    read_text,
)
from .suspects import fingerprint
from .suspended import Held, SuspendedSample, drop_suspended, file_text, read_file
from .suspended import NAME as SUSPENDED

DATABASE, FOLDER, PHOTO = 'app.db', 'people', 'photo.jpg'
SAMPLES, SAMPLE, SECOND = 'samples', 'sample.json', 'second.json'
SINGLE_SECOND = 'gallery_second.json'  # as do segundo modelo de todos, no formato de troca
KEPT = '.anterior'  # os do formato antigo, guardados para poder voltar
OLD_ENDINGS = (KEPT, '.formato3', '.migrada')  # os dois últimos, de versões mais antigas
SAMPLE_VERSION = 5  # do sample.json; até o 4, as amostras iam todas num arquivo só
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


def entries_of(item: dict) -> dict[str, tuple[str, dict]]:
    """Código -> (luminosidade, registro). Os mesmos números duas vezes são uma amostra só."""
    found: dict[str, tuple[str, dict]] = {}
    for drawer, light in DRAWERS.items():
        for raw in item.get(drawer) or []:
            sample = unpack(raw)
            found.setdefault(fingerprint(sample), (light, pack(sample)))
    return found


class PeopleStore:
    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = (),
                 model: EmbeddingModel | None = None, database: Database | None = None) -> None:
        """`path`: onde ficava o arquivo único; o banco e a pasta das pessoas ficam ao lado."""
        self.path, self.model = path, model
        self.folder = path.with_name(FOLDER)
        self.database = database or Database(path.with_name(DATABASE))
        self.single = GalleryStore(path, legacy_path, initial_paths, model)
        self.photos = PeoplePhotos(self.folder)
        self.held = Held(self.save_held)
        self.activity_apart = False  # a atividade é guardada no histórico
        self._single_suspended, self._single_second = path.with_name(SUSPENDED), path.with_name(SINGLE_SECOND)
        self._new = self.folder.with_name(FOLDER + '.tmp')
        self._people: dict[str, _Person] = {}
        self._items: list[dict] = []  # só até a conversão: as pessoas que ainda estão no formato anterior
        self._touched: set[str] = set()  # com arquivo novo que o banco ainda não conhece, ou com amostra suspensa
        self._owners: dict[str, str] | None = None  # código -> quem tem o par do segundo modelo (só durante uma gravação)
        self._unread: set[str] = set()  # sem nenhuma amostra legível: fora do reconhecimento, mas não apagadas

    # ----------------------------------------------------------- leitura ---
    @property
    def ready(self) -> bool:
        return bool(self.database.get(READY))

    def load(self) -> tuple[list[dict], bool]:
        """Devolve (pessoas, precisa gravar)."""
        if not self.ready:
            old = self._read_old()
            if old is None:  # as pastas já são as de agora: é o banco que se perdeu
                self.database.set(**{READY: True, 'recovered': True})
            else:
                self._items, held, pairs = old
                self.held.samples, self.held.released, self.held.different = held.samples, held.released, held.different
                try:
                    self._convert(pairs)
                except OSError as e:  # disco cheio: tudo continua nos arquivos de antes, e `save` tenta de novo
                    log(error_text('passar o cadastro para o banco do App', e) or '')
                    return self._items, True
        self._finish_conversion()
        if self.database.get('recovered'):
            self._adopt()
        return self._read(), False

    def _sample_folders(self, identity_id: str) -> dict[str, Path]:
        folder = self.folder / identity_id / SAMPLES
        return {p.name: p for p in folder.iterdir() if CODE.fullmatch(p.name) and (p / SAMPLE).exists()} if folder.is_dir() else {}

    def _person_folders(self) -> list[str]:
        return sorted(p.name for p in self.folder.iterdir() if p.is_dir() and VALID_ID.fullmatch(p.name)) if self.folder.is_dir() else []

    def _adopt(self) -> None:
        """O banco voltou da cópia, ou recomeçou: o que está nas pastas e ele não conhece é do cadastro."""
        known = {i for i, in self.database.rows('SELECT id FROM people')}
        found = {i: self._sample_folders(i) for i in self._person_folders()}
        with self.database.change() as db:
            for identity_id, samples in found.items():
                if samples and identity_id not in known:
                    oldest = min((p / SAMPLE).stat().st_mtime for p in samples.values())
                    db.execute('INSERT INTO people (id, created_at) VALUES (?, ?)', (identity_id, oldest))
                    log(f'{identity_id}: cadastro refeito pelas {len(samples)} amostras da pasta. O nome precisa ser informado de novo')
                db.executemany('INSERT INTO samples (person_id, code) VALUES (?, ?) ON CONFLICT DO NOTHING', [(identity_id, code) for code in samples])
            self.database.set(recovered=None)

    def _read(self, repair: bool = True) -> list[dict]:
        """Lê o banco e as amostras. `repair`: tira do disco a sobra de uma gravação interrompida.

        Devolve as pessoas, com as amostras já em números: em texto, elas ocupam oito vezes mais memória.
        """
        rows: dict[str, list[tuple]] = {}
        for person_id, *sample in self.database.rows('SELECT s.person_id, code, original, released, since, origin, resembles_id, resembles, evidence, '
                                                     'measures FROM samples s LEFT JOIN suspensions ON sample_id = s.id'):
            rows.setdefault(person_id, []).append(tuple(sample))
        activity = self.database.get('activity', {})
        self._people, self._items, items = {}, [], []
        self.held.samples, self.held.released = [], {}
        for row in self.database.rows('SELECT id, name, hue, created_at, photo_score, photo_version FROM people ORDER BY created_at, id'):
            identity_id = row[0]
            chosen = self._read_person(row, rows.get(identity_id, []))
            if not chosen:
                self._unread.add(identity_id)
                log(f'{identity_id}: nenhuma amostra legível, a pessoa ficou fora do reconhecimento. As outras não são afetadas')
                continue
            items.append({
                'id': identity_id, 'name': row[1], 'hue': row[2], 'created_at': row[3], 'photo_score': row[4], 'photo_score_version': row[5],
                **{drawer: [entry for _, where, entry in chosen if where == light] for drawer, light in DRAWERS.items()},
                **{k: v for k, v in activity.get(identity_id, {}).items() if k in ACTIVITY}})
        self.held.different = [list(pair) for pair in self.database.rows('SELECT one, other FROM different_people')]
        self._touched = {s.identity_id for s in self.held.samples}
        if repair:
            self._clean()
        return items

    def _read_person(self, row: tuple, samples: list[tuple]) -> list[tuple[tuple, str, np.ndarray]]:
        """As amostras em uso de uma pessoa, na ordem; as suspensas vão para `held`."""
        identity_id, name = row[0], row[1]
        person = self._people[identity_id] = _Person(row)
        active: list[tuple[tuple, str, np.ndarray]] = []
        set_aside: list[tuple[tuple, str, np.ndarray]] = []
        for code, original, released, since, origin, resembles_id, resembles, evidence, measures in samples:
            if (entry := self._read_sample(identity_id, code, person)) is None:
                continue
            light, sample = person.light[code], unpack(entry)
            person.original = code if original else person.original
            if released:
                self.held.released.setdefault(identity_id, []).append(code)
            (active if since is None else set_aside).append(((not original, entry.get('at') or 0.0, code), light, sample))
            if since is not None:
                self.held.samples.append(SuspendedSample(
                    code, identity_id, name or f'Desconhecido ({identity_id})', origin, light == 'baixa', since, resembles, resembles_id,
                    json.loads(evidence or '[]'), json.loads(measures or '{}'), sample, bool(original)))
        chosen = sorted(active or set_aside, key=lambda a: a[0])  # a única amostra de alguém continua em uso, mesmo suspensa
        person.active = {key[2] for key, _, _ in chosen}
        return chosen

    def _read_sample(self, identity_id: str, code: str, person: _Person) -> dict | None:
        folder = self.folder / identity_id / SAMPLES / code
        raw, reason = None, 'corrompida'
        try:
            raw = json.loads(read_text(folder / SAMPLE))
        except FileNotFoundError:
            log(f'{identity_id}: o arquivo da amostra {code} não existe mais. As outras continuam')
            return None
        except (ValueError, Unreadable):
            pass
        if isinstance(raw, dict) and isinstance(raw.get('version'), int):
            if raw['version'] > SAMPLE_VERSION:
                raise NewerGalleryError(f'amostra no formato {raw["version"]}, mais novo que o deste App ({SAMPLE_VERSION}). Atualize o App')
            if self.model is not None and isinstance(made_with := raw.get('model'), str) and made_with != self.model.name:
                raise OtherModelError(f'amostras feitas com outro modelo de reconhecimento ({made_with}; o deste App é {self.model.name}). Elas não se '
                                      'comparam: volte à versão anterior do App ou cadastre as pessoas novamente')
            numbers_ = raw.get('v')
            entry, _ = clean_entry(raw, self.model.size if self.model is not None else len(numbers_) if isinstance(numbers_, list) else 0)
            if entry is not None and raw.get('light') in DRAWERS.values() and fingerprint(unpack(entry)) == code:
                person.light[code] = raw['light']
                if (folder / SECOND).exists():
                    person.paired.add(code)
                return entry
            reason = 'invalida'
        aside = aside_name(folder, reason)
        os.replace(folder, aside)
        log(f'{identity_id}: a amostra {code} está ilegível e foi guardada como {aside.name}, sem apagar nada. As outras continuam')
        return None

    def _clean(self) -> None:
        """Tira as pastas que o banco não conhece, sobra de uma gravação interrompida, e do banco as amostras sem arquivo."""
        for identity_id in self._person_folders():
            if identity_id not in self._people:
                shutil.rmtree(self.folder / identity_id, ignore_errors=True)
                continue
            samples = self.folder / identity_id / SAMPLES
            for path in samples.iterdir() if samples.is_dir() else ():
                if CODE.fullmatch(path.name) and path.name not in self._people[identity_id].light:
                    shutil.rmtree(path, ignore_errors=True)
        missing = [(i, code) for i, code in self.database.rows('SELECT person_id, code FROM samples') if code not in self._people[i].light]
        if missing:
            with self.database.change() as db:
                db.executemany('DELETE FROM samples WHERE person_id = ? AND code = ?', missing)

    # ---------------------------------------------------------- gravação ---
    def save(self, items: list[dict], everyone: Collection[str] | None = None) -> None:
        """Grava só o que mudou: `items`, as pessoas alteradas; `everyone`, os IDs de todas (sem ele, `items` é o cadastro inteiro). Os arquivos que chegam, o banco (tudo ou nada) e só então a saída dos que sobraram."""
        if not self.ready:
            self._items = items
            self._convert({})
            self._finish_conversion()
            self._read()
            return
        everyone = {item['id'] for item in items} if everyone is None else everyone
        wanted, self._owners = {item['id']: entries_of(item) for item in items}, None
        for identity_id, entries in wanted.items():
            self._write_samples(identity_id, entries)
        held = self._write_held()
        self._owners = None
        gone = self._left_over(wanted, held)
        gone_people = self._people.keys() - set(everyone) - self._unread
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
        self._touched = set(held)
        for identity_id, codes in gone.items():
            if identity_id not in gone_people:
                self._drop_samples(identity_id, codes)
        for identity_id in gone_people:
            del self._people[identity_id]
            shutil.rmtree(self.folder / identity_id, ignore_errors=True)  # com a foto; se não der agora, sai na próxima partida
        if gone_people:
            self.database.tick(now=True)  # a cópia também não fica com quem foi apagado

    def _write_held(self) -> dict[str, set[str]]:
        """Uma amostra barrada na entrada ganha aqui o arquivo dela. Devolve as suspensas de cada pessoa."""
        held: dict[str, set[str]] = {}
        for s in self.held.samples:
            light = 'baixa' if s.night else 'normal'
            if s.identity_id not in self._people or self._people[s.identity_id].light.get(s.code) != light:
                self._write_samples(s.identity_id, {s.code: (light, pack(s.vector))})
            held.setdefault(s.identity_id, set()).add(s.code)
        return held

    def _left_over(self, wanted: dict[str, dict], held: dict[str, set[str]]) -> dict[str, set[str]]:
        """As amostras que não estão em uso nem suspensas, só das pessoas que podem ter alguma."""
        gone = {}
        for identity_id in (wanted.keys() | held.keys() | self._touched) & self._people.keys():
            person = self._people[identity_id]
            kept = wanted[identity_id].keys() if identity_id in wanted else person.active
            gone[identity_id] = person.light.keys() - kept - held.get(identity_id, set())
        return gone

    def _write_samples(self, identity_id: str, entries: dict[str, tuple[str, dict]]) -> None:
        person = self._people.setdefault(identity_id, _Person())
        for code, (light, entry) in entries.items():
            if person.light.get(code) == light:
                continue
            folder = self.folder / identity_id / SAMPLES / code
            folder.mkdir(parents=True, exist_ok=True)
            if code not in person.light:  # veio de outra pessoa (visitante que ganhou nome): o par do segundo modelo vem junto
                if self._owners is None:
                    self._owners = {c: i for i, p in self._people.items() for c in p.paired}
                owner = self._owners.get(code)
                if owner is not None and owner != identity_id:
                    shutil.copyfile(self.folder / owner / SAMPLES / code / SECOND, folder / SECOND)
                    person.paired.add(code)
            model = {'model': self.model.name} if self.model is not None else {}
            self._touched.add(identity_id)
            write_json(folder / SAMPLE, {'version': SAMPLE_VERSION, **model, 'light': light, **entry})
            person.light[code] = light

    def _save_row(self, db, item: dict, first: str | None) -> tuple[tuple, str | None]:
        """Devolve (linha, amostra original), para valerem quando o banco confirmar."""
        identity_id, person = item['id'], self._people[item['id']]
        row = (identity_id, item.get('name'), item.get('hue'), item.get('created_at') or 0.0, item.get('photo_score') or 0.0, item.get('photo_score_version'))
        if row != person.row:
            db.execute('INSERT INTO people VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET name = excluded.name, hue = excluded.hue, '
                       'created_at = excluded.created_at, photo_score = excluded.photo_score, photo_version = excluded.photo_version', row)
        db.executemany('INSERT INTO samples (person_id, code) VALUES (?, ?) ON CONFLICT DO NOTHING', [(identity_id, code) for code in person.light])
        if person.original != first and not any(s.original for s in self.held.of(identity_id)):  # suspensa, ela continua sendo a original
            db.execute('UPDATE samples SET original = 0 WHERE person_id = ? AND original = 1', (identity_id,))
            db.execute('UPDATE samples SET original = 1 WHERE person_id = ? AND code = ?', (identity_id, first))
            return row, first
        return row, person.original

    def _drop_samples(self, identity_id: str, codes: Iterable[str]) -> None:
        person = self._people[identity_id]
        for code in codes:
            shutil.rmtree(self.folder / identity_id / SAMPLES / code, ignore_errors=True)  # se não der agora, sai na próxima partida
            person.light.pop(code, None)
            person.paired.discard(code)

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
        refused = 0
        for identity_id, person in self._people.items():
            for code in sorted(person.paired):
                try:
                    raw = json.loads((self.folder / identity_id / SAMPLES / code / SECOND).read_text(encoding='utf-8'))
                    vector = np.asarray(raw['v'], np.float32)
                    good = raw['model'] == model.name and vector.shape == (model.size,) and bool(np.isfinite(vector).all())
                except (OSError, ValueError, KeyError, TypeError):
                    good = False
                if good:
                    pairs[code] = vector
                else:
                    refused += 1
                    person.paired.discard(code)
        if refused:
            log(f'Segundo modelo: {refused} amostras ilegíveis ou de outro modelo não serão usadas')
        return pairs

    def save_pairs(self, pairs: dict[str, np.ndarray], model: EmbeddingModel) -> bool:
        """Grava os pares novos, cada um na pasta da amostra. Falso: alguma amostra ainda não está no disco."""
        waiting = set(pairs)
        for identity_id, person in self._people.items():
            for code in person.light.keys() & pairs.keys():
                if code not in person.paired:
                    write_json(self.folder / identity_id / SAMPLES / code / SECOND, {'model': model.name, 'v': numbers(pairs[code])})
                    person.paired.add(code)
                waiting.discard(code)
        return not waiting

    # --------------------------------------------------------- conversão ---
    def _read_old(self) -> tuple[list[dict], Held, dict] | None:
        """(pessoas, suspensas, pares) do formato anterior. None: não há, e as pastas já são as de agora."""
        files = [self.folder / i / 'person.json' for i in self._person_folders()]
        if any(p.exists() or p.with_name(p.name + '.bak').exists() for p in files):  # da 1.8.0: uma pasta por pessoa, com tudo num arquivo
            items = [item for p in files for item in GalleryStore(p, model=self.model).load()]
        elif files and not self.path.exists():
            return None
        else:  # com pastas e arquivo único, é uma cópia que acabou de ser restaurada
            items = self.single.load()
        pairs: dict = {}
        if self._single_second.exists():
            try:
                pairs = json.loads(self._single_second.read_text(encoding='utf-8'))
                pairs = pairs if isinstance(pairs['pairs'], dict) and pairs['model'] else {}
            except (ValueError, KeyError, TypeError):
                log(f'{SINGLE_SECOND} ilegível: o segundo modelo recomeça sem amostras')
        return items, read_file(self._single_suspended), pairs

    def _convert(self, pairs: dict) -> None:
        """Monta as pastas novas ao lado, confere, grava o banco e só então troca. Até o banco ser gravado, vale o de antes."""
        if self._new.exists():
            shutil.rmtree(self._new)  # de uma tentativa que não terminou
        people = {item['id'] for item in self._items}
        self.held.samples = [s for s in self.held.samples if s.identity_id in people]
        side = PeopleStore.__new__(PeopleStore)
        side.__dict__.update(self.__dict__, folder=self._new, _people={}, _owners={}, _touched=set(), held=self.held)
        wanted: dict[str, dict[str, tuple[str, dict]]] = {}
        self._new.mkdir(parents=True)
        for item in self._items:
            entries = entries_of(item)
            for s in self.held.of(item['id']):
                entries.setdefault(s.code, ('baixa' if s.night else 'normal', pack(s.vector)))
            wanted[item['id']] = entries
            side._write_samples(item['id'], entries)
            self._copy_extras(item['id'], entries, pairs)
        self._confer(side, wanted)
        with self.database.change() as db:
            db.execute('DELETE FROM people')
            for item in self._items:
                first = next((s.code for s in self.held.of(item['id']) if s.original), None) or next(iter(entries_of(item)), None)
                row = {**item, 'photo_score_version': item.get('photo_score_version')}
                held, side.held = side.held, Held()
                side._save_row(db, row, first)
                side.held = held
            side._save_decisions(db)
            self.database.set(**{READY: True, 'activity': {d['id']: {k: d[k] for k in ACTIVITY if d.get(k) is not None} for d in self._items}})
        if self._items:
            log(f'Cadastro: {len(self._items)} pessoas no banco do App, com as mesmas amostras e fotos, e um arquivo por amostra')

    def _copy_extras(self, identity_id: str, entries: dict, pairs: dict) -> None:
        """A foto e os pares do segundo modelo."""
        old = PhotoStore.path(self.photos, identity_id)  # a pasta única vale primeiro: numa cópia restaurada, a das pessoas é a de antes
        source = old if old.exists() else self.photos.path(identity_id)
        if source.exists():
            photo = source.read_bytes()
            target = self._new / identity_id / PHOTO
            target.write_bytes(photo)
            if target.read_bytes() != photo:
                raise OSError(f'{identity_id}: a foto gravada não confere')
        for code in entries.keys() & pairs.get('pairs', {}).keys():
            write_json(self._new / identity_id / SAMPLES / code / SECOND, {'model': pairs['model'], 'v': numbers(np.asarray(pairs['pairs'][code]))})

    @staticmethod
    def _confer(side: PeopleStore, wanted: dict[str, dict[str, tuple[str, dict]]]) -> None:
        """Lê de volta cada amostra: os números, a luminosidade e a origem têm de ser os mesmos."""
        for identity_id, entries in wanted.items():
            again = _Person()
            for code, (light, entry) in entries.items():
                if side._read_sample(identity_id, code, again) != json.loads(json.dumps(entry)) or again.light[code] != light:
                    raise OSError(f'{identity_id}: a amostra {code} gravada não confere com a de antes')

    def _finish_conversion(self) -> None:
        """O banco já vale: as pastas novas tomam o lugar, e os arquivos de antes ficam guardados. Pode continuar de onde parou."""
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
        for copy in (self.single.backup, self._single_suspended.with_name(SUSPENDED + '.bak'), self._single_second):
            copy.unlink(missing_ok=True)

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
        model = self.model.name if self.model is not None else self._made_with()
        return json.dumps({'version': SCHEMA_VERSION, **({'model': model} if model else {}), 'items': items})

    def _made_with(self) -> str | None:
        for identity_id, person in self._people.items():
            for code in person.light:
                return json.loads((self.folder / identity_id / SAMPLES / code / SAMPLE).read_text(encoding='utf-8')).get('model')
        return None

    def exchange(self) -> Iterator[tuple[str, str]]:
        """Os arquivos de todas as pessoas, no formato de troca: (nome, conteúdo). A galeria vem por último."""
        if not self.ready:
            raise OSError('o cadastro ainda não foi convertido')
        whole = self.bundle()
        if self.held.samples or self.held.released or self.held.different:
            yield SUSPENDED, file_text(self.held)
        pairs, model = {}, None
        for identity_id, person in self._people.items():
            for code in person.paired:
                raw = json.loads((self.folder / identity_id / SAMPLES / code / SECOND).read_text(encoding='utf-8'))
                pairs[code], model = raw['v'], raw['model']
        if pairs:
            yield SINGLE_SECOND, json.dumps({'version': 1, 'model': model, 'pairs': pairs})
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
        for path in [p for end in OLD_ENDINGS for p in self.path.parent.glob(f'*{end}')]:
            if expired(path):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
                log(f'Arquivo do formato anterior apagado ({path.name})')

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as amostras dele também saem dos arquivos antigos guardados."""
        for path in [self.path, *(p for end in OLD_ENDINGS for p in self.path.parent.glob(f'gal*.json{end}'))]:
            forget_in(path, identity_id)
        forget_in(self._single_suspended.with_name(SUSPENDED + KEPT), identity_id, drop_suspended)
        for directory in (self.photos.directory.with_name(self.photos.directory.name + KEPT), self.photos.directory):
            PhotoStore(directory).delete(identity_id)
        shutil.rmtree(self.folder.with_name(FOLDER + KEPT) / identity_id, ignore_errors=True)


def folder_item(folder: Path) -> tuple[dict | None, str | None]:
    """(pessoa, modelo) de uma pasta tirada de um backup: a desta versão ou a da 1.8.0. None: nenhuma amostra."""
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


def write_json(path: Path, content: dict) -> None:
    """Troca o arquivo de uma vez, já gravado no disco."""
    tmp = path.with_name(path.name + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(content, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
