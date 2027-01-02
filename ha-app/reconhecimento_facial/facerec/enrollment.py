"""Pessoa nova: junta amostras de quem não é reconhecido e oferece o cadastro (nome + botão).

O cadastro é um só para todas as câmeras (a galeria é comum): a pessoa nova pode aparecer
em qualquer ambiente, e o ambiente onde ela está é o que mostra "Desconhecido".

- Só uma pessoa nova por vez; outra pessoa nova tem prioridade (o cadastro passa para ela).
- A oferta não tem prazo: fica até aparecer outra pessoa (conhecida ou não) depois que a
  pessoa nova saiu de vista. Assim dá para cadastrar mesmo quem passou sem ninguém ver.
- Foto, tela ou rosto perto demais para a prova de vida não vira amostra nem oferta (Engine._check_live).
- Quem já estava no ambiente junto com a pessoa nova não encerra a oferta, nem alguém conhecido em OUTRO ambiente (quem
  está sentado lá vira o rosto, some por 2 s e volta como trilha nova, várias vezes por hora).
- Sem nome até o fim da oferta, ela fica guardada como "Visitante" (se tiver amostras com
  qualidade e alguma foto, mesmo ruim) e a oferta reaparece quando ela voltar. O nome também
  pode ser dado depois, sem ela presente, ao renomear na aba Pessoas.
- A oferta (e o aviso "Pessoa nova para cadastrar") só aparece com amostras com qualidade
  suficientes para cadastrar (MIN_SAMPLES_ENROLL); antes disso junta amostras em silêncio.
- A oferta aparece mesmo sem foto aceitável: com foto ruim, o status pede para conferir quem é
  antes de cadastrar (a foto é trocada sozinha quando aparecer uma melhor).
- Quem não para na frente da câmera é visto em pedaços, cada um com poucas imagens boas: passagens parecidas entre si, no
  mesmo ambiente e em poucos minutos, somam para a oferta (Enrollment.remember).
- Só entram no cadastro as amostras com qualidade mínima (a mesma do aprendizado) e parecidas
  entre si: amostra de rosto pequeno ou escuro tem ruído e deixaria o cadastro "genérico",
  atraindo quadros ruins de outras pessoas. Com o nome de alguém já cadastrado, as amostras vão
  para o ID que já existe.
- Se alguém conhecido aparece no mesmo ambiente e a "pessoa nova" se parece com ele, era ele num
  quadro ruim (escuro, de lado): a oferta é cancelada.
- Quando a pessoa nova se parece com alguém cadastrado, o nome dele é sugerido no campo do nome
  (se estiver vazio); dá para trocar antes de cadastrar.
- Cadastro recusado: a mensagem fica no status por NOTICE_HOLD segundos (antes o status da oferta
  escrevia por cima na volta seguinte e a recusa não aparecia) e vai para o log.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .i18n import count, joined, number, t
from .config import reserved_name
from .gallery import MIN_PHOTO_SCORE, Gallery, Identity, normalize, unknown_label
from .log import note
from .presence import NEW_PERSON, Presence
from .tracking import Track
from .vision.quality import LEARN_MIN_QUALITY, photo_label

MIN_SAMPLES_ENROLL = 8  # amostras da pessoa nova necessárias para cadastrar
MIN_SAMPLES_VISITOR = 16  # amostras para guardar sozinho um visitante sem nome
MAX_CANDIDATE_SAMPLES = 60  # amostras guardadas (em memória) da pessoa nova
SIM_SAME_CANDIDATE = 0.35  # abaixo disso o rosto desconhecido é de OUTRA pessoa nova
SAMPLES_FOR_OFFER = 8  # amostras da mesma pessoa acompanhada antes de oferecer cadastro
AGE_FOR_OFFER = 3.0  # s acompanhando o rosto antes de oferecer (dá tempo de reconhecer quem já é conhecido)
SIM_KNOWN_CANCEL = 0.25  # pessoa nova parecida assim com alguém conhecido era essa pessoa
SIM_HINT = 0.3  # a partir disso o status diz com quem a pessoa nova se parece
CANDIDATE_GONE = 3.0  # s sem ver a pessoa nova para quem aparece depois encerrar a oferta
CANDIDATE_RECENT = 60.0  # s depois de vista em que o ambiente da pessoa nova segue no ritmo rápido
PIECE_MEMORY = 300.0  # s que as imagens boas de uma passagem sem nome esperam a próxima
PIECE_MIN = 2  # imagens boas de cada passagem para comparar (a média de menos que isso tem ruído)
MAX_PIECES = 12
# Medido em 203 pessoas do acervo, com imagens limpas e imitando câmera ruim, 2 a 5 imagens por passagem: com 3 ou mais, 85% a
# 100% das passagens da mesma pessoa passam disto, contra no máximo 0,13% das de pessoas diferentes
SIM_SAME_PIECE = 0.45
NOTICE_HOLD = 60.0  # s que a mensagem de um cadastro recusado fica no status
READY = t('Pronto para cadastrar')


@dataclass
class Piece:
    """Imagens com qualidade de uma passagem sem nome, à espera de outra da mesma pessoa."""
    seen: float
    presence: Presence
    samples: list
    qualities: list
    night: bool
    photo: bytes | None
    photo_score: float


@dataclass
class Candidate:
    track_id: int
    seen: float
    presence: Presence  # presença do ambiente onde a pessoa nova foi vista por último
    samples: list = field(default_factory=list)
    qualities: list = field(default_factory=list)  # qualidade de cada amostra (None: visitante já reconhecido)
    identity: Identity | None = None  # visitante já guardado (sem nome) que voltou
    photo: bytes | None = None
    photo_score: float = 0.0
    from_tracks: dict = field(default_factory=dict)  # trilha -> amostras dela já somadas
    offered: bool = False  # a oferta já apareceu (só com foto aceitável)
    suggested: bool = False  # o nome de quem ela se parece já foi sugerido no campo do nome
    night_samples: int = 0  # amostras vistas com pouca luz (escuro ou infravermelho)

    @property
    def night(self) -> bool:
        """A maioria das amostras foi vista com pouca luz: vão para o conjunto de pouca luz."""
        return self.night_samples * 2 > len(self.samples)

    def has_photo(self) -> bool:
        """Visitante já guardado (sempre tem foto) ou pessoa nova com foto aceitável."""
        return self.identity is not None or (self.photo is not None and self.photo_score >= MIN_PHOTO_SCORE)

    def add(self, embs: list, qualities: list, night: bool) -> None:
        self.samples = (self.samples + embs)[-MAX_CANDIDATE_SAMPLES:]
        self.qualities = (self.qualities + qualities)[-MAX_CANDIDATE_SAMPLES:]
        self.night_samples = min(self.night_samples + len(embs) * int(night), len(self.samples))

    def good_samples(self, min_quality: float) -> list:
        """Amostras que podem entrar no cadastro: com qualidade e parecidas com a média das outras."""
        if not self.samples:
            return []
        mean = _mean(self.samples)
        return [a for a, q in zip(self.samples, self.qualities)
                if (q is None or q >= min_quality) and float(a @ mean) >= SIM_SAME_CANDIDATE]

    def with_quality(self, min_quality: float) -> int:
        return sum(1 for q in self.qualities if q is None or q >= min_quality)


def _mean(embs: list) -> np.ndarray:
    return normalize(np.mean(embs, axis=0))


class Enrollment:
    def __init__(self, gallery: Gallery, min_quality: float = LEARN_MIN_QUALITY) -> None:
        self.gallery = gallery
        self.min_quality = min_quality  # qualidade mínima (eDifFIQA) das amostras do cadastro
        self.candidate: Candidate | None = None
        self.pieces: list[Piece] = []  # passagens curtas, só em memória
        self.status = READY  # situação do cadastro, mostrada na aba Pessoas
        self.active = False  # sensor "Pessoa nova para cadastrar"
        self.photos_version = 0  # muda quando a foto da pessoa nova ou um cadastro muda
        self.name_outbox: list[str | None] = []  # nome sugerido para o campo (None = oferta encerrada)
        self.notice = ''  # recusa do último "Cadastrar pessoa", mostrada no lugar do status da oferta
        self.notice_until = 0.0

    # ------------------------------------------------------------ apoio ---
    def take_names(self) -> list[str | None]:
        names, self.name_outbox = self.name_outbox, []
        return names

    def close(self, msg: str) -> None:
        self.candidate = None
        self.pieces = []
        self.active = False
        self.name_outbox.append(None)
        self.notice = ''
        self.status = msg

    def forget_visitor(self, identity: Identity) -> None:
        """O ID foi apagado: a oferta de cadastro dele encerra."""
        c = self.candidate
        if c is not None and c.identity is identity:
            c.presence.forget(NEW_PERSON)
            self.close(READY)
        self.photos_version += 1

    def shift_clock(self, seconds: float) -> None:
        """O relógio andou `seconds` (negativo: para trás): os prazos em andamento acompanham."""
        self.notice_until += seconds
        for piece in self.pieces:
            piece.seen += seconds
        if self.candidate is not None:
            self.candidate.seen += seconds

    def refuse(self, msg: str, name: str, now: float) -> bool:
        """Cadastro recusado: a mensagem fica no status por um tempo e vai para o log."""
        self.status = self.notice = msg
        self.notice_until = now + NOTICE_HOLD
        note(f'Cadastro de {name} recusado: {msg}')
        return False

    def belongs_to_candidate(self, track: Track) -> bool:
        c = self.candidate
        return c is not None and (c.track_id == track.id or track.id in c.from_tracks)

    def awaited_in(self, presence: Presence, now: float) -> bool:
        """A pessoa nova foi vista há pouco neste ambiente. A oferta pode durar horas, e não deve acelerar tudo até lá."""
        c = self.candidate
        return c is not None and c.presence is presence and now - c.seen < CANDIDATE_RECENT

    def _resembles(self, identity: Identity) -> bool:
        """As amostras da pessoa nova se parecem com esse ID (era ele num quadro ruim)."""
        c = self.candidate
        return bool(c and c.identity is None and c.samples
                    and self.gallery.similarity(identity, _mean(c.samples)) >= SIM_KNOWN_CANCEL)

    def _arrived_after(self, track: Track, now: float) -> bool:
        """A trilha é de alguém que apareceu depois que a pessoa nova saiu de vista."""
        c = self.candidate
        return (c is not None and not self.belongs_to_candidate(track)
                and now - c.seen >= CANDIDATE_GONE and track.created > c.seen)

    def _finish(self, c: Candidate) -> None:
        """Encerra a oferta; a pessoa nova sem nome fica guardada como visitante, se der."""
        if c.identity is None and len(c.samples) >= MIN_SAMPLES_VISITOR:
            good = c.good_samples(self.min_quality)
            if len(good) < MIN_SAMPLES_VISITOR:
                note(f'Visitante não guardado: só {len(good)} de {len(c.samples)} amostras com qualidade '
                    f'(mínimo {MIN_SAMPLES_VISITOR})')
            elif c.photo is None:
                note('Visitante não guardado: nenhuma foto do rosto (sem foto não é possível saber quem é)')
            else:
                identity = self.gallery.enroll(good, night=c.night)  # sem nome: "Visitante"
                photo_status = self._store_photo(identity)
                note(f'Visitante sem nome guardado: {identity.id} ({len(good)} amostras, {photo_status})')
                self.photos_version += 1
        c.presence.forget(NEW_PERSON)
        self.close(READY)

    def _cancel(self, c: Candidate, name: str) -> None:
        """A "pessoa nova" era alguém conhecido: encerra sem guardar visitante."""
        note(f'A pessoa nova era {name}: oferta de cadastro cancelada')
        c.presence.forget(NEW_PERSON)
        self.close(READY)

    def keep_visitor(self, c: Candidate) -> tuple[str, str]:
        """Guarda já a pessoa nova como visitante, a pedido do usuário; a oferta continua. Devolve (ID, motivo da recusa)."""
        if c.identity is None:
            good = c.good_samples(self.min_quality)
            if len(good) < MIN_SAMPLES_ENROLL:
                return '', t('Ainda não há amostras suficientes: {n} de {least}. Aguarde alguns segundos com a pessoa diante da câmera', n=len(good),
                             least=MIN_SAMPLES_ENROLL)
            if c.photo is None:
                return '', t('Ainda não há foto do rosto. Aguarde alguns segundos com a pessoa diante da câmera')
            identity = self.gallery.enroll(good, night=c.night)
            note(f'Pessoa nova guardada como visitante para informar quem é: {identity.id} ({len(good)} amostras, {self._store_photo(identity)})')
            c.identity, c.samples, c.qualities, c.night_samples = identity, [], [], 0  # já estão no visitante: não entram de novo
            c.presence.forget(NEW_PERSON)
            self.photos_version += 1
        return c.identity.id, ''

    def _store_photo(self, identity: Identity) -> str:
        """Guarda a melhor foto da pessoa nova no cadastro e diz o que houve (log e status)."""
        c = self.candidate
        score = c.photo_score if c else 0.0
        if c and c.photo:
            # só troca se for melhor que a atual; mesmo ruim, serve para ver quem é até aparecer uma boa
            self.gallery.save_photo(identity, c.photo, score, minimum=0.0)
        if self.gallery.has_photo(identity):
            label = photo_label(identity.photo_score)
            return t('com foto boa') if label == 'boa' else t('com foto {label} (substituída automaticamente quando houver uma boa)', label=label)
        note(f'{self.gallery.display_name(identity)} sem foto: nenhum quadro bom (rosto de frente, nítido e com luz estável)')
        return t('sem foto ainda (aparece quando a pessoa for vista de frente e com boa luz)')

    def _name_tracks(self, engines: list, name: str, now: float, extra_name: str | None = None) -> None:
        for engine in engines:
            for track in engine.tracker.tracks:
                if self.belongs_to_candidate(track) or (extra_name and track.name == extra_name):
                    track.name, track.named_at = name, now
                    track.clear_samples()
                    track.passage.new_person = t('cadastrado(a) como {name}', name=name)

    # ------------------------------------------------- eventos do quadro ---
    def visitor_seen(self, identity: Identity, track: Track, emb: np.ndarray, now: float, presence: Presence,
                     night: bool = False) -> None:
        """Visitante já guardado (sem nome) voltou: oferece o cadastro dele (o mais recente tem prioridade)."""
        c = self.candidate
        if c is None or c.identity is not identity:
            if c is not None and self._resembles(identity):
                self._cancel(c, self.gallery.display_name(identity))
            elif c is not None:
                note('Outra pessoa nova apareceu: o cadastro passa para ela')
                self._finish(c)
            photo = self.gallery.photo(identity)
            c = self.candidate = Candidate(
                track_id=track.id, seen=now, presence=presence, identity=identity, photo=photo,
                photo_score=identity.photo_score, offered=True,  # visitante guardado sempre tem foto
            )
            note(f'Visitante {identity.id} visto: cadastro disponível até aparecer outra pessoa')
        c.add([emb], [None], night)  # rosto já reconhecido como esse visitante
        c.seen, c.presence = now, presence

    def known_person_seen(self, track: Track, name: str, identity: Identity, presence: Presence,
                          now: float) -> None:
        """Alguém conhecido foi reconhecido: pode cancelar ou encerrar a oferta.

        - Cancela (era essa pessoa num quadro ruim) quando a própria trilha da pessoa nova é
          reconhecida, ou quando a pessoa nova se parece com ela e ela está no mesmo ambiente
          ou apareceu depois que a pessoa nova saiu de vista.
        - Encerra (outra pessoa apareceu) quando ela chegou ao mesmo ambiente depois que a pessoa nova saiu de vista.
        """
        c = self.candidate
        if c is None:
            return
        arrived = self._arrived_after(track, now)
        if c.identity is None and (self.belongs_to_candidate(track)
                                   or ((c.presence is presence or arrived) and self._resembles(identity))):
            self._cancel(c, name)
        elif arrived and c.presence is presence:
            note(f'{name} apareceu depois da pessoa nova: oferta de cadastro encerrada')
            self._finish(c)

    def _of_quality(self, track: Track) -> tuple[list, list]:
        kept = [(a, q) for a, q in zip(track.samples, track.sample_qualities) if q is not None and q >= self.min_quality]
        return [a for a, _q in kept], [q for _a, q in kept]

    def remember(self, track: Track, presence: Presence, night: bool = False) -> None:
        """A passagem acabou sem nome e sem oferta: as imagens boas esperam a próxima passagem da mesma pessoa.

        Foto ou tela já perdeu as amostras na prova de vida e não chega aqui. O que aparece com a imagem parada também
        não conta: um enfeite confundido com rosto pisca sempre no mesmo lugar e somaria até abrir uma oferta.
        """
        samples, qualities = self._of_quality(track)
        if track.name or track.ignored or track.in_calm or len(samples) < PIECE_MIN or self.belongs_to_candidate(track):
            return
        self.pieces = (self.pieces + [Piece(track.seen, presence, samples, qualities, night, track.photo,
                                            track.photo_score)])[-MAX_PIECES:]

    def _same_person(self, track: Track, now: float, presence: Presence) -> list[Piece]:
        """Passagens recentes neste ambiente da mesma pessoa desta trilha. Quem lembra alguém cadastrado não soma:
        costuma ser essa pessoa num quadro ruim, e só uma passagem longa abre a oferta."""
        self.pieces = [p for p in self.pieces if now - p.seen < PIECE_MEMORY]
        samples, _qualities = self._of_quality(track)
        if len(samples) < PIECE_MIN or not self.pieces or track.in_calm:
            return []
        mean = _mean(samples)
        if self.gallery.similarities(mean)[1].max(initial=-1.0) >= SIM_KNOWN_CANCEL:
            return []
        return [p for p in self.pieces if p.presence is presence and float(_mean(p.samples) @ mean) >= SIM_SAME_PIECE]

    def _join_pieces(self, track: Track, now: float, presence: Presence) -> bool:
        """Esta passagem ainda é curta, mas com as anteriores da mesma pessoa já dá para oferecer (ou completar)."""
        same = self._same_person(track, now, presence)
        c = self.candidate
        samples, _qualities = self._of_quality(track)
        if c is None or self.belongs_to_candidate(track):
            joined = c is not None
        else:
            joined = (not track.in_calm and c.identity is None and c.presence is presence and len(samples) >= PIECE_MIN and bool(c.samples)
                      and float(_mean(c.samples) @ _mean(samples)) >= SIM_SAME_PIECE)
        if not joined and len(samples) + sum(len(p.samples) for p in same) < MIN_SAMPLES_ENROLL:
            return False
        if joined or not same:
            return joined
        if c is not None:
            note('Outra pessoa nova apareceu: o cadastro passa para ela')
            self._finish(c)
        c = self.candidate = Candidate(track_id=track.id, seen=now, presence=presence)
        for piece in same:
            c.add(piece.samples, piece.qualities, piece.night)
            if piece.photo and piece.photo_score > c.photo_score:
                c.photo, c.photo_score = piece.photo, piece.photo_score
        self.pieces = [p for p in self.pieces if not any(p is s for s in same)]
        note(f'Pessoa nova vista em {len(same) + 1} passagens: {len(c.samples) + len(samples)} imagens boas somadas')
        return True

    def collect(self, tracks: list[Track], now: float, presence: Presence, night: bool = False) -> None:
        """Só uma trilha com várias amostras desconhecidas abre (ou troca) a oferta."""
        for track in tracks:
            if track.name or not track.samples or track.seen != now:
                continue
            long_enough = len(track.samples) >= SAMPLES_FOR_OFFER and now - track.created >= AGE_FOR_OFFER
            if not long_enough and not self._join_pieces(track, now, presence):
                continue
            c = self.candidate
            if c is not None and c.track_id != track.id:
                similar = float(_mean(c.samples) @ _mean(track.samples)) if c.samples else 0.0
                if similar >= SIM_SAME_CANDIDATE:
                    c.track_id = track.id  # a mesma pessoa nova voltou (outra trilha, talvez outro ambiente)
                    if c.presence is not presence:
                        c.presence.forget(NEW_PERSON)
                else:
                    note('Outra pessoa nova apareceu: o cadastro passa para ela')
                    self._finish(c)
            if self.candidate is None:
                self.candidate = Candidate(track_id=track.id, seen=now, presence=presence)
                note('Pessoa nova vista: juntando imagens boas para oferecer o cadastro')
            c = self.candidate
            done = len(c.from_tracks.get(track.id, []))
            c.from_tracks[track.id] = list(track.samples)
            c.add(track.samples[done:], track.sample_qualities[done:], night)
            c.seen, c.presence = now, presence
            presence.mark(NEW_PERSON, now)
            track.passage.new_person = track.passage.new_person or t('oferta de cadastro encerrada')
            if track.photo_score > c.photo_score and track.photo:
                c.photo, c.photo_score = track.photo, track.photo_score
                self.photos_version += 1

    def resembles(self) -> tuple[Identity, float] | None:
        """Pessoa cadastrada (com nome) com quem a pessoa nova mais se parece, se passar de SIM_HINT."""
        c = self.candidate
        if c is None or c.identity is not None or not c.samples:
            return None
        people, sims = self.gallery.similarities(_mean(c.samples))
        named = [(i, sim) for i, sim in zip(people, sims.tolist(), strict=True) if i.name]
        best = max(named, key=lambda x: x[1], default=None)
        return best if best is not None and best[1] >= SIM_HINT else None

    def offer_note(self) -> str:
        """Como está a oferta de cadastro (para o histórico de passagens)."""
        c = self.candidate
        if c is None:
            return t('oferta de cadastro encerrada')
        what = t('oferta de cadastro aberta') if c.offered else t('juntando imagens para oferecer o cadastro')
        return (t('{what} ({amount}, {with_quality} com qualidade)', what=what, amount=count(len(c.samples), 'amostra', 'amostras'), with_quality=c.with_quality(self.min_quality)))

    def tick(self, typed_name: str, now: float | None = None) -> None:
        """Abre a oferta e atualiza o status (amostras, foto, quando foi vista, com quem se parece).

        `typed_name`: campo "Nome para cadastrar" (com o nome de quem já tem foto, a foto ruim
        da pessoa nova não importa).
        """
        c = self.candidate
        if c is None:
            return
        good = c.with_quality(self.min_quality)
        if not c.offered and good < MIN_SAMPLES_ENROLL:
            # ainda não dá para cadastrar: junta amostras em silêncio, sem aviso nem oferta
            # (avisava por quadros ruins de quem já é cadastrado, com 0 amostras com qualidade)
            return
        now = time.time() if now is None else now
        similar = self.resembles()
        if similar and not c.suggested:
            c.suggested = True
            self.name_outbox.append(self.gallery.display_name(similar[0]))  # vai para o campo, se vazio
        if not c.offered:
            c.offered = True
            label = t('aceitável') if c.has_photo() else t('ruim, nota {photo_score:.0f}', photo_score=c.photo_score)
            note(f'Pessoa nova com foto {label}: cadastro disponível até aparecer outra pessoa')
        amount = count(len(c.samples), 'amostra', 'amostras')
        missing = [] if good >= MIN_SAMPLES_ENROLL else [t('falta 1 amostra com qualidade') if good == MIN_SAMPLES_ENROLL - 1 else t('faltam {n} amostras com qualidade', n=MIN_SAMPLES_ENROLL - good)]
        existing = self.gallery.by_name(typed_name, exclude=c.identity) if typed_name else None
        photo_ok = c.has_photo() or (existing is not None and self.gallery.has_photo(existing))
        if not photo_ok:
            missing.append(t('foto ruim: confira quem é antes de cadastrar'))
        detail = ' (' + joined(', ', missing) + ')' if missing else ''
        self.active = True
        if self.notice and now < self.notice_until:
            self.status = self.notice  # a recusa do último "Cadastrar pessoa" fica visível
            return
        self.notice = ''
        seen = time.strftime('%H:%M', time.localtime(c.seen))
        hint = ''
        if similar:
            name = self.gallery.display_name(similar[0])
            hint = '. ' + t('Parece {name} ({sim}): se for, informe "{name}" para completar o cadastro', name=name, sim=number(similar[1]))
            if not photo_ok:  # com foto ruim é fácil confundir: o aviso vem antes de tudo
                self.status = t('ATENÇÃO, parece {name} ({sim})! Pessoa nova vista às {seen}: {amount}, {good} com qualidade{detail}. Se for, informe "{name}"',
                                name=name, sim=number(similar[1]), seen=seen, amount=amount, good=good, detail=detail)
                return
        self.status = t('Pessoa nova vista às {seen}: {amount}, {good} com qualidade{detail}{hint}', seen=seen, amount=amount, good=good, detail=detail, hint=hint)

    def _all_suspended(self, name: str) -> bool:
        """Nenhuma amostra entrou: são de outra pessoa. A foto e o nome de quem está na imagem não mudam."""
        blocked = self.gallery.blocked
        self.close(t('Não cadastrado: as {n} amostras parecem {resembles}, não {name}. Ficaram suspensas, fora do reconhecimento. Se forem de {name}, restaure em '
                     'Amostra suspensa para restaurar', n=len(blocked), resembles=blocked[0].resembles, name=name))
        self.photos_version += 1
        return True

    # ----------------------------------------------------------- comando ---
    def enroll(self, name: str, engines: list, now: float) -> bool:
        """Botão "Cadastrar pessoa": dá o nome digitado à pessoa nova. Devolve se cadastrou.

        `engines` são os motores de todas as câmeras (as trilhas da pessoa ganham o nome).
        """
        c = self.candidate
        hint = t('Peça para a pessoa olhar para a câmera, mais perto, de frente e com luz')
        if not name:
            self.status = self.notice = t('Digite um nome antes de cadastrar')
            self.notice_until = now + NOTICE_HOLD
        elif reserved_name(name):
            return self.refuse(t('"{name}" é usado para quem não tem cadastro. Digite o nome da pessoa', name=name), name, now)
        elif c is None:
            self.status = t('Nenhuma pessoa nova para cadastrar')
        elif c.identity is not None:
            # visitante já guardado: só ganha o nome (e as amostras novas)
            old_label = unknown_label(c.identity.id)
            identity = self.gallery.name_visitor(c.identity, name, c.good_samples(self.min_quality), c.night)
            display = self.gallery.display_name(identity)
            if identity is not c.identity and not self.gallery.entries[-1][2]:
                c.presence.forget(old_label)
                return self._all_suspended(display)
            for engine in engines:
                engine.presence.rename(old_label, display)
            self._name_tracks(engines, display, now, extra_name=old_label)
            photo_status = self._store_photo(identity)
            note(f'Visitante {c.identity.id} agora é {name} ({identity.id}, {photo_status})')
            self.close(t('{name} cadastrado(a), {photo_status}', name=name, photo_status=photo_status))
            self.photos_version += 1
            return True
        else:
            good = c.good_samples(self.min_quality)
            known = self.gallery.by_name(name)
            if known is not None and not self.gallery.weak(known) and not c.has_photo():
                # parecer alguém com cadastro bom e não dar o nome é rosto duvidoso dessa pessoa;
                # sem foto aceitável para conferir, não vira amostra dela
                return self.refuse(t('Não cadastrado: {name} já tem cadastro completo e a foto da pessoa nova é ruim para conferir se é a mesma pessoa. {hint}',
                                     name=name, hint=hint), name, now)
            if len(good) < MIN_SAMPLES_ENROLL:
                with_quality = c.with_quality(self.min_quality)
                why = (t('só {with_quality} de {n} amostras com qualidade', with_quality=with_quality, n=len(c.samples)) if with_quality < MIN_SAMPLES_ENROLL
                       else t('só {n} amostras com qualidade parecidas entre si', n=len(good)))
                return self.refuse(t('Não cadastrado: {why} (mínimo {least}). {hint}', why=why, least=MIN_SAMPLES_ENROLL, hint=hint), name, now)
            existing = self.gallery.by_name(name)
            identity = self.gallery.enroll(good, name, c.night)  # nome que já existe: amostras vão para esse ID
            display = self.gallery.display_name(identity)
            c.presence.forget(NEW_PERSON)
            if existing is not None and not self.gallery.entries[-1][2]:
                return self._all_suspended(display)
            photo_status = self._store_photo(identity)
            c.presence.mark(display, now)
            self._name_tracks(engines, display, now)
            if existing is not None:
                total = identity.samples_text()
                entered = len(self.gallery.entries[-1][2]) if self.gallery.blocked else len(good)
                note(f'Cadastro de {name} completado: +{entered} amostras ({identity.id}, {total})')
                self.close(t('Cadastro de {name} completado com mais {entered} amostras ({total})', name=name, entered=entered, total=total))
            else:
                note(f'{name} cadastrado(a) com {len(good)} amostras ({identity.id}, {photo_status})')
                self.close(t('{name} cadastrado(a) com {amount}, {photo_status}', name=name, amount=count(len(good), 'amostra', 'amostras'), photo_status=photo_status))
            self.photos_version += 1
            return True
        return False
