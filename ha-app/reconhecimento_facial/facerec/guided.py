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

from .gallery import Gallery, Identity, normalize
from .log import log

TRACK_GONE = 3.0  # s sem ver a trilha da pessoa: ela se perdeu e o próximo rosto bom vira a trilha
DURATION = 30.0  # s juntando amostras (padrão; o usuário pode mudar entre MIN_DURATION e MAX_DURATION)
MIN_DURATION, MAX_DURATION = 10.0, 180.0
SAMPLES_PER_SECOND = 40 / 30  # teto de amostras: 40 em 30 s, proporcional ao tempo escolhido
MIN_SAMPLES = 4  # menos que isso no fim: não guarda nada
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
    night_samples: int = 0  # amostras vistas com pouca luz (escuro ou infravermelho)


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
        if self.capture is None:
            return 'Nenhum Juntar amostras em andamento'
        log(f'Cadastro guiado de {self.capture.name} parado antes do tempo')
        self.status = self._finish()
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
            c.night_samples += int(night)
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
            msg = f'Juntando amostras de {c.name}: {len(c.samples)} rostos bons até agora'
        else:
            msg = self._finish()
        if msg == self.status:
            return None
        self.status = msg
        return msg

    def _finish(self) -> str:
        c, self.capture = self.capture, None
        if len(c.samples) < MIN_SAMPLES:
            log(f'Cadastro guiado de {c.name}: só {len(c.samples)} rostos bons, nada guardado')
            return (f'{c.name}: só {len(c.samples)} rostos bons em {c.duration:.0f} s (mínimo {MIN_SAMPLES}), nada '
                    'guardado. Tente de novo com a pessoa de frente, perto da câmera e com luz')
        mean = normalize(np.mean(c.samples, axis=0))
        good = [e for e in c.samples if float(e @ mean) >= SIM_SAME_PERSON]
        if len(good) < MIN_SAMPLES:
            log(f'Cadastro guiado de {c.name}: amostras muito diferentes entre si, nada guardado')
            return f'{c.name}: as amostras ficaram muito diferentes entre si (outra pessoa junto?), nada guardado'
        night = c.night_samples * 2 > len(c.samples)  # a maioria vista com pouca luz
        before = c.identity.samples_text()
        added = self.gallery.add_samples(c.identity, good, night)
        total = c.identity.samples_text()
        light = 'com pouca luz' if night else 'com luz normal'
        log(f'Cadastro guiado de {c.name}: +{added} amostras {light} de {len(good)} rostos bons ({before} -> {total})')
        return f'{c.name}: +{added} amostras {light} ({total}). Pronto'
