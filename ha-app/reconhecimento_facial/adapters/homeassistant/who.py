"""Aba "Quem é?" da ficha de um visitante: a quem ele se parece e o que muda no cadastro antes de decidir."""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

from facerec.gallery import Identity
from facerec.gallery.sample import rooms_text, sides_count
from facerec.joining import SIM_LIKELY, JoinPreview, likeness

if TYPE_CHECKING:
    from facerec.hub import Hub

SHOWN = 60  # pessoas na lista da aba; as outras, pela busca
NEW_PERSON = 'nova'  # escolha "não está na lista", no lugar do ID


def plain(text: str) -> str:
    """Sem acentos nem maiúsculas, para a busca."""
    return ''.join(c for c in unicodedata.normalize('NFD', text) if not unicodedata.combining(c)).casefold()


def _number(value: float) -> str:
    return f'{value:.2f}'.replace('.', ',')


def _samples(n: int) -> str:
    return f'{n} amostra' if n == 1 else f'{n} amostras'


def _first_upper(text: str) -> str:
    return text[:1].upper() + text[1:]


def question(hub: Hub, visitor: Identity, search: str = '') -> dict:
    """As escolhas da aba: as pessoas da galeria, da mais parecida para a menos, e a pessoa que ainda não está nela.

    Vão as SHOWN mais parecidas; `search` procura as outras, por parte do nome ou do ID.
    """
    gallery, wanted = hub.gallery, plain(search.strip()[:100])
    likely = [(sim, i) for i, sim in likeness(gallery, visitor) if gallery.has_name(i)]
    best = likely[0] if likely and likely[0][0] >= SIM_LIKELY else None
    found = [(sim, i) for sim, i in likely if wanted in plain(f'{gallery.display_name(i)} {i.id}')] if wanted else likely
    options = [{'id': i.id, 'name': f'{gallery.display_name(i)} (semelhança {_number(sim)})'} for sim, i in found[:SHOWN]]
    text = (f'A pessoa mais parecida é {gallery.display_name(best[1])}, com semelhança {_number(best[0])}. Confira a foto acima antes de decidir.'
            if best else 'Não se parece com ninguém da galeria. Confira a foto acima antes de decidir.')
    return {
        'text': text, 'options': [*options, {'id': NEW_PERSON, 'name': 'Outra pessoa, ainda sem cadastro'}],
        'selected': best[1].id if best and not wanted else '' if likely else NEW_PERSON,
        'search': 'Buscar por nome ou ID' if len(likely) > SHOWN else '',
        'total': '' if len(found) <= SHOWN and not wanted else 'Nenhuma pessoa encontrada' if not found
        else f'Mostrando as {SHOWN} mais parecidas de {len(found)}' if len(found) > SHOWN else f'Encontradas: {len(found)}',
        'version': f'{gallery.index.stamp}/{len(hub.waiting_samples(visitor)[0])}',  # muda quando a prévia muda
        'new': {'id': NEW_PERSON, 'text': 'O visitante passa a ter este nome, com as amostras e a foto que já tem.', 'button': 'Cadastrar com este nome'},
    }


def _advice(p: JoinPreview, name: str) -> str:
    if not p.entering + p.held:
        return 'Recomendado: não juntar. Nenhuma amostra acrescentaria algo ao cadastro.'
    if p.held >= p.entering:
        who = f' {" e ".join(p.resembles)}' if p.resembles else ' outra pessoa'
        return f'Atenção: a maioria das amostras parece ser de{who}. Confira a foto antes de decidir.'
    if not p.advised:
        return f'Atenção: o rosto é pouco parecido com o de {name} (semelhança {_number(p.similarity)}). Junte somente se tiver certeza pela foto.'
    return 'Recomendado: juntar. As amostras combinam com o cadastro e ajudam a reconhecer a pessoa nas próximas vezes.'


def _compare(p: JoinPreview) -> dict:
    """Tabela do cadastro hoje e depois de juntar."""
    before, after = p.before.all_prototypes, p.after.all_prototypes
    rows = [['Total de amostras', str(len(before)), str(len(after))]]
    for count in (sides_count, rooms_text):
        now, then = count(before), count(after)
        rows += [[_first_upper(k), str(now.get(k, 0)), str(then.get(k, 0))] for k in dict.fromkeys([*now, *then])]
    if p.before.night_prototypes or p.after.night_prototypes:
        rows.append(['Luminosidade baixa', str(len(p.before.night_prototypes)), str(len(p.after.night_prototypes))])
    rows.append(['Qualidade média', *map(_number, p.quality)])
    return {'head': ['Cadastro', 'Hoje', 'Depois'], 'rows': rows}


def consequences(p: JoinPreview, name: str) -> dict:
    """O que acontece em cada decisão, para o visitante e a pessoa escolhida."""
    lines = [f'Entram: {_samples(p.entering)}.']
    lines.append(f'Saem do cadastro atual: {_samples(p.leaving)}, por serem muito parecidas com outras de qualidade melhor ou mais recentes.'
                 if p.leaving else 'Nenhuma amostra atual sai.')
    if p.unused:
        lines.append(f'Não são aproveitadas: {_samples(p.unused)}, por serem repetidas.')
    if p.held:
        lines.append(f'Ficam suspensas, fora do reconhecimento: {_samples(p.held)}, por parecerem de outra pessoa.')
    lines.append('A foto passa a ser a do visitante, que tem nota melhor.' if p.photo else 'A foto atual é mantida.')
    return {
        'advice': _advice(p, name), 'warn': not p.advised, 'lines': lines, 'table': _compare(p),
        'buttons': [
            {'keep': True, 'main': p.advised, 'label': f'Juntar ao cadastro de {name}', 'text': 'As amostras passam para o cadastro, como na tabela, e o visitante sai da lista.'},
            {'keep': False, 'main': False, 'label': 'Não juntar e apagar o visitante',
             'text': f'O cadastro de {name} não muda. O visitante é apagado, com as amostras e a foto, e poderá aparecer de novo.'},
        ],
    }
