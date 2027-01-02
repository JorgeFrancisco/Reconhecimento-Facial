"""Cópia diária da galeria no modo avulso (no HA, quem faz isso é o backup do próprio HA).

Um .zip por dia na pasta FACEREC_BACKUP, só com as pessoas, as amostras e as fotos. Endereços e senhas das câmeras, a
senha da página e o histórico não entram. Quem é apagado do App ainda fica nas cópias já feitas, até elas vencerem.

Para voltar uma cópia, com o App parado:  python -m adapters.homeassistant.backup /backup/galeria-2026-12-31.zip
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

from facerec.disk import replace_file, settle_names
from facerec.i18n import EN, t, translated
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
            log(t('Cópia diária da galeria em {folder} (as {keep} últimas)', folder=folder, keep=KEEP))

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
        return bool(storage.people().read())

    def _write(self, target: Path) -> None:
        pack_people(target)
        note(f'Cópia da galeria gravada: {target.name}')


def pack_people(target: Path) -> None:
    """Só o cadastro: o banco inteiro levaria as senhas das câmeras e a da página."""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + '.part')
    people = storage.people()
    with open(os.open(part, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600), 'w+b') as file:
        with zipfile.ZipFile(file, 'w', zipfile.ZIP_DEFLATED) as pack:
            for name, text in people.exchange():
                pack.writestr(name, text)
            for name, photo in people.photo_files().items():
                pack.write(photo, name)
        file.flush()
        os.fsync(file.fileno())
    os.replace(part, target)
    settle_names(target.parent)


def restore(source: Path) -> int:
    """Troca o cadastro pelo da cópia. Devolve quantos arquivos voltaram.

    O de agora vira antes uma cópia igual às diárias, na pasta de dados: voltar atrás é restaurar essa.
    """
    try:
        with zipfile.ZipFile(source) as pack:
            names = pack.namelist()
            if 'gallery.json' not in names or pack.testzip():
                raise ValueError(t('cópia incompleta ou estragada'))
            content = {name: pack.read(name) for name in names if name in _files() or PHOTO.fullmatch(name)}
    except zipfile.BadZipFile as e:
        raise ValueError(t('cópia incompleta ou estragada')) from e
    people = storage.people()
    if people.ready:
        before = storage.GALLERY.with_name(time.strftime('antes-de-restaurar-%Y%m%d-%H%M%S.zip'))
        pack_people(before)
        print(f'O cadastro de agora ficou em {before}')
        print(f'The current gallery was kept in {before}')
    shutil.rmtree(storage.PHOTOS, ignore_errors=True)
    storage.PHOTOS.mkdir(parents=True)
    for path in _files().values():
        path.unlink(missing_ok=True)
    for name in sorted(content, key=lambda name: name == 'gallery.json'):  # a galeria por último: com ela, a cópia está completa
        replace_file(_files().get(name) or storage.PHOTOS / name.removeprefix('photos/'), content[name])
    settle_names(storage.PHOTOS, storage.GALLERY.parent)
    people.reset()  # só agora o cadastro de antes sai: até aqui, uma queda de energia o deixa como estava
    return len(content)


if __name__ == '__main__':
    try:
        found = restore(Path(sys.argv[1]))
    except (ValueError, OSError) as e:
        raise SystemExit(f'Nada foi alterado: {e}\nNothing was changed: {translated(e, EN)}') from None
    print(f'Arquivos restaurados: {found}\nFiles restored: {found}')
