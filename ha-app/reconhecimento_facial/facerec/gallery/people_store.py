"""Uma pasta por pessoa, com tudo o que é do cadastro dela:

    people/<ID>/person.json      as amostras, o nome, a cor
    people/<ID>/person.json.bak  a versão anterior
    people/<ID>/photo.jpg        a melhor foto

Cada person.json é uma galeria de uma pessoa só, com a mesma gravação segura (ver store.py): um arquivo estragado não leva as
outras pessoas. Só é gravado o de quem mudou.

O arquivo único (gallery.json) com a pasta photos/ continua sendo o formato de troca: cópia para outra instalação, cópia diária e
backup antigo. Se ele for encontrado e a pasta people/ ainda não existir, tudo passa para ela, conferido, e os antigos ficam
guardados por 30 dias.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from ..log import error_text, log
from .photos import PhotoStore
from .store import OLD_COPY_KEEP, SCHEMA_VERSION, EmbeddingModel, GalleryStore, expired, forget_in

FOLDER, PERSON, PHOTO = 'people', 'person.json', 'photo.jpg'
KEPT = '.anterior'  # os do formato único, guardados para poder voltar
GONE = '.apagada'  # pasta de quem foi apagado, até ela terminar de sair do disco
# muda a cada reconhecimento, e não é cadastro: fica no banco, se houver (ver `activity_apart`)
ACTIVITY = ('recognitions', 'last_seen', 'last_room', 'face_light')


class PeoplePhotos(PhotoStore):
    """As fotos dentro da pasta de cada pessoa; antes da conversão, na pasta única."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder.with_name('photos'))
        self.folder = folder

    def path(self, identity_id: str) -> Path:
        return self.folder / identity_id / PHOTO if self.folder.is_dir() else super().path(identity_id)


class PeopleStore:
    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = (),
                 model: EmbeddingModel | None = None) -> None:
        """`path`: onde ficava o arquivo único; a pasta das pessoas fica ao lado."""
        self.path, self.model = path, model
        self.folder = path.with_name(FOLDER)
        self.single = GalleryStore(path, legacy_path, initial_paths, model)
        self.photos = PeoplePhotos(self.folder)
        self.kept = path.with_name(path.name + KEPT)
        self.kept_photos = self.photos.directory.with_name(self.photos.directory.name + KEPT)
        self.activity_apart = False  # a atividade é guardada em outro lugar: sozinha, não faz gravar o arquivo
        self._written: dict[str, tuple[str, str]] = {}  # ID -> as marcas do que está no arquivo dele

    def _of(self, identity_id: str) -> GalleryStore:
        return GalleryStore(self.folder / identity_id / PERSON, model=self.model)

    def _ids(self) -> list[str]:
        """Também quem só tem a cópia: o App caiu entre as duas trocas de uma gravação."""
        return sorted(p.name for p in self.folder.iterdir() if not p.name.endswith(GONE) and any((p / name).exists() for name in (PERSON, PERSON + '.bak')))

    def load(self) -> tuple[list[dict], bool]:
        """Devolve (pessoas, precisa gravar)."""
        if not self.folder.is_dir():
            items, _ = self.single.load()
            try:
                self._split(items)
            except OSError as e:  # disco cheio: tudo continua no arquivo único, e `save` tenta de novo
                log(error_text('separar o cadastro em uma pasta por pessoa', e) or '')
                return items, True
        else:
            self._put_single_away()  # só há o que guardar se o App caiu no fim da conversão
        for left in self.folder.glob(f'*{GONE}'):
            shutil.rmtree(left, ignore_errors=True)
        people: dict[str, dict] = {}
        pending = False
        for identity_id in self._ids():
            items, changed = self._of(identity_id).load()
            pending |= changed
            if not items:
                log(f'{identity_id}: nenhum arquivo legível, a pessoa ficou fora do reconhecimento. As outras não são afetadas')
            for item in items:
                if item['id'] not in people:
                    people[item['id']] = item
                    if not changed:
                        self._written[item['id']] = _marks(item)
        return sorted(people.values(), key=lambda d: d.get('created_at') or 0), pending

    def save(self, items: list[dict]) -> None:
        """Grava quem mudou e só depois apaga quem saiu: se o App cair no meio, sobra alguém repetido, mas ninguém se perde."""
        if not self.folder.is_dir():
            self._split(items)
        for item in items:
            marks = _marks(item)
            if self._written.get(item['id'], ('', ''))[self.activity_apart] != marks[self.activity_apart]:
                self._of(item['id']).save([item])
                self._written[item['id']] = marks
        for identity_id in self._written.keys() - {item['id'] for item in items}:
            folder = self.folder / identity_id
            gone = folder.with_name(folder.name + GONE)
            if folder.exists():  # a troca de nome é de uma vez: se o App cair, a pessoa não volta pela metade
                os.replace(folder, gone)
                shutil.rmtree(gone)
            del self._written[identity_id]

    def _split(self, items: list[dict]) -> None:
        """Passa as pessoas do arquivo único para a pasta, que só recebe o nome certo depois de conferida."""
        new = self.folder.with_name(FOLDER + '.tmp')
        if new.exists():
            shutil.rmtree(new)  # de uma tentativa que não terminou: as pessoas continuam no arquivo único
        new.mkdir(parents=True)
        for item in items:
            one = GalleryStore(new / item['id'] / PERSON, model=self.model)
            one.save([item])
            photo, same = self.photos.read(item['id']), True
            if photo is not None:
                (new / item['id'] / PHOTO).write_bytes(photo)
                same = (new / item['id'] / PHOTO).read_bytes() == photo
            if not same or json.loads(one.path.read_text(encoding='utf-8'))['items'] != json.loads(json.dumps([item])):
                raise OSError(f'{item["id"]}: o arquivo gravado não confere com a galeria')
        self.kept.unlink(missing_ok=True)  # de uma conversão anterior a esta
        if self.kept_photos.exists():
            shutil.rmtree(self.kept_photos)
        os.replace(new, self.folder)
        self._put_single_away()
        if items:
            log(f'Cadastro: uma pasta por pessoa em {FOLDER} ({len(items)}), com as mesmas amostras e fotos')

    def _put_single_away(self) -> None:
        source = next((p for p in (self.path, self.single.backup) if p.exists()), None)
        for old, kept in ((source, self.kept), (self.photos.directory, self.kept_photos)):
            if old is None or not old.exists():
                continue
            if kept.exists():  # apareceu depois da conversão (ex.: uma versão antiga do App foi usada)
                log(f'{old.name} ignorado: o cadastro está na pasta {FOLDER}')
                continue
            os.replace(old, kept)
            os.utime(kept)  # o prazo conta da conversão
            log(f'O cadastro no formato anterior ficou em {kept.name} por {OLD_COPY_KEEP // 86400} dias')
        if not self.path.exists():
            self.single.backup.unlink(missing_ok=True)

    def bundle(self) -> str:
        """Todas as pessoas num arquivo só, no formato de troca."""
        items: list[dict] = []
        model: dict[str, str] = {}
        for identity_id in self._ids() if self.folder.is_dir() else ():
            store = self._of(identity_id)
            content = json.loads((store.path if store.path.exists() else store.backup).read_text(encoding='utf-8'))
            items += content['items']
            model = {'model': content['model']} if content.get('model') else model
        return json.dumps({'version': SCHEMA_VERSION, **model, 'items': items})

    def photo_files(self) -> dict[str, Path]:
        """As fotos com o nome do formato de troca: photos/<ID>.jpg."""
        return {f'photos/{i}.jpg': self.photos.path(i) for i in (self._ids() if self.folder.is_dir() else ()) if self.photos.exists(i)}

    def remove_old_copy(self) -> None:
        """Apaga os arquivos únicos vencidos, com a pasta em uso."""
        for path in (self.kept, self.kept_photos, self.single.old_copy):
            if self.folder.is_dir() and expired(path):
                shutil.rmtree(path) if path.is_dir() else path.unlink()
                log(f'Galeria antiga apagada ({path.name})')

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as amostras dele também saem dos arquivos únicos guardados."""
        for path in (self.kept, self.single.old_copy, self.path):
            forget_in(path, identity_id)
        for directory in (self.kept_photos, self.photos.directory):
            PhotoStore(directory).delete(identity_id)


def _marks(item: dict) -> tuple[str, str]:
    """(a marca de tudo, a marca sem a atividade): diz se a pessoa mudou desde a última gravação."""
    def mark(content: dict) -> str:
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return mark(item), mark({k: v for k, v in item.items() if k not in ACTIVITY})
