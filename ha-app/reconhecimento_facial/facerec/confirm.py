"""Pessoa confirmada: um reconhecimento mais rigoroso que o da presença.

A presença quer não perder quem está no ambiente: aceita um quadro só, rosto de lado e nome herdado. Aqui é
o contrário: na dúvida, não confirma. Só vale rosto reconhecido na própria imagem (nunca a média da
trilha nem o nome herdado), em vários quadros seguidos, de frente, com semelhança maior e sinais de
rosto de verdade. Cada confirmação sai uma vez por visita.

A pessoa continua confirmada enquanto for reconhecida no ambiente, e por até REARM s depois. Uma foto ou tela
no lugar dela derruba a confirmação. Ser reconhecida não basta para sempre: sem uma prova de vida aprovada há
PROOF_VALIDITY s (de lado, longe, no infravermelho ou com uma imagem nessas condições), a confirmação também cai.

Diz quem é a pessoa, não o que ela pode fazer: isso é de quem usa. No App do HA, opção `confirm_people`.
A prova de vida barrou uma foto no celular e um vídeo no celular (27/12/2026), mas papel e pouca luz não foram testados.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import numpy as np

from .i18n import t
from .config import Settings
from .gallery import Gallery, Identity, Match
from .liveness import ATTACK, REAL, TOO_CLOSE, Liveness
from .log import error_text, log, note
from .refusal_log import RefusalLog
from .vision.quality import QualityModels, face_side

FRAMES = 5  # quadros aprovados seguidos
MIN_TIME = 1.0  # s entre o primeiro e o último deles
MAX_GAP = 1.0  # s sem quadro aprovado até a sequência recomeçar
REARM = 10.0  # s fora de vista até a confirmação cair (e a mesma pessoa poder ser confirmada de novo)
PROOF_VALIDITY = 30.0  # s que a confirmação dura sem outra prova de vida aprovada
FACE_SIDE = 60  # px: menor que isso, ângulo, idade e prova de vida não são confiáveis
MAX_YAW, MAX_PITCH = 20.0, 25.0  # graus em relação à câmera
MAX_WAITING = 20  # confirmações esperando a saída ler


@dataclass
class Confirmation:
    identity_id: str
    name: str
    room: str
    at: float  # hora do último quadro: quem usa deve recusar uma confirmação antiga
    sim: float  # a menor semelhança dos quadros
    live: float  # a menor probabilidade de rosto de verdade
    child: bool = False  # parece ter menos de 10 anos (só com `confirm_age`): o modelo confunde mais


@dataclass
class _Sequence:
    identity_id: str
    start: float
    last: float
    image: np.ndarray
    emb: np.ndarray
    frames: int = 1
    sim: float = 1.0
    live: float = 1.0


@dataclass
class _Visit:
    confirmation: Confirmation
    seen: float  # última vez reconhecida (ou acompanhada)
    proved: float  # última prova de vida aprovada
    emb: np.ndarray  # o rosto dessa prova: a mesma imagem de novo não é outra prova

    def in_view(self, now: float) -> bool:
        return now - self.seen < REARM

    def valid(self, now: float) -> bool:
        return self.in_view(now) and now - self.proved < PROOF_VALIDITY


class Confirmer:
    """As sequências em andamento de uma câmera."""

    def __init__(self, settings: Settings, gallery: Gallery, quality: QualityModels, liveness: Liveness, room: str,
                 slug: str = '') -> None:
        self.settings, self.gallery, self.quality, self.liveness, self.room = settings, gallery, quality, liveness, room
        self.enabled = True  # desliga só esta câmera (`confirm_people` desliga todas)
        self.refused: Counter = Counter()  # por que os quadros não serviram (log de minuto)
        self._refusals = RefusalLog(quality, liveness, room, slug)
        self._sequences: dict[int, _Sequence] = {}  # número da trilha -> sequência
        self._confirmed: dict[str, _Visit] = {}  # ID já confirmado nesta visita
        self.last: Confirmation | None = None  # a mais recente, mesmo depois de a pessoa sair
        self._waiting: list[Confirmation] = []

    def take(self) -> list[Confirmation]:
        waiting, self._waiting = self._waiting, []
        return waiting

    def current(self, now: float) -> list[Confirmation]:
        """Quem está confirmado agora, na ordem em que foi confirmado."""
        return [v.confirmation for v in self._confirmed.values() if v.valid(now)]

    @property
    def active(self) -> bool:
        return self.settings.confirm_people and self.enabled

    def turn(self, on: bool) -> None:
        """Liga ou desliga nesta câmera; ao desligar, ninguém continua confirmado."""
        if self.enabled and not on:
            self.reset()
        self.enabled = on

    def reset(self) -> None:
        """Câmera desligada ou relógio que voltou: nada em andamento continua valendo."""
        self._sequences, self._confirmed, self._waiting = {}, {}, []

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: nada dele continua confirmado nem em andamento."""
        self._sequences = {t: s for t, s in self._sequences.items() if s.identity_id != identity_id}
        self._confirmed.pop(identity_id, None)
        self._waiting = [c for c in self._waiting if c.identity_id != identity_id]
        if self.last is not None and self.last.identity_id == identity_id:
            self.last = None

    def running(self, now: float, track_id: int | None = None) -> bool:
        """Há sequência em andamento (nesta trilha): reconhecer em toda imagem, sem só acompanhar."""
        return any(now - s.last <= MAX_GAP for t, s in self._sequences.items() if track_id in (None, t))

    def saw(self, identity: Identity, now: float) -> None:
        """A pessoa continua à vista: ainda é a mesma visita."""
        self._drop_expired(now)
        visit = self._confirmed.get(identity.id)
        if visit is not None:
            visit.seen = now

    def check(self, frame: np.ndarray, face, emb: np.ndarray, track_id: int, now: float, *, reliable: bool,
              synced: bool, infrared: bool) -> None:
        """Um quadro com o rosto reconhecido na hora. Um quadro reprovado recomeça a sequência."""
        if not self.active:
            return
        self._forget_expired(now)
        match = self.gallery.evaluate(emb)  # só este quadro: a média traria quadros de quem estava antes
        identity = match.identity
        if identity is not None and identity.id in self._confirmed:
            self._still_real(frame, face, emb, match, now, reliable and synced and not infrared)
            return
        sequence = self._sequences.get(track_id)
        if sequence is not None and (frame is sequence.image or np.array_equal(emb, sequence.emb)):
            return  # a mesma imagem de novo (vídeo congelado, ou o principal mais lento): não conta
        try:
            reason, live = self._refusal(frame, face, match, reliable, synced, infrared)
            if identity is None or reason:
                self.refused[reason] += 1
                self._sequences.pop(track_id, None)
                if reason != 'sem_nome':  # visitante ainda sem nome: nunca seria confirmado
                    self._refusals.write(frame, face, reason, match.sim, now,
                                         live if reason == 'prova_de_vida' else None)
                return
            if sequence is None or sequence.identity_id != identity.id:
                sequence = self._sequences[track_id] = _Sequence(identity.id, now, now, frame, emb, frames=0)
            sequence.frames += 1
            sequence.last, sequence.image, sequence.emb = now, frame, emb
            sequence.sim, sequence.live = min(sequence.sim, match.sim), min(sequence.live, live)
            if sequence.frames >= FRAMES and now - sequence.start >= MIN_TIME:
                self._confirm(sequence, identity, now,
                              self.settings.confirm_age and self.quality.is_child(frame, face))
                del self._sequences[track_id]
        except Exception as e:  # noqa: BLE001 - sem os modelos, ninguém é confirmado, mas a presença segue
            self._sequences.pop(track_id, None)
            self.refused['erro'] += 1
            if (text := error_text(t('pessoa confirmada {room}', room=self.room), e)) is not None:
                log(text)

    def _forget_expired(self, now: float) -> None:
        """Sequência parada recomeça; confirmação vencida não conta: quem voltou começa uma visita nova."""
        self._sequences = {t: s for t, s in self._sequences.items() if now - s.last <= MAX_GAP}
        self._drop_expired(now)

    def _drop_expired(self, now: float) -> None:
        """Tira a confirmação de quem saiu de vista ou está à vista sem prova de vida recente."""
        for visit in [v for v in self._confirmed.values() if not v.valid(now)]:
            del self._confirmed[visit.confirmation.identity_id]
            if visit.in_view(now):
                self.refused['prova_vencida'] += 1
                note(f'[{self.room}] {visit.confirmation.name} não está mais confirmado(a): '
                     f'{PROOF_VALIDITY:.0f} s sem outra prova de vida')

    def _still_real(self, frame, face, emb: np.ndarray, match: Match, now: float, usable: bool) -> None:
        """Já confirmada: uma prova de vida aprovada renova a confirmação; uma foto ou tela a derruba na hora."""
        if not usable or face_side(face) < FACE_SIDE:
            return  # a prova de vida não vale neste quadro
        try:
            proof = self.liveness.check(frame, face, infrared=False)  # `usable` já exclui o infravermelho
        except Exception as e:  # noqa: BLE001 - a confirmação segue até a última prova vencer
            if (text := error_text(t('pessoa confirmada {room}', room=self.room), e)) is not None:
                log(text)
            return
        identity = match.identity
        if identity is None or proof.result not in (REAL, ATTACK):
            return
        visit = self._confirmed[identity.id]
        if proof.result == REAL:
            if not np.array_equal(emb, visit.emb):
                visit.proved, visit.emb = now, emb
        else:
            del self._confirmed[identity.id]
            self.refused['prova_de_vida'] += 1
            note(f'[{self.room}] {self.gallery.display_name(identity)} não está mais confirmado(a): foto ou tela')
            self._refusals.write(frame, face, 'prova_de_vida', match.sim, now, proof.score)

    def _refusal(self, frame, face, match: Match, reliable: bool, synced: bool,
                 infrared: bool) -> tuple[str, float]:
        """Por que este quadro não serve ('' se serve) e a prova de vida. Do teste mais barato ao mais caro."""
        s = self.settings
        if match.identity is None or not self.gallery.has_name(match.identity):
            return 'sem_nome', 0.0
        if match.sim < s.confirm_threshold:
            return 'semelhança', 0.0
        if match.runner_up is not None and match.margin < s.margin:
            return 'margem', 0.0
        if not synced:
            return 'sem_sincronia', 0.0
        if infrared:  # idade e prova de vida foram treinadas com imagem colorida
            return 'infravermelho', 0.0
        if face_side(face) < FACE_SIDE:
            return 'rosto_pequeno', 0.0
        if not reliable:
            return 'rosto_ruim', 0.0
        if self.liveness.obstacle(frame, face, infrared) == TOO_CLOSE:
            return 'perto_demais', 0.0
        pitch, yaw = self.quality.angles(frame, face)
        if abs(yaw) > MAX_YAW or abs(pitch) > MAX_PITCH:
            return 'ângulo', 0.0
        if not self.quality.learn_check(frame, face, s.learn_min_quality)[0]:
            return 'qualidade', 0.0
        proof = self.liveness.check(frame, face, infrared)
        if proof.score is None:
            return 'sem_prova_de_vida', 0.0
        return ('' if proof.result == REAL else 'prova_de_vida'), proof.score

    def _confirm(self, sequence: _Sequence, identity: Identity, now: float, child: bool) -> None:
        name = self.gallery.display_name(identity)
        found = self.last = Confirmation(identity.id, name, self.room, now, sequence.sim, sequence.live, child)
        self._confirmed[identity.id] = _Visit(found, now, now, sequence.emb)
        self._waiting = (self._waiting + [found])[-MAX_WAITING:]
        note(f'[{self.room}] Pessoa confirmada: {name} ({sequence.frames} quadros, semelhança mínima '
            f'{sequence.sim:.2f}, rosto de verdade {sequence.live:.0%}{", parece criança" if child else ""})')
