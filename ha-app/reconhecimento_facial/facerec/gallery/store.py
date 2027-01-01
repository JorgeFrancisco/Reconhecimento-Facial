"""Gravação segura da galeria no disco.

- Grava num arquivo temporário e troca de uma vez (nunca deixa o arquivo pela metade).
- A versão anterior fica em `<arquivo>.bak` e é usada se o arquivo principal estiver ilegível.
- Arquivo ilegível nunca é apagado nem sobrescrito: é renomeado e guardado ao lado.
- Amostra ou pessoa inválida sai sozinha, sem levar as outras; o arquivo original é guardado ao lado.
- O arquivo diz qual modelo gerou as amostras: as de outro modelo não se comparam, e o App não abre com elas.
- Galerias de formato antigo são convertidas sozinhas para o formato atual. A do formato 3 fica guardada ao lado:
  as versões do App até a 1.3.32 não abrem o formato 4.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from ..log import error_text, log
from .clean import clean_item, sample_size

SCHEMA_VERSION = 4  # 4: cada amostra é um registro com os números e de onde ela veio (ver sample.py)
PLAIN_SAMPLES = 3  # cada amostra era só a lista de números
OLD_COPY_KEEP = 30 * 86400  # s que a galeria do formato 3 fica guardada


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


@dataclass
class _Parsed:
    items: list[dict]  # no formato atual, só com o que serve
    changed: bool  # convertida, ou ainda sem o modelo: precisa gravar
    problems: list[str] = field(default_factory=list)
    lost: set[str] = field(default_factory=set)  # IDs que ficaram sem nenhuma amostra
    plain: bool = False  # estava no formato 3


def _validate(items, model: EmbeddingModel | None, changed: bool) -> _Parsed:
    if not isinstance(items, list):
        raise _Unreadable('corrompida')
    size = model.size if model is not None else sample_size(items)
    found, ids = _Parsed([], changed), set()
    for d in items:
        item, problems = clean_item(d, size)
        label = d['id'] if isinstance(d, dict) and isinstance(d.get('id'), str) else '?'
        if item is None:
            found.lost.add(label)
        elif label in ids:
            problems = ['ID repetido']
        else:
            ids.add(label)
            found.items.append(item)
        if problems:
            found.problems.append(f'{label}: {", ".join(problems)}')
    if items and not found.items:
        raise _Unreadable('corrompida')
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
        raise _Unreadable('corrompida') from None
    try:
        if isinstance(content, dict) and 'version' in content:
            version = content['version']
            if version in (SCHEMA_VERSION, PLAIN_SAMPLES) and not isinstance(version, bool):
                made_with = content.get('model')
                if model is not None and isinstance(made_with, str) and made_with != model.name:
                    raise OtherModelError(
                        f'galeria feita com outro modelo de reconhecimento ({made_with}; o deste App é {model.name}). '
                        f'As amostras não se comparam: volte à versão anterior do App ou cadastre as pessoas novamente'
                    )
                plain = version == PLAIN_SAMPLES
                found = _validate(content.get('items'), model, plain or model is not None and made_with != model.name)
                found.plain = plain
                return found
            if isinstance(version, int) and version > SCHEMA_VERSION:
                raise NewerGalleryError(
                    f'galeria no formato {version}, mais novo que o deste App ({SCHEMA_VERSION}). Atualize o App'
                )
        if isinstance(content, dict) and content.get('versao') == 2:
            return _validate(_convert_v2(content['itens']), model, True)
        if isinstance(content, list):
            if accept_v1:
                return _validate(_convert_v2(content), model, True)
            raise _Unreadable('antiga')
    except (KeyError, TypeError):
        raise _Unreadable('corrompida') from None
    raise _Unreadable('desconhecida')


def _aside(path: Path, reason: str) -> Path:
    """Nome livre para guardar um arquivo com problema, sem tomar o lugar de outro do mesmo segundo."""
    base = path.with_name(f'{path.name}.{reason}-{time.strftime("%Y%m%d-%H%M%S")}')
    return next(p for n in itertools.count(1) if not (p := base if n == 1 else base.with_name(f'{base.name}-{n}')).exists())


def expired(path: Path) -> bool:
    """Uma galeria antiga, guardada para poder voltar, que passou do prazo."""
    return path.exists() and time.time() - path.stat().st_mtime > OLD_COPY_KEEP


def forget_in(path: Path, identity_id: str) -> None:
    """Tira uma pessoa de uma galeria antiga guardada. O prazo dela continua o mesmo."""
    if not path.exists():
        return
    kept_since = path.stat()
    tmp = path.with_name(path.name + '.tmp')
    try:
        content = json.loads(path.read_text(encoding='utf-8'))
        content['items'] = [d for d in content['items'] if d.get('id') != identity_id]
        tmp.write_text(json.dumps(content), encoding='utf-8')
        os.utime(tmp, ns=(kept_since.st_atime_ns, kept_since.st_mtime_ns))
        os.replace(tmp, path)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        path.unlink(missing_ok=True)  # na dúvida, não fica cópia de quem foi apagado
        tmp.unlink(missing_ok=True)


class GalleryStore:
    activity_apart = False  # ver people_store.py

    def __init__(self, path: Path, legacy_path: Path | None = None, initial_paths: tuple[Path, ...] = (),
                 model: EmbeddingModel | None = None) -> None:
        self.path = path
        self.model = model  # None: não confere nem grava o modelo
        self.backup = path.with_name(path.name + '.bak')
        self.tmp = path.with_name(path.name + '.tmp')
        self.old_copy = path.with_name(f'{path.name}.formato{PLAIN_SAMPLES}')  # para voltar a uma versão antiga do App
        self._to_keep: Path | None = None  # galeria do formato 3 a guardar antes da primeira gravação
        self.legacy_path = legacy_path  # galeria com o nome antigo (ex.: galeria.json)
        self.initial_paths = initial_paths  # galeria para semear uma instalação nova

    def load(self) -> tuple[list[dict], bool]:
        """Devolve (itens, precisa gravar). Tenta, nesta ordem: arquivo, cópia .bak, nome antigo, inicial."""
        for path, name in ((self.path, 'galeria'), (self.backup, 'cópia de segurança da galeria')):
            if not path.exists():
                continue
            try:
                found = parse_gallery(_read(path), model=self.model)
            except _Unreadable as e:
                self._set_aside(path, e.reason, name)
                continue
            if found.plain:
                self._to_keep = path
            if found.problems:
                self._keep_original(path, name, found.problems)
            if path == self.backup:
                log(f'Galeria recuperada da cópia de segurança ({len(found.items)} IDs)')
                return found.items, True
            items = found.items + self._recover(found.lost)
            return items, found.changed or bool(found.problems)

        if self.legacy_path is not None and self.legacy_path.exists():
            try:
                found = parse_gallery(_read(self.legacy_path), model=self.model)
            except _Unreadable as e:
                self._set_aside(self.legacy_path, e.reason, 'galeria antiga')
            else:
                items = found.items
                if found.problems:
                    self._keep_original(self.legacy_path, 'galeria antiga', found.problems)
                # grava já no formato novo e só então tira o arquivo antigo do caminho
                try:
                    self.save(items)
                except OSError as e:  # disco cheio: o antigo fica, e a conversão é refeita na próxima vez
                    log(error_text('gravar a galeria convertida', e) or '')
                    return items, True
                done = self.legacy_path.with_name(self.legacy_path.name + '.migrada')
                os.replace(self.legacy_path, done)
                os.utime(done)  # data da conversão (quem limpa arquivos antigos conta a partir dela)
                log(f'Galeria convertida para o formato novo ({len(items)} IDs). O arquivo antigo ficou em {done.name}')
                return items, False

        for path in self.initial_paths:
            if path.exists():
                found = parse_gallery(path.read_text(encoding='utf-8'), accept_v1=True, model=self.model)
                items = found.items
                for problem in found.problems:
                    log(f'{path.name}: {problem}')
                log(f'Galeria nova a partir de {path.name} ({len(items)} IDs)')
                return items, True
        return [], True

    def save(self, items: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._keep_old_format()
        model = {'model': self.model.name} if self.model is not None else {}
        data = json.dumps({'version': SCHEMA_VERSION, **model, 'items': items})
        with open(self.tmp, 'w', encoding='utf-8') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if self.path.exists():
            os.replace(self.path, self.backup)  # a versão anterior vira a cópia de segurança
        os.replace(self.tmp, self.path)  # se cair entre as duas trocas, load() usa a cópia

    def _keep_old_format(self) -> None:
        """Guarda a galeria do formato 3 antes de gravar no atual. Sem espaço, o erro sobe e nada é gravado."""
        source, copying = self._to_keep, self.old_copy.with_name(self.old_copy.name + '.tmp')
        if source is None:
            return
        if source.exists():  # se não existe, _keep_original já a guardou com outro nome
            try:
                with open(source, 'rb') as old, open(copying, 'wb') as new:
                    shutil.copyfileobj(old, new)
                    new.flush()
                    os.fsync(new.fileno())
            except OSError:
                copying.unlink(missing_ok=True)
                raise
            os.replace(copying, self.old_copy)
            log(f'Galeria convertida para o formato {SCHEMA_VERSION}, com as mesmas amostras. A anterior ficou em '
                f'{self.old_copy.name} por {OLD_COPY_KEEP // 86400} dias')
        self._to_keep = None

    def remove_old_copy(self) -> None:
        """Apaga a cópia do formato 3 vencida, com a galeria atual em uso."""
        if self.path.exists() and expired(self.old_copy):
            self.old_copy.unlink()
            log(f'Galeria do formato antigo apagada ({self.old_copy.name})')

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: as amostras dele também saem da cópia do formato 3."""
        forget_in(self.old_copy, identity_id)

    def _recover(self, lost: set[str]) -> list[dict]:
        """Pessoas que ficaram sem amostra nenhuma, como estavam na cópia de segurança."""
        if not lost or not self.backup.exists():
            return []
        try:
            saved = parse_gallery(_read(self.backup), model=self.model).items
        except (_Unreadable, GalleryRefused):
            return []
        items = [d for d in saved if d['id'] in lost]
        for d in items:
            log(f'{d["id"]} recuperado da cópia de segurança da galeria')
        return items

    @staticmethod
    def _keep_original(path: Path, name: str, problems: list[str]) -> None:
        """Guarda o arquivo como estava antes de o App gravar sem as partes inválidas."""
        aside = _aside(path, 'invalida')
        try:
            shutil.copy2(path, aside)
        except OSError:  # sem espaço para a cópia: o próprio arquivo muda de nome (não ocupa mais nada)
            aside.unlink(missing_ok=True)
            os.replace(path, aside)
        log(f'A {name} tinha partes inválidas, deixadas de fora ({"; ".join(problems)}). '
            f'O arquivo original foi guardado como {aside.name}')

    @staticmethod
    def _set_aside(path: Path, reason: str, name: str) -> None:
        aside = _aside(path, reason)
        os.replace(path, aside)
        log(f'A {name} está ilegível ({reason}): foi guardada como {aside.name}, sem apagar nada')
