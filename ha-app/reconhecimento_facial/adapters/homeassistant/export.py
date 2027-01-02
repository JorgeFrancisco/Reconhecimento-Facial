"""Cópia da galeria no /share (opção "Exportar galeria"), apagada sozinha depois de um dia.

O /share é lido por outros Apps, e a cópia tem os dados dos rostos e as fotos: serve para trocar de
instalação e não pode ficar esquecida lá. O que foi copiado, e quando, fica anotado no banco do App, porque o
prazo precisa valer também quando o App reinicia.
"""

from __future__ import annotations

import shutil
import time
from pathlib import Path

from facerec.i18n import t
from facerec.log import error_text, log

from . import storage

KEEP = 24 * 3600  # s que a cópia fica no /share
CHECK_INTERVAL = 60.0  # s entre conferências do prazo


class ExportedCopy:
    """A cópia feita por este App. Só apaga o que ele mesmo copiou, nunca outros arquivos da pasta."""

    def __init__(self) -> None:
        self.state = self._load()
        self._checked_at: float | None = None

    def _load(self) -> dict:
        try:
            raw = storage.database().get('exported') or {}
            files = {str(k): v for k, v in raw['files'].items()}
            return {'at': float(raw['at']), 'files': files, 'option_off': bool(raw.get('option_off'))}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def _save(self) -> bool:
        try:
            storage.database().set(exported=self.state or None)
        except OSError as e:
            log(error_text(t('anotar a cópia exportada'), e) or '')
            return False
        return True

    def start(self, wanted: bool) -> None:
        """Ao abrir o App: exporta uma vez por vez que a opção é ligada, não a cada reinício."""
        self.clean()
        if not wanted:
            if self.state and not self.state['option_off']:
                self.state['option_off'] = True
                self._save()
        elif self.state and not self.state['option_off']:
            log(t('Exportar galeria: a cópia desta vez já foi feita. Para outra, desligue a opção, reinicie o App e ligue novamente'))
        else:
            self._export()
        self._warn_forgotten()

    def _export(self) -> None:
        people = storage.people()
        try:
            sources: dict[str, Path | str] = {**people.photo_files(), **dict(people.exchange())}  # galeria por último
        except OSError as e:
            log(error_text(t('exportar a galeria'), e) or '')
            return
        # anotado antes de copiar: se o App parar no meio, o que já foi copiado também é apagado
        self.state = {'at': time.time(), 'files': dict.fromkeys(sources), 'option_off': False}
        if not self._save():
            self.state = {}
            log(t('Galeria não exportada: sem gravar em /data, a cópia ficaria no /share sem prazo'))
            return
        try:
            for name, source in sources.items():
                target = storage.SHARE / name
                target.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(source, str):
                    target.write_text(source, encoding='utf-8')
                else:
                    shutil.copy2(source, target)
                self.state['files'][name] = self._mark(target)
        except OSError as e:
            if (text := error_text(t('exportar a galeria'), e)) is not None:
                log(text)
            self._delete()
            self._forget()  # o próximo início tenta de novo
            return
        self._save()
        log(t('Galeria e fotos exportadas para {share}. A cópia é apagada automaticamente em 24 h. Desligue a opção "Exportar galeria" depois da troca',
              share=storage.SHARE))

    @staticmethod
    def _mark(path: Path) -> list:
        """Tamanho e data: se mudarem, alguém pôs outro arquivo no lugar."""
        info = path.stat()
        return [info.st_size, info.st_mtime_ns]

    def tick(self) -> None:
        now = time.monotonic()
        if self._checked_at is None or now - self._checked_at >= CHECK_INTERVAL:
            self._checked_at = now
            self.clean()

    def clean(self) -> None:
        """Apaga a cópia vencida. O que não der para apagar agora é tentado de novo na próxima conferência."""
        if not self.state or not self.state['files']:
            return
        age = time.time() - self.state['at']
        if age < 0:  # o relógio voltou: sem isto, o prazo duraria a diferença a mais
            self.state['at'] = time.time()
            self._save()
        if age < KEEP or not self._delete():
            return
        log(t('Cópia da galeria apagada de {share}: passaram 24 h', share=storage.SHARE))
        self._save()  # fica anotado que a exportação desta vez já foi feita

    def _delete(self) -> bool:
        """Apaga o que foi copiado; devolve se não sobrou nada para tentar de novo."""
        for name, mark in list(self.state['files'].items()):
            path = storage.SHARE / name
            try:
                if path.exists():
                    if mark is not None and self._mark(path) != mark:
                        log(t('{path} não foi apagado: não é mais o arquivo que o App exportou', path=path))
                    else:
                        path.unlink()
                del self.state['files'][name]
            except OSError as e:
                if (text := error_text(t('apagar {name} do /share', name=name), e)) is not None:
                    log(text)
        for folder in (storage.SHARE / 'photos', storage.SHARE):
            try:
                folder.rmdir()  # só se ficou vazia
            except OSError:
                pass
        return not self.state['files']

    def _forget(self) -> None:
        if self.state['files']:
            self._save()  # sobrou algo sem apagar: continua anotado
            return
        self.state = {}
        self._save()

    def _warn_forgotten(self) -> None:
        """Cópias de versões anteriores ou postas à mão: o App avisa, mas não apaga o que não fez."""
        ours = self.state.get('files', {})
        names = (storage.GALLERY.name, storage.LEGACY_GALLERY.name, storage.RESTORE.name + '.juntado',
                 storage.SUSPENDED.name)
        found = [n for n in names if n not in ours and (storage.SHARE / n).exists()]
        if found:
            log(t('Atenção: {share} tem dados de rostos que o App não apaga automaticamente ({found}). Se não precisar mais deles, apague', share=storage.SHARE,
                  found=', '.join(found)))
