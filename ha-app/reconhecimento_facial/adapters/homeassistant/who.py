"""Aba "Quem é?" da ficha de um visitante: a quem ele se parece e o que muda no cadastro antes de decidir."""

from __future__ import annotations

import unicodedata
from typing import TYPE_CHECKING

from facerec.i18n import capital, count, joined, number, t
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


def _samples(n: int) -> str:
    return count(n, 'amostra', 'amostras')


def question(hub: Hub, visitor: Identity, search: str = '') -> dict:
    """As escolhas da aba: as pessoas da galeria, da mais parecida para a menos, e a pessoa que ainda não está nela.

    Vão as SHOWN mais parecidas; `search` procura as outras, por parte do nome ou do ID.
    """
    gallery, wanted = hub.gallery, plain(search.strip()[:100])
    likely = [(sim, i) for i, sim in likeness(gallery, visitor) if gallery.has_name(i)]
    best = likely[0] if likely and likely[0][0] >= SIM_LIKELY else None
    found = [(sim, i) for sim, i in likely if wanted in plain(f'{gallery.display_name(i)} {i.id}')] if wanted else likely
    options = [{'id': i.id, 'name': t('{display_name} (semelhança {number})', display_name=gallery.display_name(i), number=number(sim))} for sim, i in found[:SHOWN]]
    text = (t('A pessoa mais parecida é {display_name}, com semelhança {number}. Confira a foto acima antes de decidir.', display_name=gallery.display_name(best[1]),
              number=number(best[0]))
            if best else t('Não se parece com ninguém da galeria. Confira a foto acima antes de decidir.'))
    return {
        'text': text, 'options': [*options, {'id': NEW_PERSON, 'name': t('Outra pessoa, ainda sem cadastro')}],
        'selected': best[1].id if best and not wanted else '' if likely else NEW_PERSON,
        'search': t('Buscar por nome ou ID') if len(likely) > SHOWN else '',
        'total': '' if len(found) <= SHOWN and not wanted else t('Nenhuma pessoa encontrada') if not found
        else t('Mostrando as {shown} mais parecidas de {n}', shown=SHOWN, n=len(found)) if len(found) > SHOWN else t('Encontradas: {n}', n=len(found)),
        'version': f'{gallery.index.stamp}/{len(hub.waiting_samples(visitor)[0])}',  # muda quando a prévia muda
        'new': {'id': NEW_PERSON, 'text': t('O visitante passa a ter este nome, com as amostras e a foto que já tem.'), 'button': t('Cadastrar com este nome')},
    }


def _advice(p: JoinPreview, name: str) -> str:
    if not p.entering + p.held:
        return t('Recomendado: não juntar. Nenhuma amostra acrescentaria algo ao cadastro.')
    if p.held >= p.entering:
        who = joined(t(' e '), p.resembles) if p.resembles else t('outra pessoa')
        return t('Atenção: a maioria das amostras parece ser de {who}. Confira a foto antes de decidir.', who=who)
    if not p.advised:
        return t('Atenção: o rosto é pouco parecido com o de {name} (semelhança {number}). Junte somente se tiver certeza pela foto.', name=name,
                 number=number(p.similarity))
    return t('Recomendado: juntar. As amostras combinam com o cadastro e ajudam a reconhecer a pessoa nas próximas vezes.')


def _compare(p: JoinPreview) -> dict:
    """Tabela do cadastro hoje e depois de juntar."""
    before, after = p.before.all_prototypes, p.after.all_prototypes
    rows = [[t('Total de amostras'), str(len(before)), str(len(after))]]
    for grouped in (sides_count, rooms_text):
        now, then = grouped(before), grouped(after)
        rows += [[capital(k), str(now.get(k, 0)), str(then.get(k, 0))] for k in dict.fromkeys([*now, *then])]
    if p.before.night_prototypes or p.after.night_prototypes:
        rows.append([t('Luminosidade baixa'), str(len(p.before.night_prototypes)), str(len(p.after.night_prototypes))])
    rows.append([t('Qualidade média'), *map(number, p.quality)])
    return {'head': [t('Cadastro'), t('Hoje'), t('Depois')], 'rows': rows}


def consequences(p: JoinPreview, name: str) -> dict:
    """O que acontece em cada decisão, para o visitante e a pessoa escolhida."""
    lines = [t('Entram: {samples}.', samples=_samples(p.entering))]
    lines.append(t('Saem do cadastro atual: {samples}, por serem muito parecidas com outras de qualidade melhor ou mais recentes.', samples=_samples(p.leaving))
                 if p.leaving else t('Nenhuma amostra atual sai.'))
    if p.unused:
        lines.append(t('Não são aproveitadas: {samples}, por serem repetidas.', samples=_samples(p.unused)))
    if p.held:
        lines.append(t('Ficam suspensas, fora do reconhecimento: {samples}, por parecerem de outra pessoa.', samples=_samples(p.held)))
    lines.append(t('A foto passa a ser a do visitante, que tem nota melhor.') if p.photo else t('A foto atual é mantida.'))
    return {
        'advice': _advice(p, name), 'warn': not p.advised, 'lines': lines, 'table': _compare(p),
        'buttons': [
            {'keep': True, 'main': p.advised, 'label': t('Juntar ao cadastro de {name}', name=name),
             'text': t('As amostras passam para o cadastro, como na tabela, e o visitante sai da lista.')},
            {'keep': False, 'main': False, 'label': t('Não juntar e apagar o visitante'),
             'text': t('O cadastro de {name} não muda. O visitante é apagado, com as amostras e a foto, e poderá aparecer de novo.', name=name)},
        ],
    }
