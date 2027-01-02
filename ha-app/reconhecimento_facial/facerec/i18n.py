"""Textos em mais de um idioma.

`t('Entram: {n}.', n=3)` devolve um texto comum, em português, que também sabe se escrever em outro idioma. O App trabalha sempre
com o português; a tradução é feita só ao entregar (ver `translated`), no idioma de quem pediu.

O português é a chave: languages/<idioma>.json leva cada modelo ao traduzido, com os mesmos campos entre chaves. Um idioma novo é
só mais um arquivo. tests/test_i18n.py acusa o texto sem tradução. Um f-string perde a tradução: o valor entra como campo.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Iterable
from functools import cache, lru_cache
from pathlib import Path
from typing import Any

PT, EN = 'pt', 'en'
FOLDER = Path(__file__).with_name('languages')
LANGUAGES = (PT, *sorted(path.stem for path in FOLDER.glob('*.json')))


@cache
def catalog(language: str) -> dict[str, str]:
    return {} if language == PT else json.loads((FOLDER / f'{language}.json').read_text(encoding='utf-8'))


def nearest(wanted: str | None) -> str:
    """O idioma do App para um código como "pt-BR" ou "de": o inglês atende quem não tem o seu."""
    short = (wanted or '').replace('_', '-').split('-')[0].strip().lower()
    return short if short in LANGUAGES else EN


def accepted(header: str | None) -> str:
    """O primeiro idioma atendido do Accept-Language do navegador."""
    asked = [part.split(';')[0].split('-')[0].strip().lower() for part in (header or '').split(',')]
    return next((language for language in asked if language in LANGUAGES), EN)


class Text(str):
    """O texto em português, com o que é preciso para escrevê-lo em outro idioma. `str(texto)` deixa só o português."""

    def to(self, language: str) -> str:
        return str(self)

    def __add__(self, other: str) -> str:
        return joined('', (self, other))

    def __radd__(self, other: str) -> str:
        return joined('', (other, self))


class _Template(Text):
    model: str
    fields: dict[str, Any]

    def to(self, language: str) -> str:
        return catalog(language).get(self.model, self.model).format(**{k: translated(v, language) for k, v in self.fields.items()})


class _Joined(Text):
    separator: str
    parts: tuple

    def to(self, language: str) -> str:
        return translated(self.separator, language).join(translated(part, language) for part in self.parts)


class _Number(Text):
    value: float
    style: str

    def to(self, language: str) -> str:
        return format(self.value, self.style) if language != PT else str(self)


class _Moment(Text):
    at: float
    style: str

    def to(self, language: str) -> str:
        return time.strftime(translated(t(self.style), language), time.localtime(self.at))


class _Capital(Text):
    text: str

    def to(self, language: str) -> str:
        return _upper(translated(self.text, language))


class _Stored(Text):
    def to(self, language: str) -> str:
        return str(self) if language == PT else recognized(str(self), language)


def _upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def t(model: str, /, **fields) -> str:
    text = _Template(model.format(**fields))
    text.model, text.fields = model, fields
    return text


def count(n: int, one: str, many: str) -> str:
    """"1 amostra", "3 amostras": os modelos na lista de traduções são "{n} amostra" e "{n} amostras"."""
    return t('{n} ' + (one if n == 1 else many), n=n)


def capital(text: str) -> str:
    """Com a primeira letra maiúscula."""
    done = _Capital(_upper(text))
    done.text = text
    return done


def joined(separator: str, parts: Iterable[str]) -> str:
    """Como `separator.join(parts)`, sem perder a tradução das partes."""
    kept = tuple(parts)
    text = _Joined(separator.join(kept))
    text.separator, text.parts = separator, kept
    return text


def number(value: float, style: str = '.2f') -> str:
    """Com a vírgula decimal em português e o ponto nos outros idiomas."""
    text = _Number(format(value, style).translate(str.maketrans(',.', '.,')))
    text.value, text.style = value, style
    return text


def moment(at: float, style: str = '%d/%m/%Y %H:%M') -> str:
    """Uma data ou hora: o formato de cada idioma também está na lista de traduções."""
    text = _Moment(time.strftime(style, time.localtime(at)))
    text.at, text.style = at, style
    return text


def stored(text: str) -> str:
    """Um texto que foi gravado já escrito, em português: o modelo é reconhecido na hora de traduzir (sem modelo, fica como está)."""
    return _Stored(text)


@cache
def _models(language: str) -> list[tuple[str, re.Pattern, str]]:
    """(maior trecho fixo, como reconhecer, modelo), do mais específico ao mais geral."""
    found = []
    for model in catalog(language):
        fixed = re.split(r'\{\w+(?::[^}]*)?\}', model)
        if model.startswith('%') or max(sum(c.isalpha() for c in piece) for piece in fixed) < 3:
            continue
        names = re.findall(r'\{(\w+)(?::[^}]*)?\}', model)
        pattern, seen = re.escape(fixed[0]), set()
        for name, piece in zip(names, fixed[1:]):
            pattern += (f'(?P={name})' if name in seen else f'(?P<{name}>.+?)') + re.escape(piece)
            seen.add(name)
        found.append((max(fixed, key=len), re.compile(pattern, re.DOTALL), model))
    return sorted(found, key=lambda entry: -len(re.sub(r'\{.*?\}', '', entry[2])))


@lru_cache(maxsize=4096)
def recognized(text: str, language: str) -> str:
    if (whole := catalog(language).get(text)) is not None:
        return whole
    for fixed, pattern, model in _models(language):
        if fixed in text and (match := pattern.fullmatch(text)):
            fields = {name: recognized(value, language) if ' ' in value else _decimal(value) for name, value in match.groupdict().items()}
            return re.sub(r'\{(\w+)(?::[^}]*)?\}', lambda m: fields[m[1]], catalog(language)[model])
    return _decimal(text)


def _decimal(text: str) -> str:
    return text.replace(',', '.') if re.fullmatch(r'\d+,\d+%?', text) else text


def translated(content: Any, language: str) -> Any:
    """O mesmo conteúdo (textos, listas e dicionários) no idioma pedido. O que não é `Text`, como o nome de alguém, não muda."""
    if isinstance(content, Text):
        return content.to(language)
    if isinstance(content, Exception) and content.args and isinstance(content.args[0], Text):
        return content.args[0].to(language)
    if isinstance(content, dict):
        return {translated(k, language): translated(v, language) for k, v in content.items()}
    if isinstance(content, (list, tuple)):
        return [translated(item, language) for item in content]
    return content


def page(html: str, language: str) -> str:
    """Uma página com os textos marcados como «Texto» no idioma pedido."""
    first, *others = html.split('«')
    done = [first]
    for piece in others:
        model, rest = piece.split('»', 1)
        done += [catalog(language).get(model, model), rest]
    return ''.join(done)
