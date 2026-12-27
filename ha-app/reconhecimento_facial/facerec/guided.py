"""Cadastro guiado: junta amostras de um ID já cadastrado por alguns segundos, a pedido.

Serve para completar um cadastro fraco (ex.: feito por outra câmera) sem depender da oferta de
pessoa nova: a pessoa fica na frente da câmera e o App guarda os rostos bons dela no ID escolhido.

Cuidados para não guardar o rosto de outra pessoa:
- só a câmera escolhida (outra pessoa sozinha em outro cômodo não entra);
- só quadros com UM rosto na imagem;
- o primeiro rosto bom define a trilha; rostos de outras trilhas são ignorados, menos os
  reconhecidos como a própria pessoa (o App já tem certeza de que é ela);
- se a trilha some (a câmera gira, a pessoa vira o rosto ou sai do quadro), o próximo rosto bom
  sozinho na imagem vira a trilha, como no começo;
- rosto reconhecido como outra pessoa cadastrada é ignorado;
- no fim, só ficam as amostras parecidas entre si (descarta as que destoam da média).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from .gallery import MAX_PROTOTYPES, VARIED_PER_CAPTURE, Gallery, Identity, normalize
from .log import log

TRACK_GONE = 3.0  # s sem ver a trilha da pessoa: ela se perdeu e o próximo rosto bom vira a trilha
DURATION = 30.0  # s juntando amostras (padrão; o usuário pode mudar entre MIN_DURATION e MAX_DURATION)
MIN_DURATION, MAX_DURATION = 10.0, 180.0
SAMPLES_PER_SECOND = 40 / 30  # teto de amostras: 40 em 30 s, proporcional ao tempo escolhido
MIN_SAMPLES = 4  # menos que isso no fim: não guarda nada
MIN_GROUP = 2  # rostos mínimos de uma luz (normal ou pouca) para guardar amostra dessa luz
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
    where: str | None = None  # "na Sala": câmera escolhida (None: a primeira que achar o rosto)
    nights: list = field(default_factory=list)  # cada amostra foi vista com pouca luz? (junto de samples)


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
        """`where`: só a câmera desse cômodo ("na Sala"); None aceita a primeira que achar o rosto."""
        name, duration = self.gallery.display_name(identity), self.duration
        self.capture = GuidedCapture(identity, name, now + duration, duration, where=where)
        place = f' {where}' if where else ''
        log(f'Cadastro guiado de {name} ({identity.id}){place}: juntando amostras por {duration:.0f} s')
        self.status = (f'Juntando amostras de {name}{place} por {duration:.0f} s: peça para a pessoa ficar sozinha '
                       'na frente da câmera, olhando para ela')
        return self.status

    def cancel(self) -> str:
        """Botão Cancelar e descartar: para na hora e joga fora o que foi juntado."""
        c, self.capture = self.capture, None
        if c is None:
            return 'Nenhum Juntar amostras em andamento'
        log(f'Cadastro guiado de {c.name} cancelado: {len(c.samples)} rostos descartados')
        self.status = f'{c.name}: cancelado, {len(c.samples)} rostos descartados, nada guardado'
        return self.status

    def stop(self) -> str:
        """Botão Parar e guardar: termina antes do tempo e guarda o que já foi juntado."""
        c = self.capture
        if c is None:
            return 'Nenhum Juntar amostras em andamento'
        log(f'Cadastro guiado de {c.name} parado antes do tempo')
        self.status = self._finish(c)
        return self.status

    @staticmethod
    def max_samples(c: GuidedCapture) -> int:
        return max(MIN_SAMPLES, round(SAMPLES_PER_SECOND * c.duration))

    def offer(self, track, emb: np.ndarray, reliable: bool, faces_in_frame: int, recognized_as: str | None,
              where: str, night: bool = False, now: float = 0.0) -> bool:
        """Um rosto do quadro; devolve True se ele é da pessoa sendo cadastrada."""
        c = self.capture
        if c is None or faces_in_frame != 1 or (c.where is not None and where != c.where):
            return False
        if recognized_as is not None and recognized_as != c.name:
            return False  # é outra pessoa cadastrada
        own = recognized_as == c.name  # reconhecida como a própria pessoa: vale de qualquer trilha
        if not own and track.id != c.track_id:
            lost = c.track_id is not None and now - c.track_seen > TRACK_GONE
            if c.track_id is not None and not lost:
                return False  # outra trilha enquanto a da pessoa continua à vista
            if not reliable:
                return False
            if c.track_id is None:
                log(f'Cadastro guiado de {c.name}: rosto encontrado {where}')
            else:
                log(f'Cadastro guiado de {c.name}: trilha perdida, seguindo o rosto que apareceu {where}')
            c.track_id = track.id
        if c.where is None:
            c.where = where
        if track.id == c.track_id or own:
            c.track_id, c.track_seen = track.id, now
        if reliable and len(c.samples) < self.max_samples(c):
            c.samples.append(emb)
            c.nights.append(bool(night))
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
        if now < c.until and len(c.samples) < self.max_samples(c):
            # o tempo que falta fica no sensor próprio (remaining): aqui só muda quando junta rosto
            msg = (f'Juntando amostras de {c.name}: {len(c.samples)} rostos bons até agora. No fim, entram '
                   f'até {VARIED_PER_CAPTURE} amostras variadas (as quase iguais ficam de fora)')
        else:
            msg = self._finish(c)
        if msg == self.status:
            return None
        self.status = msg
        return msg

    def _finish(self, c: GuidedCapture) -> str:
        self.capture = None
        if len(c.samples) < MIN_SAMPLES:
            log(f'Cadastro guiado de {c.name}: só {len(c.samples)} rostos bons, nada guardado')
            return (f'{c.name}: só {len(c.samples)} rostos bons em {c.duration:.0f} s (mínimo {MIN_SAMPLES}), nada '
                    'guardado. Tente de novo com a pessoa de frente, perto da câmera e com luz')
        mean = normalize(np.mean(c.samples, axis=0))
        good = [e for e in c.samples if float(e @ mean) >= SIM_SAME_PERSON]
        if len(good) < MIN_SAMPLES:
            log(f'Cadastro guiado de {c.name}: amostras muito diferentes entre si, nada guardado')
            return f'{c.name}: as amostras ficaram muito diferentes entre si (outra pessoa junto?), nada guardado'
        before = c.identity.samples_text()
        head = f'{c.name}: {len(c.samples)} rostos bons'
        if len(good) < len(c.samples):
            head += f' → {len(good)} parecidos entre si (os outros destoavam)'
        parts = []
        for night in (False, True):  # cada rosto vai para a gaveta da luz em que foi visto
            group = [e for e, n in zip(c.samples, c.nights) if n == night and float(e @ mean) >= SIM_SAME_PERSON]
            if group:
                parts.append(self._store(c.identity, group, night))
        total = c.identity.samples_text()
        log(f'Cadastro guiado: {head}. ' + ' '.join(parts) + f' ({before} -> {total})')
        return f'{head}. ' + ' '.join(parts) + f' Agora: {total}. Pronto'

    def _store(self, identity: Identity, group: list, night: bool) -> str:
        """Guarda os rostos de uma luz; devolve o que aconteceu com eles, etapa por etapa."""
        light = 'pouca luz' if night else 'luz normal'
        if len(group) < MIN_GROUP:
            return f'{light.capitalize()}: só {len(group)} {"rosto" if len(group) == 1 else "rostos"}, poucos para guardar.'
        kept = identity.night_prototypes if night else identity.prototypes
        count_before = len(kept)
        varied = len(self.gallery.select_prototypes(group))
        added = self.gallery.add_samples(identity, group, night)
        blocked = len(self.gallery.blocked)
        kept = identity.night_prototypes if night else identity.prototypes
        replaced = count_before + added - len(kept)  # saíram para caber no limite
        steps = [f'{len(group)} {"rosto" if len(group) == 1 else "rostos"}',
                 f"{varied} {'variado' if varied == 1 else 'variados'} (os outros eram quase iguais)"]
        if blocked:
            steps.append(f"{blocked} {'suspensa' if blocked == 1 else 'suspensas'}: parecem {self.gallery.blocked[0].resembles}")
        varied -= blocked
        if added < varied:
            steps.append(f"{added} {'novo' if added == 1 else 'novos'} ({varied - added} já "
                         f"{'existia' if varied - added == 1 else 'existiam'})")
        text = f'{light.capitalize()}: ' + ' → '.join(steps) + f": +{added} {'amostra' if added == 1 else 'amostras'}"
        if replaced:
            text += f', no lugar de {replaced} antigas parecidas (limite de {MAX_PROTOTYPES})'
        return text + '.'
