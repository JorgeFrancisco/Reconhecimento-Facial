"""Pessoa nova: junta amostras de quem não é reconhecido e oferece o cadastro (nome + botão).

O cadastro é um só para todas as câmeras (a galeria é comum): a pessoa nova pode aparecer
em qualquer cômodo, e o cômodo onde ela está é o que mostra "Desconhecido".

- Só uma pessoa nova por vez; outra pessoa nova tem prioridade (o cadastro passa para ela).
- A oferta não tem prazo: fica até aparecer outra pessoa (conhecida ou não) depois que a
  pessoa nova saiu de vista. Assim dá para cadastrar mesmo quem passou sem ninguém ver.
- Quem já estava no cômodo junto com a pessoa nova não encerra a oferta.
- Sem nome até o fim da oferta, ela fica guardada como "Visitante" (se tiver amostras e foto)
  e a oferta reaparece quando ela voltar.
- A oferta só aparece quando já há uma foto aceitável da pessoa nova, ou quando ela se parece
  com alguém já cadastrado que tem foto (aí dá para completar o cadastro dessa pessoa digitando
  o nome dela, mesmo sem foto boa agora). Antes disso as amostras são juntadas em silêncio e o
  cômodo mostra "Desconhecido".
- Só cadastra com foto aceitável (a da pessoa nova ou a de quem já tem o nome digitado). Com o
  nome de alguém já cadastrado, as amostras vão para o ID que já existe.
- Se alguém conhecido aparece no mesmo cômodo e a "pessoa nova" se parece com ele, era ele num
  quadro ruim (escuro, de lado): a oferta é cancelada.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

import numpy as np

from .gallery import MIN_PHOTO_SCORE, Gallery, Identity, normalize, unknown_label
from .log import log
from .presence import NEW_PERSON, Presence
from .tracking import Track
from .vision.quality import photo_label

MIN_SAMPLES_ENROLL = 8  # amostras da pessoa nova necessárias para cadastrar
MIN_SAMPLES_VISITOR = 16  # amostras para guardar sozinho um visitante sem nome
MAX_CANDIDATE_SAMPLES = 60  # amostras guardadas (em memória) da pessoa nova
SIM_SAME_CANDIDATE = 0.35  # abaixo disso o rosto desconhecido é de OUTRA pessoa nova
SAMPLES_FOR_OFFER = 8  # amostras da mesma pessoa acompanhada antes de oferecer cadastro
AGE_FOR_OFFER = 3.0  # s acompanhando o rosto antes de oferecer (dá tempo de reconhecer quem já é conhecido)
SIM_KNOWN_CANCEL = 0.25  # pessoa nova parecida assim com alguém conhecido era essa pessoa
SIM_HINT = 0.3  # a partir disso o status diz com quem a pessoa nova se parece
CANDIDATE_GONE = 3.0  # s sem ver a pessoa nova para quem aparece depois encerrar a oferta
READY = 'Pronto para cadastrar'


@dataclass
class Candidate:
    track_id: int
    seen: float
    presence: Presence  # presença do cômodo onde a pessoa nova foi vista por último
    samples: list = field(default_factory=list)
    identity: Identity | None = None  # visitante já guardado (sem nome) que voltou
    photo: bytes | None = None
    photo_score: float = 0.0
    from_tracks: dict = field(default_factory=dict)  # trilha -> amostras dela já somadas
    offered: bool = False  # a oferta já apareceu (só com foto aceitável)
    night_samples: int = 0  # amostras vistas com pouca luz (escuro ou infravermelho)

    @property
    def night(self) -> bool:
        """A maioria das amostras foi vista com pouca luz: vão para o conjunto de pouca luz."""
        return self.night_samples * 2 > len(self.samples)

    def has_photo(self) -> bool:
        """Visitante já guardado (sempre tem foto) ou pessoa nova com foto aceitável."""
        return self.identity is not None or (self.photo is not None and self.photo_score >= MIN_PHOTO_SCORE)


def _mean(embs: list) -> np.ndarray:
    return normalize(np.mean(embs, axis=0))


class Enrollment:
    def __init__(self, gallery: Gallery) -> None:
        self.gallery = gallery
        self.candidate: Candidate | None = None
        self.status = READY  # texto do sensor "Cadastro de rosto"
        self.active = False  # sensor "Pessoa nova para cadastrar"
        self.photo_outbox: list[bytes | None] = []  # rosto da pessoa nova a exibir (None = nenhuma)
        self.photos_version = 0  # muda quando a foto da pessoa nova ou um cadastro muda

    # ------------------------------------------------------------ apoio ---
    def take_photos(self) -> list[bytes | None]:
        photos, self.photo_outbox = self.photo_outbox, []
        return photos

    def close(self, msg: str) -> None:
        self.candidate = None
        self.active = False
        self.photo_outbox.append(None)
        self.status = msg

    def belongs_to_candidate(self, track: Track) -> bool:
        c = self.candidate
        return c is not None and (c.track_id == track.id or track.id in c.from_tracks)

    def missing_photo(self, name: str | None, identity: Identity | None = None) -> str:
        """Por que ainda não dá para cadastrar (sem foto aceitável); vazio se já pode."""
        if identity is not None and self.gallery.has_photo(identity):
            return ''
        existing = self.gallery.by_name(name, exclude=identity)
        if existing is not None and self.gallery.has_photo(existing):
            return ''
        c = self.candidate
        score = c.photo_score if c else 0.0
        if c and c.photo and score >= MIN_PHOTO_SCORE:
            return ''
        return f'ainda sem foto aceitável (melhor nota {score:.0f}, mínimo {MIN_PHOTO_SCORE:.0f})'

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

    def _finish(self) -> None:
        """Encerra a oferta; a pessoa nova sem nome fica guardada como visitante, se der."""
        c = self.candidate
        if c.identity is None and len(c.samples) >= MIN_SAMPLES_VISITOR:
            mean = _mean(c.samples)
            good = [a for a in c.samples if float(a @ mean) >= SIM_SAME_CANDIDATE]
            if len(good) >= MIN_SAMPLES_VISITOR and self.missing_photo(None):
                log(f'Visitante não guardado: {self.missing_photo(None)}')
            elif len(good) >= MIN_SAMPLES_VISITOR:
                identity = self.gallery.enroll(good, night=c.night)  # sem nome: "Visitante"
                photo_status = self._store_photo(identity)
                log(f'Visitante sem nome guardado: {identity.id} ({len(good)} amostras, {photo_status})')
                self.photos_version += 1
        c.presence.forget(NEW_PERSON)
        self.close(READY)

    def _cancel(self, name: str) -> None:
        """A "pessoa nova" era alguém conhecido: encerra sem guardar visitante."""
        log(f'A pessoa nova era {name}: oferta de cadastro cancelada')
        self.candidate.presence.forget(NEW_PERSON)
        self.close(READY)

    def _store_photo(self, identity: Identity) -> str:
        """Guarda a melhor foto da pessoa nova no cadastro e diz o que houve (log e status)."""
        c = self.candidate
        score = c.photo_score if c else 0.0
        if c and c.photo:
            self.gallery.save_photo(identity, c.photo, score)  # só troca se for melhor que a atual
        if self.gallery.has_photo(identity):
            label = photo_label(identity.photo_score)
            return 'com foto boa' if label == 'boa' else f'com foto {label} (troca sozinha quando aparecer uma boa)'
        name = self.gallery.display_name(identity)
        if score > 0:
            log(f'Foto de {name} descartada: nota {score:.0f}, mínimo {MIN_PHOTO_SCORE:.0f}')
        else:
            log(f'{name} sem foto: nenhum quadro bom (rosto de frente, nítido e com luz estável)')
        return 'sem foto ainda (aparece quando a pessoa for vista de frente e com boa luz)'

    def _name_tracks(self, engines: list, name: str, now: float, extra_name: str | None = None) -> None:
        for engine in engines:
            for t in engine.tracker.tracks:
                if self.belongs_to_candidate(t) or (extra_name and t.name == extra_name):
                    t.name, t.named_at, t.samples = name, now, []
                    t.passage.new_person = f'cadastrado(a) como {name}'

    # ------------------------------------------------- eventos do quadro ---
    def visitor_seen(self, identity: Identity, track: Track, emb: np.ndarray, now: float, presence: Presence,
                     night: bool = False) -> None:
        """Visitante já guardado (sem nome) voltou: oferece o cadastro dele (o mais recente tem prioridade)."""
        if self.candidate is None or self.candidate.identity is not identity:
            if self._resembles(identity):
                self._cancel(self.gallery.display_name(identity))
            elif self.candidate is not None:
                log('Outra pessoa nova apareceu: o cadastro passa para ela')
                self._finish()
            photo = self.gallery.photo(identity)
            self.candidate = Candidate(
                track_id=track.id, seen=now, presence=presence, identity=identity, photo=photo,
                photo_score=identity.photo_score, offered=True,  # visitante guardado sempre tem foto
            )
            if photo:
                self.photo_outbox.append(photo)
            log(f'Visitante {identity.id} visto: cadastro disponível até aparecer outra pessoa')
        self.candidate.samples = (self.candidate.samples + [emb])[-MAX_CANDIDATE_SAMPLES:]
        self.candidate.night_samples = min(self.candidate.night_samples + int(night), len(self.candidate.samples))
        self.candidate.seen, self.candidate.presence = now, presence

    def known_person_seen(self, track: Track, name: str, identity: Identity, presence: Presence,
                          now: float) -> None:
        """Alguém conhecido foi reconhecido: pode cancelar ou encerrar a oferta.

        - Cancela (era essa pessoa num quadro ruim) quando a própria trilha da pessoa nova é
          reconhecida, ou quando a pessoa nova se parece com ela e ela está no mesmo cômodo
          ou apareceu depois que a pessoa nova saiu de vista.
        - Encerra (outra pessoa apareceu) quando ela chegou depois que a pessoa nova saiu de vista.
        """
        c = self.candidate
        if c is None:
            return
        arrived = self._arrived_after(track, now)
        if c.identity is None and (self.belongs_to_candidate(track)
                                   or ((c.presence is presence or arrived) and self._resembles(identity))):
            self._cancel(name)
        elif arrived:
            log(f'{name} apareceu depois da pessoa nova: oferta de cadastro encerrada')
            self._finish()

    def collect(self, tracks: list[Track], now: float, presence: Presence, night: bool = False) -> None:
        """Só uma trilha com várias amostras desconhecidas abre (ou troca) a oferta."""
        for t in tracks:
            if t.name or len(t.samples) < SAMPLES_FOR_OFFER or t.seen != now:
                continue
            if now - t.created < AGE_FOR_OFFER:
                continue
            c = self.candidate
            if c is not None and c.track_id != t.id:
                similar = float(_mean(c.samples) @ _mean(t.samples)) if c.samples else 0.0
                if similar >= SIM_SAME_CANDIDATE:
                    c.track_id = t.id  # a mesma pessoa nova voltou (outra trilha, talvez outro cômodo)
                    if c.presence is not presence:
                        c.presence.forget(NEW_PERSON)
                else:
                    log('Outra pessoa nova apareceu: o cadastro passa para ela')
                    self._finish()
            if self.candidate is None:
                self.candidate = Candidate(track_id=t.id, seen=now, presence=presence)
                log('Pessoa nova vista (a oferta de cadastro aparece quando houver foto aceitável)')
            c = self.candidate
            new = t.samples[len(c.from_tracks.get(t.id, [])) :]
            c.from_tracks[t.id] = list(t.samples)
            c.samples = (c.samples + new)[-MAX_CANDIDATE_SAMPLES:]
            c.night_samples = min(c.night_samples + len(new) * int(night), len(c.samples))
            c.seen, c.presence = now, presence
            presence.mark(NEW_PERSON, now)
            t.passage.new_person = t.passage.new_person or 'oferta de cadastro encerrada'
            if t.photo_score > c.photo_score and t.photo:
                c.photo, c.photo_score = t.photo, t.photo_score
                if c.offered:
                    self.photo_outbox.append(t.photo)  # melhor rosto da pessoa nova até agora
                self.photos_version += 1

    def resembles(self) -> tuple[Identity, float] | None:
        """Pessoa cadastrada (com nome) com quem a pessoa nova mais se parece, se passar de SIM_HINT."""
        c = self.candidate
        if c is None or c.identity is not None or not c.samples:
            return None
        mean = _mean(c.samples)
        named = [(i, self.gallery.similarity(i, mean)) for i in self.gallery.identities if i.name]
        best = max(named, key=lambda x: x[1], default=None)
        return best if best is not None and best[1] >= SIM_HINT else None

    def offer_note(self) -> str:
        """Como está a oferta de cadastro (para o histórico de passagens)."""
        c = self.candidate
        if c is None:
            return 'oferta de cadastro encerrada'
        if c.offered:
            return f'oferta de cadastro aberta ({len(c.samples)} amostras)'
        score = c.photo_score
        return (f'oferta não apareceu: sem foto aceitável (melhor nota {score:.0f}, mínimo {MIN_PHOTO_SCORE:.0f}) '
                'e não parece ninguém cadastrado com foto')

    def tick(self, typed_name: str) -> None:
        """Abre a oferta e atualiza o status (amostras, foto, quando foi vista, com quem se parece)."""
        c = self.candidate
        if c is None:
            return
        similar = self.resembles()
        if not c.offered:
            if c.has_photo():
                log('Pessoa nova com foto aceitável: cadastro disponível até aparecer outra pessoa')
            elif similar and self.gallery.weak(similar[0]) and self.gallery.has_photo(similar[0]):
                # só para completar cadastro fraco: parecer alguém com cadastro bom e não dar o
                # nome é rosto duvidoso dessa pessoa, que não deve virar amostra dela
                name = self.gallery.display_name(similar[0])
                log(f'Pessoa nova parecida com {name} ({similar[1]:.2f}): dá para completar o cadastro dela')
            else:
                return  # ainda sem foto aceitável: nada de oferta (as amostras seguem sendo juntadas)
            c.offered = True
            # mesmo foto ruim ajuda a ver quem é; sem nenhuma, o quadro diz que ainda não há foto boa
            self.photo_outbox.append(c.photo)
        n = len(c.samples)
        missing = [] if n >= MIN_SAMPLES_ENROLL else [f'faltam {MIN_SAMPLES_ENROLL - n} amostras']
        no_photo = self.missing_photo(typed_name or None, c.identity)
        if no_photo:
            missing.append(no_photo)
        detail = f' ({", ".join(missing)})' if missing else ''
        self.active = True
        seen = time.strftime('%H:%M', time.localtime(c.seen))
        hint = ''
        if similar:
            name = self.gallery.display_name(similar[0])
            hint = f'. Parece {name} ({similar[1]:.2f}): se for, digite "{name}" para completar o cadastro'
        self.status = f'Pessoa nova vista às {seen}: {n} amostras{detail}{hint}'

    # ----------------------------------------------------------- comando ---
    def enroll(self, name: str, engines: list, now: float) -> bool:
        """Botão "Cadastrar pessoa": dá o nome digitado à pessoa nova. Devolve se cadastrou.

        `engines` são os motores de todas as câmeras (as trilhas da pessoa ganham o nome).
        """
        c = self.candidate
        n = len(c.samples) if c else 0
        hint = 'Peça para a pessoa olhar para a câmera, de frente e com luz'
        if not name:
            self.status = 'Digite um nome antes de cadastrar'
        elif c is not None and c.identity is not None:
            missing = self.missing_photo(name, c.identity)
            if missing:
                self.status = f'Não cadastrado: {missing}. {hint}'
                return False
            # visitante já guardado: só ganha o nome (e as amostras novas)
            old_label = unknown_label(c.identity.id)
            identity = self.gallery.name_visitor(c.identity, name, c.samples, c.night)
            display = self.gallery.display_name(identity)
            for engine in engines:
                engine.presence.rename(old_label, display)
            self._name_tracks(engines, display, now, extra_name=old_label)
            photo_status = self._store_photo(identity)
            log(f'Visitante {c.identity.id} agora é {name} ({identity.id}, {photo_status})')
            self.close(f'{name} cadastrado(a), {photo_status}')
            self.photos_version += 1
            return True
        elif n < MIN_SAMPLES_ENROLL:
            self.status = f'Poucas amostras da pessoa nova ({n} de {MIN_SAMPLES_ENROLL}). Peça para ela olhar para a câmera'
        elif self.missing_photo(name):
            self.status = f'Não cadastrado: {self.missing_photo(name)}. {hint}'
        else:
            mean = _mean(c.samples)
            good = [a for a in c.samples if float(a @ mean) >= SIM_SAME_CANDIDATE]
            if len(good) < MIN_SAMPLES_ENROLL:
                self.status = 'Amostras muito diferentes entre si. Aguarde mais um pouco e tente de novo'
                return False
            existing = self.gallery.by_name(name)
            identity = self.gallery.enroll(good, name, c.night)  # nome que já existe: amostras vão para esse ID
            photo_status = self._store_photo(identity)
            display = self.gallery.display_name(identity)
            c.presence.forget(NEW_PERSON)
            c.presence.mark(display, now)
            self._name_tracks(engines, display, now)
            if existing is not None:
                total = identity.samples_text()
                log(f'Cadastro de {name} completado: +{len(good)} amostras ({identity.id}, {total})')
                self.close(f'Cadastro de {name} completado com mais {len(good)} amostras ({total})')
            else:
                log(f'{name} cadastrado(a) com {len(good)} amostras ({identity.id}, {photo_status})')
                self.close(f'{name} cadastrado(a) com {len(good)} amostras, {photo_status}')
            self.photos_version += 1
            return True
        return False
