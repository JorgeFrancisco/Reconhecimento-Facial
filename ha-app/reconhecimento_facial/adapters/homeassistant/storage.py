"""Arquivos do App no HA: caminhos, nomes antigos e cópia da galeria pelo /share."""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from pathlib import Path

from facerec.gallery import PeopleStore
from facerec.gallery.clean import clean_entry
from facerec.gallery.sample import unpack
from facerec.log import error_text, log

from . import mode

DATA = Path(mode.option('DATA', '/data'))
GALLERY = DATA / 'gallery.json'
SECOND = DATA / 'gallery_second.json'  # amostras do segundo modelo (opção second_model)
LEGACY_GALLERY = DATA / 'galeria.json'  # nome usado até a versão 0.6
PHOTOS = DATA / 'photos'
SUSPENDED = DATA / 'suspended.json'  # amostras suspensas (ver facerec/gallery/suspended.py)
LEGACY_PHOTOS = DATA / 'fotos'
APP_DIR = Path(__file__).resolve().parents[2]
# galeria para semear uma instalação nova (não versionada; só existe se copiada para o servidor)
# avulso: começa sempre vazio, sem as pessoas de quem montou a imagem
INITIAL_GALLERIES = () if mode.STANDALONE else (APP_DIR / 'initial_gallery.json', APP_DIR / 'galeria_inicial.json')
SHARE = DATA / 'share' if mode.STANDALONE else Path('/share/reconhecimento_facial')  # cópia temporária para trocar de instalação
MODELS = DATA / 'modelos'  # modelos baixados ficam salvos entre reinícios
MIGRATED_KEEP = 3600  # s que a galeria antiga convertida fica guardada antes de ser apagada
SWITCHES = DATA / 'switches.json'  # interruptores de liga/desliga do reconhecimento (geral e por ambiente)
CARD_TRIAL = DATA / 'testando_placa'  # existe só enquanto a placa de vídeo é testada, na partida (ver facerec/device.py)
LIGHT = DATA / 'light_reference.json'  # referência de luz de dia de cada câmera (minutos dos últimos dias)
REGIONS = DATA / 'exclusion.json'  # região de exclusão de cada ambiente (quadradinhos e pontos da imagem, sem foto)
HISTORY = DATA / 'history.db'  # quem esteve, passagens e luz, só texto e números
TERMS = DATA / 'terms.json'  # aceite do aviso da primeira partida
SETTINGS = DATA / 'settings.json'  # câmeras e ajustes feitos na página do App
ACCESS = DATA / 'access.json'  # senha da página (só o hash), no modo avulso
PREFS = DATA / 'prefs.json'  # preferências ajustadas no HA (ex.: tempo do Juntar amostras)
# galeria antiga (ex.: tirada de um backup) cujas amostras voltam para os IDs que já existem
RESTORE = SHARE / 'juntar_amostras.json'


_writing = threading.Lock()  # os comandos do MQTT e os da página chegam em linhas de execução diferentes


def _write_json(path: Path, content) -> bool:
    """Grava de uma vez (False: não deu). Disco cheio não derruba o App: o ajuste vale até ele reiniciar."""
    tmp = path.with_name(path.name + '.tmp')
    try:
        with _writing:
            tmp.write_text(json.dumps(content), encoding='utf-8')
            os.replace(tmp, path)
    except OSError as e:
        if (text := error_text(f'gravar {path.name}', e)) is not None:
            log(text)
        return False
    return True


def load_switches() -> tuple[bool, dict[str, set[str]]]:
    """(geral ligado, {chave: ambientes}); as chaves são as de mqtt.SWITCHES e os ambientes vão pelo slug.

    Valem também depois de reiniciar o App.
    """
    try:
        raw = json.loads(SWITCHES.read_text(encoding='utf-8'))
        return bool(raw.get('all_on', True)), {key: {str(s) for s in slugs} for key, slugs in raw.items() if key != 'all_on'}
    except (OSError, ValueError, TypeError, AttributeError):
        return True, {}


def save_switches(all_on: bool, kept: dict[str, set[str]]) -> bool:
    return _write_json(SWITCHES, {'all_on': all_on, **{key: sorted(slugs) for key, slugs in kept.items()}})


def load_settings() -> dict | None:
    """Câmeras e ajustes da página (None: ainda não copiados das opções do HA). Ilegível, vale a cópia anterior."""
    for path in (SETTINGS, SETTINGS.with_name(SETTINGS.name + '.bak')):
        try:
            raw = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(raw, dict) and isinstance(raw.get('cameras'), list):  # vazia: instalação nova, ainda sem câmeras
                return raw
            log(f'{path.name} incompleto')
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log(f'{path.name} ilegível: {type(e).__name__}')
    return None


def save_settings(settings: dict) -> bool:
    try:
        shutil.copyfile(SETTINGS, SETTINGS.with_name(SETTINGS.name + '.bak'))
    except OSError:
        pass  # ainda não existe, ou sem espaço: a gravação abaixo diz
    return _write_json(SETTINGS, settings)


def save_terms(terms: dict) -> bool:
    return _write_json(TERMS, terms)


def load_prefs() -> dict:
    try:
        raw = json.loads(PREFS.read_text(encoding='utf-8'))
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_prefs(prefs: dict) -> bool:
    return _write_json(PREFS, prefs)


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
    if LEGACY_PHOTOS.is_dir() and not PHOTOS.exists() and not people().folder.exists():
        os.replace(LEGACY_PHOTOS, PHOTOS)
        log('Pasta de fotos renomeada para o nome novo')


def remove_migrated_gallery() -> None:
    """Apaga a galeria antiga (galeria.json.migrada) depois que a nova já está em uso.

    Chamada só depois de a galeria nova abrir sem problemas, e só apaga a antiga se ela foi
    convertida há mais de uma hora (na própria conversão, ela fica como segurança).
    """
    migrated = LEGACY_GALLERY.with_name(LEGACY_GALLERY.name + '.migrada')
    if migrated.exists() and (people().folder.exists() or GALLERY.exists()) and time.time() - migrated.stat().st_mtime > MIGRATED_KEEP:
        migrated.unlink()
        log(f'Galeria antiga apagada ({migrated.name}): a galeria nova já está em uso')


def people() -> PeopleStore:
    """O cadastro no disco, sem abrir a galeria."""
    return PeopleStore(GALLERY)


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
