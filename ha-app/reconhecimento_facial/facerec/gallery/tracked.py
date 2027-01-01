"""Saber, sem varrer o cadastro, se algo mudou nele e em quem.

Cada mudança recebe um número, sempre maior que os anteriores. Quem depende das amostras guarda o número que viu: se o último continua o
mesmo, nada mudou; se não, só as pessoas com número novo precisam ser revistas. Mudar a lista por dentro (append, del...) também conta.
"""

from __future__ import annotations

import itertools

_numbers = itertools.count(1)


class _Last:
    number = 0


def touch() -> int:
    _Last.number = number = next(_numbers)
    return number


def latest() -> int:
    """O número da última mudança, em qualquer pessoa."""
    return _Last.number


def _noting(name: str):
    method = getattr(list, name)

    def change(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        finally:
            self.stamp = touch()
    return change


class TrackedList(list):
    """Uma lista que anota quando mudou."""

    __slots__ = ('stamp',)
    stamp: int

    def __init__(self, items=()) -> None:
        super().__init__(items)
        self.stamp = touch()


for _name in ('append', 'extend', 'insert', 'remove', 'pop', 'clear', 'sort', 'reverse', '__setitem__', '__delitem__', '__iadd__', '__imul__'):
    setattr(TrackedList, _name, _noting(_name))


def tracked(items) -> TrackedList:
    return items if isinstance(items, TrackedList) else TrackedList(items)
