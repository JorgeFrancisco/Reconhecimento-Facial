"""Arquivos do App no HA: caminhos, nomes antigos e cópia da galeria pelo /share."""

from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path

from facerec.gallery.clean import clean_entry
from facerec.gallery.sample import unpack
from facerec.log import error_text, log

DATA = Path('/data')
GALLERY = DATA / 'gallery.json'
SECOND = DATA / 'gallery_second.json'  # amostras do segundo modelo (opção second_model)
LEGACY_GALLERY = DATA / 'galeria.json'  # nome usado até a versão 0.6
PHOTOS = DATA / 'photos'
SUSPENDED = DATA / 'suspended.json'  # amostras suspensas (ver facerec/gallery/suspended.py)
LEGACY_PHOTOS = DATA / 'fotos'
APP_DIR = Path(__file__).resolve().parents[2]
# galeria para semear uma instalação nova (não versionada; só existe se copiada para o servidor)
INITIAL_GALLERIES = (APP_DIR / 'initial_gallery.json', APP_DIR / 'galeria_inicial.json')
SHARE = Path('/share/reconhecimento_facial')  # cópia temporária para trocar de instalação
MODELS = DATA / 'modelos'  # modelos baixados ficam salvos entre reinícios
MIGRATED_KEEP = 3600  # s que a galeria antiga convertida fica guardada antes de ser apagada
SWITCHES = DATA / 'switches.json'  # interruptores de liga/desliga do reconhecimento (geral e por ambiente)
LIGHT = DATA / 'light_reference.json'  # referência de luz de dia de cada câmera (minutos dos últimos dias)
REGIONS = DATA / 'exclusion.json'  # região de exclusão de cada ambiente (quadradinhos e pontos da imagem, sem foto)
PREFS = DATA / 'prefs.json'  # preferências ajustadas no HA (ex.: tempo do Juntar amostras)
# galeria antiga (ex.: tirada de um backup) cujas amostras voltam para os IDs que já existem
RESTORE = SHARE / 'juntar_amostras.json'


def _write_json(path: Path, content) -> bool:
    """Grava de uma vez (False: não deu). Disco cheio não derruba o App: o ajuste vale até ele reiniciar."""
    tmp = path.with_name(path.name + '.tmp')
    try:
        tmp.write_text(json.dumps(content), encoding='utf-8')
        os.replace(tmp, path)
    except OSError as e:
        if (text := error_text(f'gravar {path.name}', e)) is not None:
            log(text)
        return False
    return True


def load_switches() -> tuple[bool, set[str], set[str], set[str], set[str]]:
    """(geral ligado, ambientes desligados, sem a foto do cadastro na lista, sem confirmar pessoas,
    medindo o ângulo do rosto), pelo slug.

    Valem também depois de reiniciar o App.
    """
    try:
        raw = json.loads(SWITCHES.read_text(encoding='utf-8'))
        return (bool(raw.get('all_on', True)), {str(s) for s in raw.get('rooms_off', [])},
                {str(s) for s in raw.get('photos_off', [])}, {str(s) for s in raw.get('confirm_off', [])},
                {str(s) for s in raw.get('angle_on', [])})
    except (OSError, ValueError, TypeError, AttributeError):
        return True, set(), set(), set(), set()


def save_switches(all_on: bool, rooms_off: set[str], photos_off: set[str], confirm_off: set[str],
                  angle_on: set[str]) -> None:
    _write_json(SWITCHES, {'all_on': all_on, 'rooms_off': sorted(rooms_off), 'photos_off': sorted(photos_off),
                           'confirm_off': sorted(confirm_off), 'angle_on': sorted(angle_on)})


def load_prefs() -> dict:
    try:
        raw = json.loads(PREFS.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(prefs: dict) -> None:
    _write_json(PREFS, prefs)


def load_regions() -> dict:
    try:
        raw = json.loads(REGIONS.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_regions(regions: dict) -> bool:
    return _write_json(REGIONS, regions)


def load_light_days() -> dict:
    try:
        raw = json.loads(LIGHT.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_light_days(days: dict) -> None:
    _write_json(LIGHT, days)


def migrate_photo_folder() -> None:
    """Pasta de fotos com o nome antigo (fotos) -> nome novo (photos)."""
    if LEGACY_PHOTOS.is_dir() and not PHOTOS.exists():
        os.replace(LEGACY_PHOTOS, PHOTOS)
        log('Pasta de fotos renomeada para o nome novo')


def remove_migrated_gallery() -> None:
    """Apaga a galeria antiga (galeria.json.migrada) depois que a nova já está em uso.

    Chamada só depois de a galeria nova abrir sem problemas, e só apaga a antiga se ela foi
    convertida há mais de uma hora (na própria conversão, ela fica como segurança).
    """
    migrated = LEGACY_GALLERY.with_name(LEGACY_GALLERY.name + '.migrada')
    if migrated.exists() and GALLERY.exists() and time.time() - migrated.stat().st_mtime > MIGRATED_KEEP:
        migrated.unlink()
        log(f'Galeria antiga apagada ({migrated.name}): a galeria nova já está em uso')


def import_from_share() -> None:
    """Instalação nova (sem galeria) e cópia exportada no /share: traz a galeria e as fotos."""
    if GALLERY.exists() or LEGACY_GALLERY.exists() or GALLERY.with_name(GALLERY.name + '.bak').exists():
        return
    source = next((p for p in (SHARE / GALLERY.name, SHARE / LEGACY_GALLERY.name) if p.exists()), None)
    if source is None:
        return
    for photos in (SHARE / 'photos', SHARE / 'fotos'):
        if photos.is_dir():
            shutil.copytree(photos, PHOTOS, dirs_exist_ok=True)
    if (SHARE / SUSPENDED.name).exists():
        shutil.copy2(SHARE / SUSPENDED.name, SUSPENDED)
    shutil.copy2(source, DATA / source.name)  # por último: galeria presente = importação completa
    log(f'Galeria e fotos importadas de {SHARE}. Apague essa pasta depois de conferir')


def restore_samples_from_share(gallery) -> None:
    """Junta aos IDs atuais as amostras de uma galeria antiga posta no /share (uma vez só).

    Serve para devolver amostras perdidas (ex.: a do cadastro original). IDs que não existem
    mais são ignorados: nada é criado. Depois de usado, o arquivo ganha o final ".juntado".
    """
    if not RESTORE.exists():
        return
    try:
        content = json.loads(RESTORE.read_text(encoding='utf-8'))
        items, made_with = content.get('items', []), content.get('model')
    except (OSError, ValueError, AttributeError) as e:
        log(f'Arquivo {RESTORE} ignorado: {e}')
        return
    model = gallery.store.model
    if made_with and model is not None and made_with != model.name:
        log(f'Arquivo {RESTORE} ignorado: amostras de outro modelo de reconhecimento ({made_with})')
        return
    for item in items:
        try:
            _restore_item(gallery, item)
        except (AttributeError, TypeError, ValueError) as e:  # arquivo feito à mão ou de outro modelo
            log(f'Item de {RESTORE.name} ignorado: {e}')
    RESTORE.replace(RESTORE.with_name(RESTORE.name + '.juntado'))


def _restore_item(gallery, item: dict) -> None:
    identity = next((i for i in gallery.identities if i.id == item.get('id')), None)
    samples, night = item.get('prototypes') or [], item.get('night_prototypes') or []
    if identity is None or not (samples or night):
        log(f'{item.get("id")}: não existe mais na galeria, amostras não juntadas')
        return
    size = len(identity.all_prototypes[0])
    if any(len(s['v'] if isinstance(s, dict) else s) != size for s in samples + night):  # misturadas, quebrariam toda comparação com a galeria
        raise ValueError(f'amostras de outro modelo (o deste App tem {size} números)')
    samples, night = ([unpack(c) for s in group if (c := clean_entry(s, size)[0]) is not None] for group in (samples, night))
    kept = gallery.restore_samples(identity, samples, night)
    log(f'{identity.id} ({gallery.display_name(identity)}): {kept} de {len(samples) + len(night)} amostras '
        f'antigas voltaram (agora {identity.samples_text()}; a do cadastro original de volta em primeiro)')
