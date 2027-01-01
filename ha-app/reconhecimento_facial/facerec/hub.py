"""Junta as câmeras: um motor por ambiente, com a galeria e o cadastro de pessoas novas em comum.

Os modelos (detector, reconhecimento, qualidade) também são compartilhados: os quadros das
câmeras são analisados um de cada vez, no mesmo laço.
"""

from __future__ import annotations

import time

import cv2
import numpy as np

from .config import Settings, clean_name, reserved_name
from .engine import Engine
from .enrollment import Enrollment
from .gallery import Gallery, Identity
from .guided import Guided
from .joining import JoinPreview, preview
from .log import log, note
from .photo_swap import PhotoSwap
from .second_opinion import SecondOpinion
from .suspect_watch import SuspectWatch
from .vision.light import LightReference
from .vision.quality import COVERED, QualityModels


class Hub:
    def __init__(self, settings: Settings, gallery: Gallery, detector, recognizer, quality: QualityModels,
                 light_days: dict | None = None, refiner=None, second: SecondOpinion | None = None) -> None:
        """`light_days`: minutos guardados da referência de luz de cada câmera, pelo slug do ambiente.

        `second`: segundo modelo, para os rostos em dúvida (None: desligado).
        """
        self.settings, self.gallery = settings, gallery
        gallery.protect = settings.suspend_samples
        self.enrollment = Enrollment(gallery, settings.learn_min_quality)
        self.guided = Guided(gallery)  # cadastro guiado (juntar amostras de um ID já cadastrado)
        self.photo_swap = PhotoSwap(gallery)  # "Trocar foto do ID" por um tempo
        self.suspects = SuspectWatch(gallery)  # avisa e, com evidências fortes, suspende as amostras de outra pessoa
        light_days = light_days or {}
        self.light_references = {c.slug: LightReference(light_days.get(c.slug)) for c in settings.cameras}
        self.engines = [
            Engine(settings, camera, gallery, detector, recognizer, quality, self.enrollment, self.guided,
                   self.light_references[camera.slug], refiner)
            for camera in settings.cameras
        ]
        self._last_tick = 0.0
        self.enroll_name = ''  # campo "Nome para cadastrar" (entra no status da oferta)
        self._suggested = ''  # nome que a oferta sugeriu no campo (sai quando a oferta encerra)
        for engine in self.engines:
            engine.photo_swap, engine.second = self.photo_swap, second
        self.second = second
        self.recheck_photos(detector, quality)

    def recheck_photos(self, detector, quality: QualityModels) -> None:
        """Confere as fotos guardadas: rosto coberto (mão, máscara) perde a nota.

        Antes a nota da foto não olhava o rosto coberto, e uma foto de perto com a mão na frente
        ganhava das fotos de frente e não saía mais (só troca por nota 15% maior).
        """
        for identity in self.gallery.identities:
            jpeg = self.gallery.photo(identity) if identity.photo_score > 0 else None
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR) if jpeg else None
            if img is None:
                if identity.photo_score > 0:  # arquivo vazio, pela metade ou sumido: a nota dela impediria uma nova
                    log(f'Foto de {self.gallery.display_name(identity)} ilegível: a próxima aceitável entra no lugar')
                    self.gallery.demote_photo(identity)
                continue
            try:
                faces = detector.detect(img)
                if not faces:
                    continue
                face = max(faces, key=lambda f: float((f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1])))
                covered = quality.covered(img, face)
            except Exception as e:  # noqa: BLE001 - conferir a foto nunca impede o App de começar
                log(f'Foto de {self.gallery.display_name(identity)} não conferida: {e}')
                continue
            if covered >= COVERED:
                log(f'Foto de {self.gallery.display_name(identity)} com o rosto coberto ({covered:.0%}): '
                    f'fica até aparecer uma aceitável')
                self.gallery.demote_photo(identity)

    def tick(self, now: float | None = None) -> str | None:
        """Atualiza a oferta de cadastro e o cadastro guiado. Uma vez por volta do laço.

        Devolve a mensagem nova do cadastro guiado, se houver (para mostrar ao usuário).
        """
        now = time.time() if now is None else now
        if now < self._last_tick - 1:
            self._shift_clock(now - self._last_tick)
        self._last_tick = now
        self.enrollment.tick(self.enroll_name, now)
        guided = self.guided.tick(now)
        if self.second is not None:
            self.second.tick()
        warning = self.suspects.tick()
        return f'{warning}. {guided}' if guided and warning else guided

    def _shift_clock(self, seconds: float) -> None:
        """O relógio do sistema voltou (NTP): sem isto, os prazos em andamento durariam a diferença a mais."""
        log(f'O relógio do sistema voltou {-seconds:.0f} s: prazos ajustados')
        self.enrollment.shift_clock(seconds)
        self.gallery.shift_clock(seconds)
        if self.guided.capture is not None:
            self.guided.capture.until += seconds
            self.guided.capture.track_seen += seconds
        if self.photo_swap.swap is not None:
            self.photo_swap.swap.until += seconds

    def suggested_name(self, typed: str) -> str | None:
        """Novo valor do campo "Nome para cadastrar" pelas sugestões da oferta (None: fica como está).

        A oferta sugere o nome de quem a pessoa nova se parece, só com o campo vazio (não apaga o
        que foi digitado). Quando a oferta encerra, a sugestão sai do campo se ninguém a trocou.
        """
        current, changed = typed, False
        for name in self.enrollment.take_names():
            if name and not current.strip():
                current, changed, self._suggested = name, True, name
            elif name is None:
                if self._suggested and current == self._suggested:
                    current, changed = '', True
                self._suggested = ''
        return current if changed else None

    def take_light_days(self) -> dict | None:
        """Minutos da referência de luz para guardar, se mudaram desde a última vez (senão None)."""
        if not any(r.dirty for r in self.light_references.values()):
            return None
        for r in self.light_references.values():
            r.dirty = False
        return {slug: r.days for slug, r in self.light_references.items()}

    def start_guided(self, identity_id: str, now: float | None = None, room: str | None = None) -> str:
        """Botão "Juntar amostras do ID": começa o cadastro guiado do ID escolhido.

        `room`: só a câmera desse ambiente conta (None: a primeira câmera que achar o rosto).
        """
        identity = self.gallery.get(identity_id) if identity_id else None
        if identity is None:
            return 'Escolha um ID na lista antes de juntar amostras'
        if self.guided.capture is not None:
            return f'Já está juntando amostras de {self.guided.capture.name}. Aguarde terminar ou cancele'
        where = None
        if room is not None:
            camera = next((c for c in self.settings.cameras if c.room == room), None)
            if camera is None:
                return f'Câmera {room} não existe. Escolha a câmera na lista'
            where = camera.in_room
        return self.guided.start(identity, time.time() if now is None else now, where)

    def stop_guided(self) -> str:
        """Botão "Parar e guardar": termina o cadastro guiado agora, guardando o que já juntou."""
        message, warning = self.guided.stop(), self.suspects.tick()
        return f'{warning}. {message}' if warning else message

    def cancel_guided(self) -> str:
        """Botão "Cancelar Juntar amostras": para o cadastro guiado sem guardar nada."""
        return self.guided.cancel()

    def enroll(self, name: str) -> bool:
        """Cadastra a pessoa nova com o nome. O resultado fica em `enrollment.status`."""
        name, candidate = clean_name(name), self.enrollment.candidate
        visitor = candidate.identity if candidate is not None else None
        done = self.enrollment.enroll(name, self.engines, time.time())
        if done and (warning := self.suspects.tick()):
            self.enrollment.status = f'{warning}. {self.enrollment.status}'
        if done and self.gallery.unsaved:
            self.enrollment.status = ('ATENÇÃO: ainda não gravado (verifique o espaço em disco), novas tentativas a cada minuto. '
                                      + self.enrollment.status)
        if done and visitor is not None and all(i is not visitor for i in self.gallery.identities):
            # o visitante foi juntado a quem já tinha esse nome: o que estava em andamento segue nessa pessoa
            identity, capture, swap = self.gallery.by_name(name), self.guided.capture, self.photo_swap.swap
            assert identity is not None  # acabou de receber as amostras do visitante
            if capture is not None and capture.identity is visitor:
                capture.identity, capture.name = identity, self.gallery.display_name(identity)
            if swap is not None and swap.identity is visitor:
                swap.identity, swap.old_score = identity, identity.photo_score
                swap.old_photo = self.gallery.photo(identity)
        return done

    def restore_suspended(self, choice: str) -> str:
        """Botão "Restaurar amostra suspensa": a escolha da lista, ou todas de uma pessoa."""
        records = self.suspects.suspended_options().get(choice)
        if not records:
            return 'Escolha uma amostra suspensa na lista antes de restaurar'
        done = self.gallery.restore_suspended(records)
        if not done:
            return 'Não foi possível gravar a restauração. Verifique o espaço em disco. As amostras continuam suspensas e guardadas'
        return self.suspects.note_restored(done)

    def set_different(self, choice: str, different: bool) -> str:
        """Botões "São pessoas diferentes" e "Desfazer pessoas diferentes": o par escolhido na lista."""
        found = self.suspects.pair_options().get(choice)
        if found is None:
            return 'Primeiro, escolha um par na lista'
        ids, known = found
        if known == different:
            return 'Esse par já está confirmado' if known else 'Esse par não está confirmado: não há o que desfazer'
        return self.suspects.set_different(ids, different)

    def swap_photo(self, identity_id: str, now: float | None = None, room: str | None = None) -> str:
        """Botão "Trocar foto do ID": por um tempo, qualquer foto aceitável troca a atual."""
        identity = self.gallery.get(identity_id) if identity_id else None
        if room is not None and room not in {c.room for c in self.settings.cameras}:
            return f'Câmera {room} não existe'
        return self.photo_swap.start(identity, time.time() if now is None else now, room)

    def cancel_photo_swap(self) -> str:
        """Botão "Cancelar e voltar foto": a foto de antes da troca volta (a lista dos ambientes atualiza)."""
        msg = self.photo_swap.cancel()
        for engine in self.engines:
            engine.photos_version += 1
        return msg

    def rename(self, identity_id: str, new_name: str) -> str:
        """Troca o nome de um ID (o ID continua o mesmo). Devolve a mensagem para o usuário."""
        new_name = clean_name(new_name)
        identity = self.gallery.get(identity_id) if identity_id else None
        if identity is None:
            return 'Escolha um ID na lista antes de renomear'
        if not new_name or reserved_name(new_name):
            return 'Digite o novo nome'
        if identity.id in self.settings.fixed_names:
            return f'{identity.id} tem nome fixo na opção "Renomear IDs" do App. Remova-o da opção para editar aqui'
        other = self.gallery.by_name(new_name, exclude=identity)
        if other is not None:
            return f'Já existe outro ID com o nome {new_name} ({other.id}). Escolha outro nome'
        old = self.gallery.display_name(identity)
        self.gallery.rename(identity, new_name)
        for engine in self.engines:
            for t in engine.tracker.tracks:
                if t.name == old:
                    t.name = new_name
            engine.presence.rename(old, new_name)
            engine.photos_version += 1
        note(f'{identity.id} renomeado: {old} -> {new_name}')
        return f'{identity.id} agora se chama {new_name}'

    def delete(self, identity_id: str, typed_name: str = '') -> str:
        """Botão "Apagar ID". Quem tem nome só sai com ele digitado: não tem volta. Devolve a mensagem."""
        identity = self.gallery.get(identity_id) if identity_id else None
        if identity is None:
            return 'Escolha um ID na lista antes de apagar'
        name = self.gallery.display_name(identity)
        if self.gallery.has_name(identity):
            if clean_name(typed_name).casefold() != name.casefold():
                return f'Nada foi apagado. Para apagar {name}, digite esse nome em "Nome para confirmar" e aperte novamente'
            return self._remove(identity, None, f'{name} ({identity.id}): ID apagado, com amostras e foto')
        return self._remove(identity, None, f'Visitante {identity.id} apagado, com amostras e foto')

    def was_person(self, visitor_id: str, person_id: str, keep: bool = False) -> str:
        """O visitante era alguém já cadastrado. `keep`: as amostras dele passam para essa pessoa; sem isso, são descartadas."""
        visitor = self.gallery.get(visitor_id) if visitor_id else None
        if visitor is None or self.gallery.has_name(visitor):
            return 'Escolha na lista de IDs um visitante sem nome'
        person = self.gallery.get(person_id) if person_id else None
        if person is None or not self.gallery.has_name(person):
            return 'Escolha a pessoa certa na lista'
        name = self.gallery.display_name(person)
        if keep:
            return self._join(visitor, person, name)
        return self._remove(visitor, name, f'Visitante {visitor.id} era {name}: apagado, sem passar amostras nem foto')

    def identify_new(self) -> tuple[str, str]:
        """A pessoa nova da oferta fica guardada como visitante, para informar quem é. Devolve (ID, motivo da recusa)."""
        candidate = self.enrollment.candidate
        if candidate is None:
            return '', 'Nenhuma pessoa nova para identificar'
        return self.enrollment.keep_visitor(candidate)

    def waiting_samples(self, visitor: Identity) -> tuple[list, bool]:
        """Amostras que a oferta de cadastro juntou do visitante e ainda não guardou, e se foram com pouca luz."""
        candidate = self.enrollment.candidate
        if candidate is None or candidate.identity is not visitor:
            return [], False
        return candidate.good_samples(self.enrollment.min_quality), candidate.night

    def preview_join(self, visitor: Identity, person: Identity) -> JoinPreview:
        """O que mudaria no cadastro da pessoa se o visitante fosse juntado a ela agora."""
        return preview(self.gallery, visitor, person, *self.waiting_samples(visitor))

    def _join(self, visitor: Identity, person: Identity, name: str) -> str:
        """Passa as amostras do visitante (e a foto, se for melhor) para a pessoa. As que parecem de outra ficam suspensas."""
        label, before = self.gallery.display_name(visitor), person.all_prototypes
        samples, night = self.waiting_samples(visitor)
        self._release(visitor)
        self.gallery.name_visitor(visitor, name, samples, night)
        entered = {id(e) for e in self.gallery.entries[-1][2]}
        stayed = {id(e) for e in person.all_prototypes}
        kept, held, left = sum(id(e) in entered for e in person.all_prototypes), len(self.gallery.blocked), sum(id(e) not in stayed for e in before)
        self._forget(visitor.id, label, False, name)
        message = f'Visitante {visitor.id} era {name}: amostras passadas para o cadastro: {kept}'
        if left:
            message += f'. Substituídas: {left}'
        if held:
            message += f'. Suspensas, por parecerem de outra pessoa: {held}'
        note(message)
        if warning := self.suspects.tick():
            message = f'{warning}. {message}'
        if self.gallery.unsaved:
            return f'ATENÇÃO: ainda não gravado (verifique o espaço em disco), consulte o log do App. {message}'
        return message

    def _remove(self, identity: Identity, person: str | None, message: str) -> str:
        """Apaga o ID com o App ligado. `person`: nome de quem ele era de fato, se o usuário disse."""
        name = self.gallery.display_name(identity)
        shared = self.gallery.by_name(name, exclude=identity) is not None
        self._release(identity)
        self.gallery.delete([identity.id])
        self._forget(identity.id, name, shared, person)
        note(message)
        if self.gallery.unsaved or self.gallery.has_photo(identity):
            return f'ATENÇÃO: ainda não gravado (verifique o espaço em disco), consulte o log do App. {message}'
        return message

    def _release(self, identity: Identity) -> None:
        """Encerra o que está em andamento para um ID que vai sair da galeria."""
        if self.guided.capture is not None and self.guided.capture.identity is identity:
            self.guided.cancel()
        if self.photo_swap.swap is not None and self.photo_swap.swap.identity is identity:
            self.photo_swap.swap = None
        self.enrollment.forget_visitor(identity)

    def _forget(self, identity_id: str, name: str, shared: bool, person: str | None) -> None:
        self.suspects.forget(identity_id)
        for engine in self.engines:
            engine.forget_identity(identity_id, name, shared, person)
