"""Cópia diária da galeria no modo avulso (no HA, quem faz isso é o backup do próprio HA).

Um .zip por dia na pasta FACEREC_BACKUP, só com as pessoas, as amostras e as fotos. Endereços e senhas das câmeras, a
senha da página e o histórico não entram. Quem é apagado do App ainda fica nas cópias já feitas, até elas vencerem.

Para voltar uma cópia, com o App parado:  python -m adapters.homeassistant.backup /backup/galeria-2026-12-31.zip
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import zipfile
from pathlib import Path

from facerec.log import log, note

from . import storage

KEEP = 7  # cópias guardadas
CHECK = 600.0  # s entre conferências
OURS = re.compile(r'galeria-\d{4}-\d\d-\d\d\.zip')
PHOTO = re.compile(r'photos/[\w.-]+')


def _files() -> dict[str, Path]:
    return {'gallery.json': storage.GALLERY, 'gallery_second.json': storage.SECOND, 'suspended.json': storage.SUSPENDED}


class GalleryBackup:
    def __init__(self, folder: Path | None) -> None:
        self.folder = folder
        self._next = 0.0
        if folder is not None:
            log(f'Cópia diária da galeria em {folder} (as {KEEP} últimas)')

    def tick(self) -> None:
        if self.folder is None or time.monotonic() < self._next:
            return
        self._next = time.monotonic() + CHECK  # antes: com o disco cheio, não tenta a cada volta
        target = self.folder / f'galeria-{time.strftime("%Y-%m-%d")}.zip'
        if not target.exists() and self._anyone():
            self._write(target)
            for old in sorted(p for p in self.folder.iterdir() if OURS.fullmatch(p.name))[:-KEEP]:
                old.unlink()

    @staticmethod
    def _anyone() -> bool:
        """Galeria vazia não vira cópia: ocuparia o lugar da do dia e, com o tempo, tiraria as que têm pessoas."""
        try:
            return bool(json.loads(storage.GALLERY.read_text(encoding='utf-8')).get('items'))
        except FileNotFoundError:
            return False

    def _write(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + '.part')
        with open(os.open(part, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600), 'w+b') as file, zipfile.ZipFile(file, 'w', zipfile.ZIP_DEFLATED) as pack:
            for name, path in _files().items():
                if path.exists():
                    pack.write(path, name)
            for photo in sorted(storage.PHOTOS.glob('*')) if storage.PHOTOS.is_dir() else ():
                if photo.is_file() and PHOTO.fullmatch(f'photos/{photo.name}'):
                    pack.write(photo, f'photos/{photo.name}')
        os.replace(part, target)
        note(f'Cópia da galeria gravada: {target.name}')


def restore(source: Path) -> int:
    """Troca a galeria pela da cópia; a atual fica ao lado, com .antes no nome. Devolve quantos arquivos voltaram."""
    with zipfile.ZipFile(source) as pack:
        names = pack.namelist()
        if 'gallery.json' not in names or pack.testzip():
            raise ValueError('cópia incompleta ou estragada')
        content = {name: pack.read(name) for name in names if name in _files() or PHOTO.fullmatch(name)}
    for path in (*_files().values(), storage.PHOTOS):
        before = path.with_name(path.name + '.antes')
        if before.exists():
            raise ValueError(f'{before.name} ainda existe: confira e apague antes de restaurar de novo')
    for path in (*_files().values(), storage.PHOTOS):
        if path.exists():
            os.replace(path, path.with_name(path.name + '.antes'))
    storage.PHOTOS.mkdir(parents=True)
    for name, data in content.items():
        (_files().get(name) or storage.PHOTOS / name.removeprefix('photos/')).write_bytes(data)
    return len(content)


if __name__ == '__main__':
    print(f'Arquivos restaurados: {restore(Path(sys.argv[1]))}')
