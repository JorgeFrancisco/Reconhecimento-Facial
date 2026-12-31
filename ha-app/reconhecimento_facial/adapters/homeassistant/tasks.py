"""Escolhas e andamento do Juntar amostras, do Trocar foto e do cadastro, feitos na aba Pessoas da página do App."""

from __future__ import annotations

from facerec import guided, photo_swap
from facerec.log import log

from . import storage


def _limited(value, low: float, high: float, fallback: float) -> float:
    """Tempo vindo da página ou do arquivo, dentro dos limites (inválido: fica o anterior)."""
    try:
        return min(max(float(value), low), high)
    except (TypeError, ValueError):
        return fallback


def guided_seconds(value, fallback: float = guided.DURATION) -> float:
    return _limited(value, guided.MIN_DURATION, guided.MAX_DURATION, fallback)


def photo_seconds(value, fallback: float = photo_swap.DURATION) -> float:
    return _limited(value, photo_swap.MIN_DURATION, photo_swap.MAX_DURATION, fallback)


class Tasks:
    """Câmera, tempo e gravação escolhidos por último (salvos em /data) e o último resultado de cada tarefa."""

    def __init__(self, rooms: list[str]) -> None:
        self.rooms = rooms
        prefs = storage.load_prefs()
        # só a câmera escolhida conta: outra pessoa sozinha em outro ambiente não entra no cadastro
        self.guided_room = prefs.get('guided_room') if prefs.get('guided_room') in rooms else rooms[0]
        self.photo_room = prefs.get('photo_swap_room') if prefs.get('photo_swap_room') in rooms else rooms[0]
        self.guided_seconds = guided_seconds(prefs.get('guided_seconds'))
        self.photo_seconds = photo_seconds(prefs.get('photo_swap_seconds'))
        self.record_guided = prefs.get('record_guided') is True  # gravar vídeo do Juntar amostras (vem desligado)
        self.guided_text = self.photo_text = ''  # andamento ou resultado
        self.enroll_name = ''  # nome para a pessoa nova: o digitado ou o de quem ela se parece

    def choose_guided(self, room: str, seconds, record: bool) -> None:
        self.guided_room, self.guided_seconds, self.record_guided = room, guided_seconds(seconds, self.guided_seconds), record
        self._save('Juntar amostras', room, self.guided_seconds, {
            'guided_room': room, 'guided_seconds': self.guided_seconds, 'record_guided': record})

    def choose_photo(self, room: str, seconds) -> None:
        self.photo_room, self.photo_seconds = room, photo_seconds(seconds, self.photo_seconds)
        self._save('Trocar foto', room, self.photo_seconds, {'photo_swap_room': room, 'photo_swap_seconds': self.photo_seconds})

    @staticmethod
    def _save(what: str, room: str, seconds: float, chosen: dict) -> None:
        prefs = storage.load_prefs()
        if {**prefs, **chosen} != prefs:
            storage.save_prefs({**prefs, **chosen})
            log(f'{what}: câmera {room}, {seconds:g} s')
