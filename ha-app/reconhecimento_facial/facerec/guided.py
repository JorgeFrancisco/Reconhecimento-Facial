"""Cadastro guiado: junta amostras de um ID já cadastrado por alguns segundos, a pedido.

Serve para completar um cadastro fraco (ex.: feito por outra câmera) sem depender da oferta de
pessoa nova: a pessoa fica na frente da câmera e o App guarda os rostos bons dela no ID escolhido.

Cuidados para não guardar o rosto de outra pessoa:
- só a câmera escolhida (outra pessoa sozinha em outro ambiente não entra);
- só quadros com UM rosto na imagem;
- o primeiro rosto bom define a trilha; rostos de outras trilhas são ignorados, menos os
  reconhecidos como a própria pessoa (o App já tem certeza de que é ela);
- se a trilha some (a câmera gira, a pessoa vira o rosto ou sai do quadro), o próximo rosto bom
  sozinho na imagem vira a trilha, como no começo;
- rosto virado para o lado só entra na trilha da pessoa, que começa sempre com um rosto de frente, ou
  se o App já a reconheceu;
- rosto reconhecido como outra pessoa cadastrada é ignorado;
- no fim, só ficam as amostras parecidas entre si (descarta as que destoam da média).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from .gallery import VARIED_PER_CAPTURE, Gallery, Identity, normalize
from .gallery.sample import SAMPLE_FORMAT, format_of, info_of, sides_text
from .log import note

TRACK_GONE = 3.0  # s sem ver a trilha da pessoa: ela se perdeu e o próximo rosto bom vira a trilha
DURATION = 30.0  # s juntando amostras (padrão; o usuário pode mudar entre MIN_DURATION e MAX_DURATION)
MIN_DURATION, MAX_DURATION = 10.0, 360.0
SAMPLES_PER_SECOND = 40 / 30  # teto de amostras: 40 em 30 s, proporcional ao tempo escolhido
MIN_SAMPLES = 4  # menos que isso no fim: não guarda nada
MIN_GROUP = 2  # rostos mínimos de uma luz (normal ou pouca) para guardar amostra dessa luz
# Nota mínima (eDifFIQA) para quem já tem ENOUGH_SAMPLES amostras naquela luz: em 48 mil rostos de fotos, abaixo de
# 0,10 mais de 70% não reconhecem quase nenhum outro rosto da pessoa; de 0,10 a 0,35 ainda ajudam nos rostos fracos.
# Quem tem poucas aceita qualquer nota: uma amostra fraca é melhor que nenhuma.
MIN_QUALITY = 0.10
ENOUGH_SAMPLES = 15
# por que um rosto visto não serviu (texto do resultado)
UNCLEAR, CROWD, SOMEONE_ELSE = 'pequenos ou incertos', 'com mais de um rosto na imagem', 'de outra pessoa cadastrada'
TOO_TURNED, POOR_SIDE, FRONT_FIRST = ('virados demais para o lado', 'de lado e sem qualidade (borrados ou escuros)',
                                      'de lado antes do primeiro rosto de frente')
# Rosto virado também serve de amostra, até este ângulo e com esta nota (eDifFIQA). Medido em 44 mil rostos de fotos
# (29/12/2026): com amostras de lado, os rostos a 30-60 graus reconhecidos foram de 32-68% para 47-77%, sem troca entre
# as duas pessoas cadastradas e com 0,01% dos outros recebendo o nome de uma delas (antes, 0,00%)
SIDE_LIMIT, SIDE_MIN_QUALITY = 60.0, 0.35
SIM_SAME_PERSON = 0.35  # amostra menos parecida que isso com a média destoa (não entra)


@dataclass
class GuidedCapture:
    identity: Identity
    name: str
    until: float
    duration: float = DURATION
    samples: list = field(default_factory=list)
    track_id: int | None = None  # trilha da pessoa (a primeira com rosto bom)
    track_seen: float = 0.0  # última vez que a trilha da pessoa apareceu
    where: str | None = None  # "no ambiente Sala": câmera escolhida (None: a primeira que achar o rosto)
    nights: list = field(default_factory=list)  # cada amostra foi vista com pouca luz? (junto de samples)
    elapsed: float = 0.0  # s desde o começo, até a última conferência
    refused: Counter[str] = field(default_factory=Counter)  # rostos vistos que não serviram, por motivo


class Guided:
    def __init__(self, gallery: Gallery) -> None:
        self.gallery = gallery
        self.capture: GuidedCapture | None = None
        self.status = ''  # mensagem para o usuário ('' = nada novo)
        self.duration = DURATION  # s de cada cadastro guiado (vale para o próximo)

    def set_duration(self, seconds: float) -> None:
        self.duration = min(max(float(seconds), MIN_DURATION), MAX_DURATION)

    @property
    def active(self) -> bool:
        return self.capture is not None

    def start(self, identity: Identity, now: float, where: str | None = None) -> str:
        """`where`: só a câmera desse ambiente ("no ambiente Sala"); None aceita a primeira que achar o rosto."""
        name, duration = self.gallery.display_name(identity), self.duration
        self.capture = GuidedCapture(identity, name, now + duration, duration, where=where)
        place = f' {where}' if where else ''
        note(f'Cadastro guiado de {name} ({identity.id}){place}: juntando amostras por {duration:.0f} s')
        self.status = (f'Juntando amostras de {name}{place} por {duration:.0f} s: peça para a pessoa ficar sozinha '
                       'na frente da câmera, olhando para ela')
        return self.status

    def cancel(self) -> str:
        """Botão Cancelar e descartar: para na hora e joga fora o que foi juntado."""
        c, self.capture = self.capture, None
        if c is None:
            return 'Nenhum Juntar amostras em andamento'
        note(f'Cadastro guiado de {c.name} cancelado: {len(c.samples)} rostos descartados')
        self.status = f'{c.name}: cancelado, {len(c.samples)} rostos descartados, nada guardado'
        return self.status

    def stop(self) -> str:
        """Botão Parar e guardar: termina antes do tempo e guarda o que já foi juntado."""
        c = self.capture
        if c is None:
            return 'Nenhum Juntar amostras em andamento'
        note(f'Cadastro guiado de {c.name} parado antes do tempo')
        self.status = self._finish(c)
        return self.status

    @staticmethod
    def max_samples(c: GuidedCapture) -> int:
        return max(MIN_SAMPLES, round(SAMPLES_PER_SECOND * c.duration))

    def offer(self, track, emb: np.ndarray, reliable: bool, faces_in_frame: int, recognized_as: str | None,
              where: str, night: bool = False, now: float = 0.0, flaw: str | None = UNCLEAR) -> bool:
        """Um rosto do quadro; devolve True se ele é da pessoa sendo cadastrada.

        `flaw`: por que um rosto que não é bom (`reliable` falso) não serve de amostra. None: está de lado,
        mas com qualidade, e serve; só não pode ser o primeiro da trilha.
        """
        c = self.capture
        if c is None or (c.where is not None and where != c.where):
            return False
        if faces_in_frame != 1:
            c.refused[CROWD] += 1
            return False
        if recognized_as is not None and recognized_as != c.name:
            c.refused[SOMEONE_ELSE] += 1
            return False
        own = recognized_as == c.name  # reconhecida como a própria pessoa: vale de qualquer trilha
        if not own and track.id != c.track_id and not self._follow(c, track, reliable, flaw, where, now):
            return False
        if c.where is None:
            c.where = where
        if track.id == c.track_id or own:
            c.track_id, c.track_seen = track.id, now
        if not reliable and flaw is not None:
            c.refused[flaw] += 1
        elif len(c.samples) < self.max_samples(c):
            c.samples.append(emb)
            c.nights.append(bool(night))
        return True

    @staticmethod
    def _follow(c: GuidedCapture, track, reliable: bool, flaw: str | None, where: str, now: float) -> bool:
        """Outra trilha: vira a da pessoa se ainda não há uma, ou se ela se perdeu, e só com um rosto de frente."""
        if c.track_id is not None and now - c.track_seen <= TRACK_GONE:
            return False  # a da pessoa continua à vista
        if not reliable:
            c.refused[flaw or FRONT_FIRST] += 1
            return False
        if c.track_id is None:
            note(f'Cadastro guiado de {c.name}: rosto encontrado {where}')
        else:
            note(f'Cadastro guiado de {c.name}: trilha perdida, seguindo o rosto que apareceu {where}')
        c.track_id = track.id
        return True

    def remaining(self, now: float) -> str:
        """Tempo que falta, de segundo em segundo ('43 s'), ou '—' sem Juntar amostras."""
        c = self.capture
        return f'{max(int(c.until - now + 0.999), 0)} s' if c is not None else '—'

    def tick(self, now: float) -> str | None:
        """Atualiza o status; no fim do tempo, guarda as amostras. Devolve a mensagem nova, se houver."""
        c = self.capture
        if c is None:
            return None
        c.elapsed = min(max(c.duration - (c.until - now), 0.0), c.duration)
        if now < c.until and len(c.samples) < self.max_samples(c):
            # o tempo que falta fica no sensor próprio (remaining): aqui só muda quando junta rosto
            msg = (f'Juntando amostras de {c.name}: {len(c.samples)} rostos bons até agora. No fim, entram '
                   f'até {VARIED_PER_CAPTURE} amostras variadas de cada ângulo (as quase iguais ficam de fora)')
        else:
            msg = self._finish(c)
        if msg == self.status:
            return None
        self.status = msg
        return msg

    def _finish(self, c: GuidedCapture) -> str:
        self.capture = None
        head = f'{c.name}: {_count(len(c.samples), "rosto bom", "rostos bons")} em {c.elapsed:.0f} s'
        seen = _refused_text(c)
        if len(c.samples) < MIN_SAMPLES:
            note(f'Cadastro guiado: {head}, nada guardado. {seen}')
            return (f'{head} (mínimo {MIN_SAMPLES}), nada guardado. {seen} Tente novamente com a pessoa de frente, '
                    'perto da câmera e com luz')
        mean = normalize(np.mean(c.samples, axis=0))
        same = [float(e @ mean) >= SIM_SAME_PERSON for e in c.samples]
        if sum(same) < MIN_SAMPLES:
            note(f'Cadastro guiado de {c.name}: amostras muito diferentes entre si, nada guardado')
            return f'{c.name}: as amostras ficaram muito diferentes entre si (possivelmente havia outra pessoa na imagem), nada guardado'
        before = c.identity.samples_text()
        parts = []
        for night in (False, True):  # cada rosto vai para a gaveta da luz em que foi visto
            group = [e for e, n, ok in zip(c.samples, c.nights, same, strict=True) if ok and n == night]
            if group:
                parts.append(self._store(c.identity, group, night))
        if odd := len(same) - sum(same):
            parts.append(f'{_count(odd, "rosto destoava", "rostos destoavam")} dos outros e não {"entrou" if odd == 1 else "entraram"}.')
        total = c.identity.samples_text()
        note(f'Cadastro guiado: {head}. ' + ' '.join(parts) + f' {seen} ({before} -> {total})')
        return f'{head}. ' + ' '.join(parts) + f' Agora: {total}. {seen}'

    def _store(self, identity: Identity, group: list, night: bool) -> str:
        """Guarda os rostos de uma luz; devolve quantas amostras foram aceitas, trocadas e recusadas."""
        light = 'Luminosidade baixa' if night else 'Luminosidade normal'
        if len(group) < MIN_GROUP:
            return f'{light}: só {_count(len(group), "rosto", "rostos")}, poucos para guardar.'
        before = identity.night_prototypes if night else identity.prototypes
        seen = len(group)
        if len(before) >= ENOUGH_SAMPLES:
            group = [e for e in group if not _too_weak(e)]
        weak = seen - len(group)
        low = f'{weak} com nota abaixo de {MIN_QUALITY:.2f}'.replace('.', ',')
        if len(group) < MIN_GROUP:
            left = f'; {_count(len(group), "rosto restante", "rostos restantes")}, pouco para guardar' if group else ''
            return f'{light}: nada guardado; recusadas: {low}{left}.'
        added = self.gallery.add_samples(identity, group, night)
        kept = identity.night_prototypes if night else identity.prototypes
        old = {id(e) for e in before}
        new = [e for e in kept if id(e) not in old]
        replaced = len(before) + added - len(kept)
        blocked, outranked = self.gallery.blocked, self.gallery.outranked
        repeated = len(group) + 1 - added - len(blocked) - outranked  # + 1: a média dos rostos também é candidata
        text = f'{light}: {_count(added, "amostra aceita", "amostras aceitas")}'
        if new:
            text += f' ({sides_text(new)})'
        if replaced:
            text += _replaced_text(replaced, [e for e in before if not any(e is k for k in kept)])
        refused = ([low] if weak else []) + _refusals(repeated, outranked, blocked)
        return text + (f'; recusadas: {", ".join(refused)}' if refused else '') + '.'


def _replaced_text(replaced: int, gone: list) -> str:
    """Quantas entraram no lugar de outras (`gone`: as que saíram)."""
    old_format = sum(format_of(e) < SAMPLE_FORMAT for e in gone)
    text = f', {replaced} no lugar de {"uma pior ou repetida" if replaced == 1 else "piores ou repetidas"}'
    return text + (f' ({old_format} de formato antigo)' if old_format else '')


def _refusals(repeated: int, outranked: int, blocked: list) -> list[str]:
    """Quantas amostras a galeria recusou, por motivo."""
    return [f'{n} {why}' for n, why in (
        (repeated, 'quase igual a outra' if repeated == 1 else 'quase iguais a outras'),
        (outranked, 'pior que as atuais' if outranked == 1 else 'piores que as atuais'),
        (len(blocked), f'{"suspensa" if len(blocked) == 1 else "suspensas"} por parecer {blocked[0].resembles}' if blocked else ''),
    ) if n]


def side_flaw(sample: np.ndarray) -> str | None:
    """Por que um rosto de lado, já medido, não serve de amostra (None: serve)."""
    info = info_of(sample)
    if info is None or info.yaw is None or info.quality is None:
        return UNCLEAR
    if abs(info.yaw) > SIDE_LIMIT:
        return TOO_TURNED
    return POOR_SIDE if info.quality < SIDE_MIN_QUALITY else None


def _too_weak(sample: np.ndarray) -> bool:
    info = info_of(sample)
    return info is not None and info.quality is not None and info.quality < MIN_QUALITY


def _count(n: int, one: str, many: str) -> str:
    return f'{n} {one if n == 1 else many}'


def _refused_text(c: GuidedCapture) -> str:
    """Os rostos vistos que não serviram, com o motivo."""
    if not c.refused:
        return 'Nenhum rosto descartado.' if c.samples else 'Nenhum rosto apareceu na câmera.'
    return 'Rostos descartados: ' + ', '.join(f'{n} {why}' for why, n in c.refused.most_common()) + '.'
