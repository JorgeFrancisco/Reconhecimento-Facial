"""O cadastro num arquivo só: o formato de troca e o das versões até a 1.7.1 (a 1.8.0 tinha um destes por pessoa).

- Arquivo ilegível nunca é apagado nem sobrescrito: é renomeado e guardado ao lado, e vale a versão anterior (.bak).
- Amostra ou pessoa inválida sai sozinha, sem levar as outras.
- O arquivo diz qual modelo gerou as amostras: as de outro modelo não se comparam, e o App não abre com elas.
- Os formatos 1 a 3, mais antigos, também são lidos.
"""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..i18n import joined, t
from ..log import log
from .clean import clean_item, sample_size

SCHEMA_VERSION = 4  # 4: cada amostra é um registro com os números e de onde ela veio (ver sample.py)
PLAIN_SAMPLES = 3  # cada amostra era só a lista de números
BROKEN_KEEP = 30 * 86400  # s que um arquivo estragado fica guardado
BROKEN = ('*.broken-*', '*.corrompid[ao]-*', '*.antiga-*', '*.desconhecida-*', '*.ilegivel')  # os quatro últimos, até a 1.12.6


@dataclass(frozen=True)
class EmbeddingModel:
    """Modelo que transforma o rosto em amostra: identificação (nome e hash) e quantos números ela tem."""

    name: str
    size: int


class GalleryRefused(RuntimeError):
    """A galeria está boa, mas não serve para este App: não mexe nela."""


class NewerGalleryError(GalleryRefused):
    """A galeria foi gravada por uma versão mais nova do App."""


class OtherModelError(GalleryRefused):
    """As amostras são de outro modelo de reconhecimento."""


class Unreadable(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _convert_v2(items: list[dict]) -> list[dict]:
    """Formato 2 (chaves em português) e formato 1 (uma média por ID) -> formato atual."""
    return [
        {
            'id': d['id'],
            'name': d.get('nome'),
            'prototypes': d.get('prototipos') or [d['embedding']],
            'recognitions': d.get('count', 1),
            'created_at': d.get('created_at', time.time()),
            'photo_score': d.get('foto_nota', 0.0),
            'photo_score_version': d.get('nota_v'),
        }
        for d in items
    ]


def read_text(path: Path) -> str:
    """Texto do arquivo; bytes que não são UTF-8 contam como arquivo corrompido (e o App usa a cópia)."""
    try:
        return path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        raise Unreadable(t('corrompida')) from None


@dataclass
class _Parsed:
    items: list[dict]  # no formato atual, só com o que serve
    problems: list[str] = field(default_factory=list)
    lost: set[str] = field(default_factory=set)  # IDs que ficaram sem nenhuma amostra


def _validate(items, model: EmbeddingModel | None) -> _Parsed:
    if not isinstance(items, list):
        raise Unreadable(t('corrompida'))
    size = model.size if model is not None else sample_size(items)
    found, ids = _Parsed([]), set()
    for d in items:
        item, problems = clean_item(d, size)
        label = d['id'] if isinstance(d, dict) and isinstance(d.get('id'), str) else '?'
        if item is None:
            found.lost.add(label)
        elif label in ids:
            problems = [t('ID repetido')]
        else:
            ids.add(label)
            found.items.append(item)
        if problems:
            found.problems.append(joined(': ', (label, joined(', ', problems))))
    if items and not found.items:
        raise Unreadable(t('corrompida'))
    found.lost -= ids
    return found


def parse_gallery(text: str, accept_v1: bool = False, model: EmbeddingModel | None = None) -> _Parsed:
    """Lê o conteúdo de uma galeria, no formato atual e só com o que serve.

    O formato 1 (lista solta) só é aceito na galeria inicial: nas galerias em uso ele tinha
    amostras misturadas e é deixado de lado.
    """
    try:
        content = json.loads(text)
    except ValueError:
        raise Unreadable(t('corrompida')) from None
    return parse_content(content, accept_v1, model)


def parse_content(content, accept_v1: bool = False, model: EmbeddingModel | None = None) -> _Parsed:
    try:
        if isinstance(content, dict) and 'version' in content:
            version = content['version']
            if version in (SCHEMA_VERSION, PLAIN_SAMPLES) and not isinstance(version, bool):
                made_with = content.get('model')
                if model is not None and isinstance(made_with, str) and made_with != model.name:
                    raise OtherModelError(
                        t('galeria feita com outro modelo de reconhecimento ({made_with}; o deste App é {name}). As amostras não se comparam: volte à versão '
                          'anterior do App ou cadastre as pessoas novamente', made_with=made_with, name=model.name)
                    )
                return _validate(content.get('items'), model)
            if isinstance(version, int) and version > SCHEMA_VERSION:
                raise NewerGalleryError(
                    t('galeria no formato {version}, mais novo que o deste App ({schema_version}). Atualize o App', version=version, schema_version=SCHEMA_VERSION)
                )
        if isinstance(content, dict) and content.get('versao') == 2:
            return _validate(_convert_v2(content['itens']), model)
        if isinstance(content, list):
            if accept_v1:
                return _validate(_convert_v2(content), model)
            raise Unreadable(t('antiga'))
    except (KeyError, TypeError):
        raise Unreadable(t('corrompida')) from None
    raise Unreadable(t('desconhecida'))


def aside_name(path: Path) -> Path:
    """Nome livre para guardar um arquivo com problema, sem tomar o lugar de outro do mesmo segundo."""
    base = path.with_name(f'{path.name}.broken-{time.strftime("%Y%m%d-%H%M%S")}')
    return next(p for n in itertools.count(1) if not (p := base if n == 1 else base.with_name(f'{base.name}-{n}')).exists())


def expired(path: Path) -> bool:
    """Um arquivo estragado, guardado, que passou do prazo."""
    return time.time() - path.stat().st_mtime > BROKEN_KEEP


def broken_files(folder: Path) -> list[Path]:
    """Arquivos estragados, guardados: o que dava para ler deles já foi aproveitado."""
    return sorted({p for name in BROKEN for p in folder.glob(name) if p.is_file()})


def forget_in(path: Path, identity_id: str) -> None:
    """Tira uma pessoa do arquivo único, se ele ainda não foi convertido."""
    if not path.exists():
        return
    tmp = path.with_name(path.name + '.tmp')
    try:
        content = json.loads(path.read_text(encoding='utf-8'))
        content['items'] = [d for d in content['items'] if d.get('id') != identity_id]
        tmp.write_text(json.dumps(content), encoding='utf-8')
        os.replace(tmp, path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        path.unlink(missing_ok=True)  # na dúvida, não fica cópia de quem foi apagado
        tmp.unlink(missing_ok=True)


class GalleryStore:
    """Lê o cadastro de um arquivo só. Quem grava é o PeopleStore, no banco e em pastas."""

    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = (),
                 model: EmbeddingModel | None = None) -> None:
        self.path = path
        self.model = model  # None: não confere o modelo
        self.backup = path.with_name(path.name + '.bak')
        self.legacy_path = legacy_path  # galeria com o nome antigo (ex.: galeria.json)
        self.initial_paths = initial_paths  # galeria para semear uma instalação nova

    def load(self) -> list[dict]:
        """As pessoas. Tenta, nesta ordem: arquivo, cópia .bak, nome antigo, inicial."""
        for path, name in ((self.path, t('galeria')), (self.backup, t('cópia de segurança da galeria')), (self.legacy_path, t('galeria antiga'))):
            if path is None or not path.exists():
                continue
            try:
                found = parse_gallery(read_text(path), model=self.model)
            except Unreadable as e:
                self._set_aside(path, e.reason, name)
                continue
            if found.problems:
                self._keep_original(path)
                log(t('A {name} tinha partes inválidas, deixadas de fora ({problems}). O arquivo original fica guardado', name=name,
                      problems=joined('; ', found.problems)))
            if path == self.backup:
                log(t('Galeria recuperada da cópia de segurança ({items} IDs)', items=len(found.items)))
            return found.items + (self._recover(found.lost) if path == self.path else [])
        for path in self.initial_paths:
            if path.exists():
                found = parse_gallery(path.read_text(encoding='utf-8'), accept_v1=True, model=self.model)
                for problem in found.problems:
                    log(joined(': ', (path.name, problem)))
                log(t('Galeria nova a partir de {name} ({items} IDs)', name=path.name, items=len(found.items)))
                return found.items
        return []

    @staticmethod
    def _keep_original(path: Path) -> None:
        """Uma cópia só, mesmo que a conversão precise ser tentada de novo."""
        if not any(path.parent.glob(f'{path.name}.broken-*')):
            with contextlib.suppress(OSError):  # disco cheio: a conversão também não termina, e o arquivo continua no lugar
                shutil.copyfile(path, aside_name(path))

    def _recover(self, lost: set[str]) -> list[dict]:
        """Pessoas que ficaram sem amostra nenhuma, como estavam na cópia de segurança."""
        if not lost or not self.backup.exists():
            return []
        try:
            saved = parse_gallery(read_text(self.backup), model=self.model).items
        except (Unreadable, GalleryRefused):
            return []
        items = [d for d in saved if d['id'] in lost]
        for d in items:
            log(t('{id} recuperado da cópia de segurança da galeria', id=d['id']))
        return items

    @staticmethod
    def _set_aside(path: Path, reason: str, name: str) -> None:
        aside = aside_name(path)
        os.replace(path, aside)
        os.utime(aside)  # o prazo para apagar conta de agora
        log(t('A {name} está ilegível ({reason}): foi guardada como {name2}, sem apagar nada', name=name, reason=reason, name2=aside.name))
