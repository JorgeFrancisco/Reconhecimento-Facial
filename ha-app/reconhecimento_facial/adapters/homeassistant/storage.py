"""Arquivos do App: caminhos, banco do App, formatos antigos e cópia da galeria pelo /share."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path

from facerec.config import CameraConfig
from facerec.database import Database
from facerec.device import TRIAL
from facerec.gallery import PeopleStore
from facerec.gallery.clean import clean_entry
from facerec.gallery.people_store import file_items, folder_item
from facerec.gallery.sample import unpack
from facerec.i18n import LANGUAGES, PT, t
from facerec.log import error_text, log

from . import mode

DATA = Path(mode.option('DATA', '/data'))
APP_DB = DATA / 'app.db'  # cadastro, câmeras e ajustes (ver facerec/database.py)
HISTORY = DATA / 'history.db'  # quem esteve, passagens e luz, só texto e números
GALLERY = DATA / 'gallery.json'  # o cadastro num arquivo só: até a 1.7.1 e no formato de troca
LEGACY_GALLERY = DATA / 'galeria.json'  # nome usado até a versão 0.6
SUSPENDED = DATA / 'suspended.json'
SECOND = DATA / 'gallery_second.json'
PHOTOS = DATA / 'photos'
LEGACY_PHOTOS = DATA / 'fotos'
APP_DIR = Path(__file__).resolve().parents[2]
# galeria para semear uma instalação nova (não versionada; só existe se copiada para o servidor)
# avulso: começa sempre vazio, sem as pessoas de quem montou a imagem
INITIAL_GALLERIES = () if mode.STANDALONE else (APP_DIR / 'initial_gallery.json', APP_DIR / 'galeria_inicial.json')
SHARE = DATA / 'share' if mode.STANDALONE else Path('/share/reconhecimento_facial')  # cópia temporária para trocar de instalação
MODELS = DATA / 'models'  # modelos baixados ficam salvos entre reinícios
LEGACY_MODELS = DATA / 'modelos'  # nome usado até a 1.12.6
# galeria antiga (ex.: tirada de um backup) cujas amostras voltam para os IDs que já existem
RESTORE = SHARE / 'juntar_amostras.json'

OPTION = 'option.'  # ajustes da página, no banco
CONVERTED, SWITCHED, SHARED = 'files_converted', 'all_on', OPTION + 'shared'
ENTITY_LANGUAGE = 'entity_language'
# arquivos de até a 1.8.0, agora no banco
OLD_FILES = ('settings.json', 'switches.json', 'exclusion.json', 'prefs.json', 'terms.json', 'access.json', 'exported.json')

_open: dict[Path, Database] = {}


def database() -> Database:
    """O banco do App, um só por pasta. Na primeira vez, recebe o que estava em arquivos."""
    if APP_DB not in _open:
        found = Database(APP_DB)
        if not found.get(CONVERTED):
            _bring_files(found)
        _remove_files()
        _open[APP_DB] = found
    return _open[APP_DB]


def _saved(what: str, work: Callable[[sqlite3.Connection], object]) -> bool:
    """Grava de uma vez (False: não deu). Disco cheio não derruba o App: o ajuste vale até ele reiniciar."""
    try:
        with database().change() as db:
            work(db)
    except (OSError, sqlite3.IntegrityError) as e:
        if (text := error_text(t('gravar {what}', what=what), e)) is not None:
            log(text)
        return False
    return True


# ------------------------------------------------------ câmeras e ajustes ---
def load_settings() -> dict | None:
    """Câmeras e ajustes da página (None: ainda não copiados das opções do HA)."""
    if database().get(SHARED) is None:
        return None
    cameras = database().rows('SELECT slug, room, source, motion_entity, detect_source FROM cameras ORDER BY position')
    options = database().rows('SELECT name, value FROM settings WHERE name GLOB ?', (OPTION + '*',))
    return {'cameras': [dict(zip(('key', 'room', 'source', 'motion_entity', 'detect_source'), c)) for c in cameras],
            **{name.removeprefix(OPTION): json.loads(value) for name, value in options}}


def save_settings(settings: dict) -> bool:
    return _saved(t('as câmeras e os ajustes'), lambda db: _write_settings(db, settings))


def _write_settings(db: sqlite3.Connection, settings: dict) -> None:
    cameras = []
    for position, c in enumerate(settings.get('cameras', [])):
        slug = CameraConfig(c['room'], c['source'], key=c.get('key') or '').slug
        cameras.append((slug, position, c['room'], c['source'], c.get('motion_entity') or '', c.get('detect_source') or ''))
    for slug, in db.execute('SELECT slug FROM cameras').fetchall():
        if slug not in {c[0] for c in cameras}:
            db.execute('DELETE FROM cameras WHERE slug = ?', (slug,))  # a região e os interruptores dela vão junto
    db.executemany('INSERT INTO cameras VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT DO UPDATE SET position = excluded.position, room = excluded.room, '
                   'source = excluded.source, motion_entity = excluded.motion_entity, detect_source = excluded.detect_source', cameras)
    database_set(db, {OPTION + key: value for key, value in settings.items() if key != 'cameras'})


def database_set(db: sqlite3.Connection, values: dict) -> None:
    db.executemany('INSERT INTO settings VALUES (?, ?) ON CONFLICT DO UPDATE SET value = excluded.value',
                   [(name, json.dumps(value, ensure_ascii=False)) for name, value in values.items()])


def load_switches() -> tuple[bool, dict[str, set[str]]]:
    """(geral ligado, {chave: ambientes}); as chaves são as de mqtt.SWITCHES e os ambientes vão pelo slug.

    Valem também depois de reiniciar o App.
    """
    kept: dict[str, set[str]] = {}
    for camera, name in database().rows('SELECT camera, name FROM camera_switches'):
        kept.setdefault(name, set()).add(camera)
    return bool(database().get(SWITCHED, True)), kept


def save_switches(all_on: bool, kept: dict[str, set[str]]) -> bool:
    return _saved(t('os interruptores'), lambda db: _write_switches(db, all_on, kept))


def _write_switches(db: sqlite3.Connection, all_on: bool, kept: dict[str, set[str]]) -> None:
    database_set(db, {SWITCHED: all_on})
    db.execute('DELETE FROM camera_switches')
    db.executemany('INSERT INTO camera_switches VALUES (?, ?)', sorted((camera, name) for name, cameras in kept.items() for camera in cameras))


def load_regions() -> dict:
    return {camera: json.loads(content) for camera, content in database().rows('SELECT camera, content FROM exclusion_regions')}


def save_regions(regions: dict) -> bool:
    return _saved(t('a região de exclusão'), lambda db: _write_regions(db, regions))


def _write_regions(db: sqlite3.Connection, regions: dict) -> None:
    db.execute('DELETE FROM exclusion_regions')
    db.executemany('INSERT INTO exclusion_regions VALUES (?, ?)', [(camera, json.dumps(content)) for camera, content in regions.items()])


def load_prefs() -> dict:
    return database().get('prefs', {})


def save_prefs(prefs: dict) -> bool:
    return _saved(t('as preferências'), lambda db: database_set(db, {'prefs': prefs}))


def save_terms(terms: dict, language: str) -> bool:
    """O aceite e o idioma das entidades do HA, escolhido na instalação."""
    return _saved(t('o aceite'), lambda db: database_set(db, {'terms': terms, ENTITY_LANGUAGE: language}))


def entity_language() -> str:
    """O idioma das entidades do HA. Sem registro, a instalação é de antes da 1.14.0: todas estão em português."""
    found = database().get(ENTITY_LANGUAGE)
    return found if found in LANGUAGES else PT


def in_use() -> bool:
    """O App já foi usado nesta pasta."""
    return (people().folder.exists() or any(path.exists() for path in (GALLERY, LEGACY_GALLERY, HISTORY))
            or any(database().get(name) is not None for name in ('terms', SHARED, SWITCHED)))


# ------------------------------------------------------- arquivos antigos ---
def _old(name: str) -> dict:
    """O conteúdo de um arquivo de até a 1.8.0. Ilegível, vale a cópia anterior dele."""
    for path in (APP_DB.with_name(name), APP_DB.with_name(name + '.bak')):
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict):
                return raw
            log(t('{name} ilegível', name=path.name))
        except FileNotFoundError:
            pass
        except ValueError as e:  # um erro de disco não passa daqui: o App não recomeça vazio por isso
            log(t('{name} ilegível: {error}', name=path.name, error=type(e).__name__))
    return {}


def _bring_files(db: Database) -> None:
    """Tudo ou nada: se não der, os arquivos continuam valendo na próxima partida."""
    old = {name: _old(name) for name in OLD_FILES}
    with db.change() as change:
        if isinstance(old['settings.json'].get('cameras'), list):
            _write_settings(change, old['settings.json'])
        known = {slug for slug, in change.execute('SELECT slug FROM cameras').fetchall()}
        if switches := old['switches.json']:
            _write_switches(change, bool(switches.pop('all_on', True)), {k: known.intersection(v) for k, v in switches.items() if isinstance(v, list)})
        _write_regions(change, {k: v for k, v in old['exclusion.json'].items() if k in known})
        access = old['access.json']
        if access.get('hash') and access.get('salt'):
            database_set(change, {'access': {'salt': access['salt'], 'hash': access['hash']}})
            change.executemany('INSERT INTO sessions VALUES (?, ?)', [(str(k), float(v)) for k, v in (access.get('sessions') or {}).items()])
        database_set(change, {name.removesuffix('.json'): old[name] for name in ('prefs.json', 'terms.json', 'exported.json') if old[name]})
        database_set(change, {CONVERTED: True, **({TRIAL: True} if APP_DB.with_name('testando_placa').exists() else {})})
    if any(old.values()):
        log(t('Câmeras e ajustes passados dos arquivos para o banco do App'))


def _remove_files() -> None:
    """Os arquivos que já passaram para o banco."""
    for name in OLD_FILES:
        for path in (APP_DB.with_name(name), APP_DB.with_name(name + '.bak')):
            path.unlink(missing_ok=True)
    APP_DB.with_name('testando_placa').unlink(missing_ok=True)


def models_folder() -> Path:
    """Onde ficam os modelos. A pasta com o nome antigo é renomeada, para não baixar tudo de novo."""
    if LEGACY_MODELS.is_dir() and not MODELS.exists():
        os.replace(LEGACY_MODELS, MODELS)
    return MODELS


def migrate_photo_folder() -> None:
    """Pasta de fotos com o nome antigo (fotos) -> nome novo (photos)."""
    if LEGACY_PHOTOS.is_dir() and not PHOTOS.exists() and not people().folder.exists():
        os.replace(LEGACY_PHOTOS, PHOTOS)
        log(t('Pasta de fotos renomeada para o nome novo'))


# ---------------------------------------------------------------- cadastro ---
def people(model=None) -> PeopleStore:
    """O cadastro no disco, sem abrir a galeria."""
    return PeopleStore(GALLERY, LEGACY_GALLERY, INITIAL_GALLERIES, model, database())


def import_from_share() -> None:
    """Instalação nova (sem galeria) e cópia exportada no /share: traz a galeria e as fotos."""
    if people().folder.exists() or GALLERY.exists() or LEGACY_GALLERY.exists() or GALLERY.with_name(GALLERY.name + '.bak').exists():
        return
    source = next((p for p in (SHARE / GALLERY.name, SHARE / LEGACY_GALLERY.name) if p.exists()), None)
    if source is None:
        return
    for photos in (SHARE / 'photos', SHARE / 'fotos'):
        if photos.is_dir():
            shutil.copytree(photos, PHOTOS, dirs_exist_ok=True)
    for extra in (SUSPENDED, SECOND):
        if (SHARE / extra.name).exists():
            shutil.copy2(SHARE / extra.name, extra)
    shutil.copy2(source, GALLERY.with_name(source.name))  # por último: galeria presente = importação completa
    log(t('Galeria e fotos importadas de {share}. Apague essa pasta depois de conferir', share=SHARE))


def restore_samples_from_share(gallery) -> None:
    """Junta aos IDs atuais as amostras antigas postas no /share (uma vez só).

    Serve para devolver amostras perdidas (ex.: a do cadastro original): uma galeria inteira (juntar_amostras.json) ou o
    banco das amostras (juntar_amostras.db) ou as pastas das pessoas, da 1.8.0 à 1.11.0 (juntar_amostras/<ID>), tirados de um backup. IDs que não existem mais são ignorados: nada é criado.
    Depois de usado, o arquivo ou a pasta ganha o final ".juntado".
    """
    folder, database_file = RESTORE.with_suffix(''), RESTORE.with_suffix('.db')
    source = next((p for p in (RESTORE, database_file, folder) if p.exists()), None)
    if source is None:
        return
    try:
        if source == folder:
            found = [folder_item(p) for p in sorted(folder.iterdir()) if p.is_dir()]
        elif source == database_file:
            found = [*file_items(source)]
        else:
            content = json.loads(RESTORE.read_text(encoding='utf-8'))
            found = [(item, content.get('model')) for item in content.get('items', [])]
    except (OSError, sqlite3.Error, ValueError, KeyError, TypeError, AttributeError) as e:
        log(t('Arquivo {source} ignorado: {e}', source=source, e=e))
        return
    model = gallery.store.model
    for item, made_with in found:
        if made_with and model is not None and made_with != model.name:
            log(t('Arquivo {source} ignorado: amostras de outro modelo de reconhecimento ({made_with})', source=source, made_with=made_with))
            return
        try:
            _restore_item(gallery, item or {})
        except (AttributeError, TypeError, ValueError) as e:  # arquivo feito à mão ou de outro modelo
            log(t('Item de {name} ignorado: {e}', name=source.name, e=e))
    source.replace(source.with_name(source.name + '.juntado'))


def _restore_item(gallery, item: dict) -> None:
    identity = next((i for i in gallery.identities if i.id == item.get('id')), None)
    samples, night = item.get('prototypes') or [], item.get('night_prototypes') or []
    if identity is None or not (samples or night):
        log(t('{id}: não existe mais na galeria, amostras não juntadas', id=item.get('id')))
        return
    size = len(identity.all_prototypes[0])
    if any(len(s['v'] if isinstance(s, dict) else s) != size for s in samples + night):  # misturadas, quebrariam toda comparação com a galeria
        raise ValueError(t('amostras de outro modelo (o deste App tem {size} números)', size=size))
    samples, night = ([unpack(c) for s in group if (c := clean_entry(s, size)[0]) is not None] for group in (samples, night))
    kept = gallery.restore_samples(identity, samples, night)
    log(t('{id} ({display_name}): {kept} de {samples} amostras antigas voltaram (agora {samples_text}; a do cadastro original de volta em primeiro)', id=identity.id,
          display_name=gallery.display_name(identity), kept=kept, samples=len(samples) + len(night), samples_text=identity.samples_text()))
