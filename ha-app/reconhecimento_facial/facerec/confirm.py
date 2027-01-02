"""Pessoa confirmada: um reconhecimento mais rigoroso que o da presença.

A presença quer não perder quem está no ambiente: aceita um quadro só, rosto de lado e nome herdado. Aqui é
o contrário: na dúvida, não confirma. Só vale rosto reconhecido na própria imagem (nunca a média da
trilha nem o nome herdado), em vários quadros seguidos, de frente, com semelhança maior e sinais de
rosto de verdade. Cada confirmação sai uma vez por visita.

A pessoa continua confirmada enquanto for reconhecida no ambiente, e por até REARM s depois. Uma prova de vida
ruim (foto, tela ou inconclusiva) não derruba sozinha: abre uma suspeita, toda imagem passa a ser conferida, e SUSPECT_BAD ruins
derrubam, a menos que antes venham SUSPECT_GOOD aprovadas seguidas. Ser reconhecida não basta: só renova a confirmação
um quadro que serviria para confirmar (de frente, perto, com semelhança e prova de vida). Sem um deles por PROOF_VALIDITY s, ela também cai.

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
from .liveness import DOUBTFUL, REAL, TOO_CLOSE, Liveness
from .log import error_text, log, note
from .refusal_log import RefusalLog
from .vision.quality import QualityModels, face_side

FRAMES = 5  # quadros aprovados seguidos
MIN_TIME = 1.0  # s entre o primeiro e o último deles
MAX_GAP = 1.0  # s sem quadro aprovado até a sequência recomeçar
REARM = 5.0  # s fora de vista até a confirmação cair (e a mesma pessoa poder ser confirmada de novo)
PROOF_VALIDITY = 10.0  # s que a confirmação dura sem outro quadro que serviria para confirmar (de frente e com prova de vida)
# Uma nota ruim isolada acontece com gente de verdade (0% entre dois quadros de 99%, em 02/01/2027): ela só abre uma suspeita, e
# aí toda imagem é conferida, não uma a cada 2 s. Simulado com as notas de 96 sequências reais e 49 de telas: a confirmação de gente
# de verdade cai menos (12% -> 8% em 30 s) e a tela continua caindo em menos de 1 s na metade dos vídeos
SUSPECT_BAD = 3  # provas ruins que derrubam a confirmação
SUSPECT_GOOD = 2  # provas aprovadas seguidas que encerram a suspeita
ATTACK_SHOWN = 3.0  # s que a suspeita de foto fica na página, sem dar lugar ao motivo do quadro seguinte
RETRY = 0.5  # s entre as conferências de quem está de frente e espera a confirmação ou uma prova nova (as outras: `recheck_interval`)
FACE_SIDE = 60  # px: menor que isso, ângulo, idade e prova de vida não são confiáveis
# Graus em relação à câmera. Em 11.183 fotos públicas de frente, 91% têm até 15° na vertical; a partir de 20° a cabeça já está abaixada
MAX_YAW, MAX_PITCH = 20.0, 15.0
ATTACK_REASON, DOUBT_REASON = 'prova_de_vida', 'prova_inconclusiva'
# por que a pessoa reconhecida não está confirmada, para a página do App (os outros motivos não dizem nada a quem lê)
WHY = {
    ATTACK_REASON: t('possível foto ou tela'), DOUBT_REASON: t('prova de vida inconclusiva'), 'sem_prova_de_vida': t('prova de vida indisponível'),
    'infravermelho': t('infravermelho'), 'perto_demais': t('perto demais'), 'rosto_pequeno': t('longe da câmera'), 'rosto_ruim': t('rosto de lado ou pouco nítido'),
    'ângulo': t('rosto virado ou abaixado'), 'qualidade': t('imagem com pouca qualidade'), 'semelhança': t('semelhança baixa'),
    'prova_vencida': t('sem prova de vida recente'),
}
OUT_OF_VIEW = 1.5  # s sem ser reconhecida até a página contar o tempo (o mesmo do "Fora de vista")
RENEWING = 3.0  # s sem outra prova aprovada até a página contar: à vista e de frente, ela vem a cada 2 s, e a contagem só piscaria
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
    emb: np.ndarray  # o rosto da última prova: a mesma imagem de novo não é outra prova
    track_id: int = 0  # trilha da última prova
    checked: float = float('-inf')  # última prova ruim, ou aprovada durante a suspeita
    bad: int = 0  # provas ruins desde o começo da suspeita (0: nenhuma suspeita)
    attacks: int = 0  # quantas delas foram foto ou tela
    good: int = 0  # aprovadas seguidas durante a suspeita
    blocked: str = ''  # por que o último quadro não servia ('' se servia)

    def approved(self, now: float) -> None:
        """Renova a confirmação; durante uma suspeita, só depois de SUSPECT_GOOD seguidas."""
        if self.bad:
            self.good, self.checked = self.good + 1, now
            if self.good < SUSPECT_GOOD:
                return
        self.proved, self.bad, self.attacks, self.good = now, 0, 0, 0

    def suspect(self, attack: bool, now: float) -> bool:
        """Mais uma prova ruim. Devolve se a confirmação cai."""
        self.bad, self.attacks, self.good, self.checked = self.bad + 1, self.attacks + attack, 0, now
        return self.bad >= SUSPECT_BAD

    def in_view(self, now: float) -> bool:
        return now - self.seen < REARM

    def valid(self, now: float) -> bool:
        return self.in_view(now) and now - self.proved < PROOF_VALIDITY

    def ending(self, now: float) -> tuple[float, str] | None:
        """Segundos até a confirmação terminar e por quê, o que vier primeiro (None: está sendo renovada)."""
        gone, proof = now - self.seen, (self.proved + PROOF_VALIDITY - now, WHY.get(self.blocked) or t('sem nova prova de vida'))
        if gone < OUT_OF_VIEW:  # à vista, o tempo de quem saiu não corre
            return None if now - self.proved < RENEWING else proof
        return min((REARM - gone, t('fora de vista')), proof)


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
        self._why: dict[str, tuple[str, float]] = {}  # ID -> (por que não está confirmado, hora)
        self.last: Confirmation | None = None  # a mais recente, mesmo depois de a pessoa sair
        self._waiting: list[Confirmation] = []

    def take(self) -> list[Confirmation]:
        waiting, self._waiting = self._waiting, []
        return waiting

    def current(self, now: float) -> list[Confirmation]:
        """Quem está confirmado agora, na ordem em que foi confirmado."""
        return [v.confirmation for v in self._confirmed.values() if v.valid(now)]

    def endings(self, now: float) -> dict[str, tuple[float, str] | None]:
        """ID de cada confirmado -> segundos até a confirmação terminar e por quê (None: está sendo renovada)."""
        return {i: v.ending(now) for i, v in self._confirmed.items() if v.valid(now)} if self.active else {}

    def unconfirmed(self, now: float) -> dict[str, str]:
        """ID de quem foi reconhecido há pouco e não está confirmado, com o motivo."""
        if not self.active:
            return {}
        confirmed = {c.identity_id for c in self.current(now)}
        return {i: WHY[reason] for i, (reason, at) in self._why.items() if now - at < REARM and i not in confirmed}

    def _tell(self, identity_id: str, reason: str, now: float) -> None:
        before, at = self._why.get(identity_id, ('', now))
        if reason in WHY and (before != ATTACK_REASON or now - at >= ATTACK_SHOWN):  # a suspeita de foto não some com o quadro seguinte
            self._why[identity_id] = (reason, now)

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
        self._sequences, self._confirmed, self._waiting, self._why = {}, {}, [], {}

    def forget(self, identity_id: str) -> None:
        """O ID foi apagado: nada dele continua confirmado nem em andamento."""
        self._sequences = {t: s for t, s in self._sequences.items() if s.identity_id != identity_id}
        self._confirmed.pop(identity_id, None)
        self._why.pop(identity_id, None)
        self._waiting = [c for c in self._waiting if c.identity_id != identity_id]
        if self.last is not None and self.last.identity_id == identity_id:
            self.last = None

    def running(self, now: float, track_id: int | None = None) -> bool:
        """Há sequência ou suspeita em andamento (nesta trilha): reconhecer em toda imagem, sem só acompanhar."""
        return (any(now - s.last <= MAX_GAP for t, s in self._sequences.items() if track_id in (None, t))
                or any(v.bad and now - v.checked <= MAX_GAP for v in self._confirmed.values() if track_id in (None, v.track_id)))

    def eager(self, identity: Identity, face, now: float) -> bool:
        """Vale conferir logo este rosto: a pessoa espera a confirmação, ou uma prova nova para ela não terminar."""
        if not self.active or face_side(face) < FACE_SIDE or not self.gallery.has_name(identity):
            return False
        visit = self._confirmed.get(identity.id)
        return visit is None or now - visit.proved >= RENEWING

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
            self._still_real(frame, face, emb, match, track_id, now, reliable=reliable, synced=synced, infrared=infrared)
            return
        sequence = self._sequences.get(track_id)
        if sequence is not None and (frame is sequence.image or np.array_equal(emb, sequence.emb)):
            return  # a mesma imagem de novo (vídeo congelado, ou o principal mais lento): não conta
        try:
            reason, live = self._refusal(frame, face, match, reliable, synced, infrared)
            if identity is None or reason:
                self._sequences.pop(track_id, None)
                self._refuse(frame, face, match, reason, live, now)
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

    def _refuse(self, frame, face, match: Match, reason: str, live: float, now: float) -> None:
        """Registra o quadro reprovado e, se a pessoa foi reconhecida, guarda o motivo para a página."""
        self.refused[reason] += 1
        if reason != 'sem_nome':  # visitante ainda sem nome: nunca seria confirmado
            self._refusals.write(frame, face, reason, match.sim, now, live if reason in (ATTACK_REASON, DOUBT_REASON) else None)
        if match.identity is not None and match.sim >= self.settings.threshold:
            self._tell(match.identity.id, reason, now)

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
                self._tell(visit.confirmation.identity_id, 'prova_vencida', now)
                note(f'[{self.room}] {visit.confirmation.name} não está mais confirmado(a): '
                     f'{PROOF_VALIDITY:.0f} s sem outra prova de vida')

    def _still_real(self, frame, face, emb: np.ndarray, match: Match, track_id: int, now: float, **state: bool) -> None:
        """Já confirmada: o quadro que serviria para confirmar renova; a prova de vida ruim abre uma suspeita, que
        derruba se outras a repetirem; qualquer outro quadro (rosto virado, longe...) não renova, e o tempo corre."""
        identity = match.identity
        if identity is None:
            return
        visit = self._confirmed[identity.id]
        if np.array_equal(emb, visit.emb):
            return
        try:
            reason, live = self._refusal(frame, face, match, **state)
        except Exception as e:  # noqa: BLE001 - a confirmação segue até a última prova vencer
            if (text := error_text(t('pessoa confirmada {room}', room=self.room), e)) is not None:
                log(text)
            return
        before = visit.blocked
        visit.emb, visit.track_id, visit.blocked = emb, track_id, reason
        if not reason:
            if visit.bad or not before:  # depois de um quadro recusado, um só não basta: o ângulo medido oscila
                visit.approved(now)
            return
        self.refused[reason] += 1
        proof = reason in (ATTACK_REASON, DOUBT_REASON)
        self._refusals.write(frame, face, reason, match.sim, now, live if proof else None)
        if not proof:
            return
        if not visit.suspect(reason == ATTACK_REASON, now):
            return
        photo = 2 * visit.attacks > visit.bad
        del self._confirmed[identity.id]
        self._tell(identity.id, ATTACK_REASON if photo else DOUBT_REASON, now)
        note(f'[{self.room}] {self.gallery.display_name(identity)} não está mais confirmado(a): '
             + ('foto ou tela' if photo else f'{SUSPECT_BAD} provas de vida ruins'))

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
        return ('' if proof.result == REAL else DOUBT_REASON if proof.result == DOUBTFUL else ATTACK_REASON), proof.score

    def _confirm(self, sequence: _Sequence, identity: Identity, now: float, child: bool) -> None:
        name = self.gallery.display_name(identity)
        found = self.last = Confirmation(identity.id, name, self.room, now, sequence.sim, sequence.live, child)
        self._confirmed[identity.id] = _Visit(found, now, now, sequence.emb)
        self._waiting = (self._waiting + [found])[-MAX_WAITING:]
        note(f'[{self.room}] Pessoa confirmada: {name} ({sequence.frames} quadros, semelhança mínima '
            f'{sequence.sim:.2f}, rosto de verdade {sequence.live:.0%}{", parece criança" if child else ""})')
