"""Trocar foto do ID: por um tempo, a foto da pessoa pode ser trocada por qualquer foto aceitável.

Fora disso, a foto só troca por outra 15% melhor: uma foto ruim com nota alta (ex.: de perto e
nítida, com a mão na frente do rosto) não sai mais. Durante o tempo, a nota da foto atual vale
zero, então a primeira foto aceitável entra, e as melhores que vierem depois a trocam de novo.
Se nenhuma aceitável aparecer, a foto e a nota anteriores voltam.
"""

from __future__ import annotations

from dataclasses import dataclass

from .i18n import t
from .gallery import Gallery, Identity
from .log import note
from .vision.quality import photo_label

DURATION = 120.0  # s (padrão; o usuário pode mudar entre MIN_DURATION e MAX_DURATION)
MIN_DURATION, MAX_DURATION = 10.0, 600.0


@dataclass
class _Swap:
    identity: Identity
    until: float
    old_score: float
    room: str | None  # só a câmera desse ambiente conta (None: qualquer uma)
    old_photo: bytes | None = None  # foto de antes, para o "Cancelar e voltar foto"


class PhotoSwap:
    def __init__(self, gallery: Gallery) -> None:
        self.gallery = gallery
        self.duration = DURATION
        self.swap: _Swap | None = None
        self._last = ''  # última mensagem devolvida (tick só devolve quando muda)

    def set_duration(self, seconds: float) -> None:
        self.duration = min(max(float(seconds), MIN_DURATION), MAX_DURATION)

    @property
    def active(self) -> bool:
        return self.swap is not None

    def allows(self, identity: Identity, room: str) -> bool:
        """A câmera desse ambiente pode trocar a foto dessa pessoa agora."""
        s = self.swap
        return s is None or s.identity is not identity or s.room is None or s.room == room

    def start(self, identity: Identity | None, now: float, room: str | None = None) -> str:
        if identity is None:
            return t('Escolha um ID na lista antes de trocar a foto')
        name = self.gallery.display_name(identity)
        if not self.gallery.has_photo(identity):
            return t('{name} ainda não tem foto: a primeira aceitável será usada automaticamente', name=name)
        if self.swap is not None:
            if self.swap.identity is identity:
                self.swap.until, self.swap.room = now + self.duration, room
                self._last = self._running_text(self.swap)
                return self._last
            self._finish(self.swap)  # outro ID: encerra a troca anterior
        self.swap = _Swap(identity, now + self.duration, identity.photo_score, room, self.gallery.photo(identity))
        self.gallery.demote_photo(identity)
        where = f' na câmera {room}' if room else ''
        note(f'Trocar foto de {name} ({identity.id}): {self.duration:g} s esperando uma foto aceitável{where}')
        self._last = self._running_text(self.swap)
        return self._last

    def _running_text(self, s: _Swap) -> str:
        name = self.gallery.display_name(s.identity)
        if self._swapped(s):
            return t('Foto de {name} trocada (foto {photo_label}); até o fim do prazo, uma melhor ainda pode substituí-la', name=name,
                     photo_label=photo_label(s.identity.photo_score))
        camera = t('a câmera {room}', room=s.room) if s.room else t('a câmera')
        return t('Trocando a foto de {name}: fique de frente para {camera}, perto e com luz', name=name, camera=camera)

    def remaining(self, now: float) -> str:
        """Tempo que falta, de segundo em segundo ('43 s'), ou '—' sem troca de foto."""
        s = self.swap
        return f'{max(int(s.until - now + 0.999), 0)} s' if s is not None else '—'

    def tick(self, now: float) -> str | None:
        """No fim do tempo encerra; antes disso, avisa quando a foto foi trocada. Devolve a mensagem nova."""
        s = self.swap
        if s is None:
            return None
        msg = self._finish(s) if now >= s.until else self._running_text(s)
        if msg == self._last:
            return None
        self._last = msg
        return msg

    @staticmethod
    def _swapped(s: _Swap) -> bool:
        """Chegou foto aceitável: durante a troca a nota fica zero até alguma foto ser guardada."""
        return s.identity.photo_score > 0

    def cancel(self) -> str:
        """Botão "Cancelar e voltar foto": encerra agora e volta a foto de antes (mesmo se veio outra)."""
        s = self.swap
        if s is None:
            return t('Nenhuma troca de foto em andamento')
        self.swap = None
        name = self.gallery.display_name(s.identity)
        if s.old_photo is not None:
            self.gallery.restore_photo(s.identity, s.old_photo, s.old_score)
        note(f'Trocar foto de {name} cancelado: voltou a foto anterior')
        self._last = t('Troca cancelada: {name} voltou para a foto anterior', name=name)
        return self._last

    def stop(self) -> str:
        """Botão "Parar Trocar foto": encerra agora (fica a foto nova, se veio; senão a anterior)."""
        if self.swap is None:
            return t('Nenhuma troca de foto em andamento')
        self._last = self._finish(self.swap, stopped=True)
        return self._last

    def _finish(self, s: _Swap, stopped: bool = False) -> str:
        self.swap = None
        name = self.gallery.display_name(s.identity)
        if self._swapped(s):
            label = photo_label(s.identity.photo_score)
            note(f'Foto de {name} trocada (nota {s.identity.photo_score:.0f}, {label})')
            return t('Foto de {name} trocada (foto {label})', name=name, label=label)
        s.identity.photo_score = s.old_score  # nenhuma aceitável: volta a nota da foto anterior
        self.gallery.mark_dirty()
        when = t('até parar') if stopped else t('em {duration:g} s', duration=self.duration)
        note(f'Trocar foto de {name}: nenhuma foto aceitável {when}, ficou a anterior')
        return (t('Nenhuma foto aceitável de {name} {when}: ficou a anterior. Tente de frente para a câmera, perto e com luz', name=name, when=when))
