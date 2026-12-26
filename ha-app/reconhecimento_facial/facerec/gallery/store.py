"""Gravação segura da galeria no disco.

- Grava num arquivo temporário e troca de uma vez (nunca deixa o arquivo pela metade).
- A versão anterior fica em `<arquivo>.bak` e é usada se o arquivo principal estiver ilegível.
- Arquivo ilegível nunca é apagado nem sobrescrito: é renomeado e guardado ao lado.
- Galerias de formato antigo são convertidas sozinhas para o formato atual.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from ..log import log

SCHEMA_VERSION = 3


class NewerGalleryError(RuntimeError):
    """A galeria foi gravada por uma versão mais nova do App: não mexe nela."""


class _Unreadable(Exception):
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


def _read(path: Path) -> str:
    """Texto do arquivo; bytes que não são UTF-8 contam como arquivo corrompido (e o App usa a cópia)."""
    try:
        return path.read_text(encoding='utf-8')
    except UnicodeDecodeError:
        raise _Unreadable('corrompida') from None


def _validate(items) -> list[dict]:
    if not isinstance(items, list):
        raise _Unreadable('corrompida')
    for d in items:
        if not isinstance(d, dict) or not d.get('id') or not (d.get('prototypes') or d.get('night_prototypes')):
            raise _Unreadable('corrompida')
    return items


def parse_gallery(text: str, accept_v1: bool = False) -> tuple[list[dict], bool]:
    """Lê o conteúdo de uma galeria. Devolve (itens no formato atual, se foi convertida).

    O formato 1 (lista solta) só é aceito na galeria inicial: nas galerias em uso ele tinha
    amostras misturadas e é deixado de lado.
    """
    try:
        content = json.loads(text)
    except ValueError:
        raise _Unreadable('corrompida') from None
    try:
        if isinstance(content, dict) and 'version' in content:
            version = content['version']
            if version == SCHEMA_VERSION:
                return _validate(content.get('items')), False
            if isinstance(version, int) and version > SCHEMA_VERSION:
                raise NewerGalleryError(
                    f'galeria no formato {version}, mais novo que o deste App ({SCHEMA_VERSION}). Atualize o App'
                )
        if isinstance(content, dict) and content.get('versao') == 2:
            return _validate(_convert_v2(content['itens'])), True
        if isinstance(content, list):
            if accept_v1:
                return _validate(_convert_v2(content)), True
            raise _Unreadable('antiga')
    except (KeyError, TypeError):
        raise _Unreadable('corrompida') from None
    raise _Unreadable('desconhecida')


class GalleryStore:
    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = ()) -> None:
        self.path = path
        self.backup = path.with_name(path.name + '.bak')
        self.tmp = path.with_name(path.name + '.tmp')
        self.legacy_path = legacy_path  # galeria com o nome antigo (ex.: galeria.json)
        self.initial_paths = initial_paths  # galeria para semear uma instalação nova

    def load(self) -> tuple[list[dict], bool]:
        """Devolve (itens, precisa gravar). Tenta, nesta ordem: arquivo, cópia .bak, nome antigo, inicial."""
        for path, name in ((self.path, 'galeria'), (self.backup, 'cópia de segurança da galeria')):
            if not path.exists():
                continue
            try:
                items, converted = parse_gallery(_read(path))
            except _Unreadable as e:
                self._set_aside(path, e.reason, name)
                continue
            if path == self.backup:
                log(f'Galeria recuperada da cópia de segurança ({len(items)} IDs)')
                return items, True
            return items, converted

        if self.legacy_path is not None and self.legacy_path.exists():
            try:
                items, _ = parse_gallery(_read(self.legacy_path))
            except _Unreadable as e:
                self._set_aside(self.legacy_path, e.reason, 'galeria antiga')
            else:
                # grava já no formato novo e só então tira o arquivo antigo do caminho
                self.save(items)
                done = self.legacy_path.with_name(self.legacy_path.name + '.migrada')
                os.replace(self.legacy_path, done)
                os.utime(done)  # data da conversão (quem limpa arquivos antigos conta a partir dela)
                log(f'Galeria convertida para o formato novo ({len(items)} IDs). O arquivo antigo ficou em {done.name}')
                return items, False

        for path in self.initial_paths:
            if path.exists():
                items, _ = parse_gallery(path.read_text(encoding='utf-8'), accept_v1=True)
                log(f'Galeria nova a partir de {path.name} ({len(items)} IDs)')
                return items, True
        return [], True

    def save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = json.dumps({'version': SCHEMA_VERSION, 'items': items})
        with open(self.tmp, 'w', encoding='utf-8') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if self.path.exists():
            os.replace(self.path, self.backup)  # a versão anterior vira a cópia de segurança
        os.replace(self.tmp, self.path)  # se cair entre as duas trocas, load() usa a cópia

    @staticmethod
    def _set_aside(path: Path, reason: str, name: str) -> None:
        aside = path.with_name(f'{path.name}.{reason}-{time.strftime("%Y%m%d-%H%M%S")}')
        os.replace(path, aside)
        log(f'A {name} está ilegível ({reason}): foi guardada como {aside.name}, sem apagar nada')
