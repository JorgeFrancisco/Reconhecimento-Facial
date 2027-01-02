"""Câmeras e ajustes pela página do App.

Na primeira vez, as opções do App no HA são copiadas para o banco do App (app.db); daí em diante vale o que
está nele. Cada câmera tem um identificador fixo (`key`): trocar o nome do ambiente não troca as entidades do HA.
"""

from __future__ import annotations

import base64
import re
from typing import TYPE_CHECKING, Any

from facerec.i18n import t
from facerec.camera_address import filled, masked, take_picture
from facerec.config import CameraConfig, Settings, clean_name, migrate_option_keys
from facerec.log import log, note
from facerec.tuning import BY_KEY, OPTIONS

from . import mode, storage
from .mqtt import accepted_cameras
from .people import Refused

if TYPE_CHECKING:
    from .__main__ import HomeAssistantApp

ONLY_IN_HA = ('names', 'export_gallery', 'delete_ids')  # manutenção: continuam nas opções do App no HA
NOT_SAVED = t('Não foi possível gravar. Verifique o espaço em disco. Nenhuma alteração foi feita')
RESTARTING = t('Alterações salvas. O App está reiniciando para aplicá-las')
ENTITY = re.compile(r'[a-z_]+\.[a-z0-9_]+')


def camera_options(camera: CameraConfig) -> dict[str, str]:
    return {'key': camera.slug, 'room': camera.room, 'source': camera.source,
            'motion_entity': camera.motion_entity, 'detect_source': camera.detect_source}


def given_cameras(options: dict, shared: str = '') -> list[CameraConfig]:
    """As câmeras das opções do App ([]: nenhuma, ou nenhuma com nome válido)."""
    options = migrate_option_keys(options)
    return accepted_cameras(Settings.from_options(options).cameras, shared) if options.get('cameras') else []


def load(options: dict) -> Settings:
    """Os ajustes em uso: os da página, ou, na primeira vez, os das opções do App no HA.

    Sem câmera nas opções, o App começa vazio, e a primeira é acrescentada na página (ou nas opções, enquanto não houver nenhuma).
    """
    kept = storage.load_settings()
    if kept is None:
        first, cameras = Settings.from_options({'confirm_people': True, **options}), given_cameras(options)
        kept = {'shared': cameras[0].slug if cameras else mode.SHARED, 'cameras': [camera_options(c) for c in cameras],
                **{o.key: getattr(first, o.key) for o in OPTIONS}}
        if storage.save_settings(kept) and cameras:
            note('Câmeras e ajustes copiados das opções do App no HA. Daqui em diante, vale o que estiver na página do App')
    elif not kept.get('cameras') and (cameras := given_cameras(options, kept.get('shared', ''))):
        kept = {**kept, 'cameras': [camera_options(c) for c in cameras]}
        if storage.save_settings(kept):
            log(t('Câmeras copiadas das opções do App no HA. Daqui em diante, valem as da página do App'))
    found = Settings.from_options({**{k: options[k] for k in ONLY_IN_HA if k in options}, **kept})
    if not kept.get('cameras'):
        found.cameras = []  # a de exemplo não vale
    return found


class ConfigPage:
    def __init__(self, app: HomeAssistantApp) -> None:
        self.app, self.settings = app, app.settings

    def _keep(self, changes: dict[str, Any]) -> None:
        """Grava os ajustes inteiros com as mudanças."""
        s = self.settings
        kept = {'shared': s.shared, 'cameras': [camera_options(c) for c in s.cameras], **{o.key: getattr(s, o.key) for o in OPTIONS}, **changes}
        if not storage.save_settings(kept):
            raise Refused(NOT_SAVED)

    # ------------------------------------------------------------- ajustes ---
    def tuning(self) -> dict:
        groups: dict[str, list[dict]] = {}
        for o in OPTIONS:
            if mode.STANDALONE and o.key == 'video_folder':  # sem o HA, só há a pasta do App
                continue
            groups.setdefault(o.group, []).append({
                'key': o.key, 'label': o.label, 'text': o.text, 'kind': o.kind, 'value': getattr(self.settings, o.key),
                'factory': o.factory, 'factory_text': t('Padrão: {value}', value=o.factory_text), 'min': o.low, 'max': o.high, 'step': o.step,
                'choices': [{'value': key, 'name': name} for key, name in o.choices]})
        return {'groups': [{'title': title, 'items': items} for title, items in groups.items()],
                'note': t('Alguns ajustes reiniciam o App: o reconhecimento para por alguns segundos.')}

    def tune(self, request) -> dict:
        values = request.get('values') if isinstance(request, dict) else None
        if not isinstance(values, dict) or any(key not in BY_KEY for key in values):
            raise Refused(t('Pedido inválido'))
        try:
            changes = {key: valid for key, value in values.items() if (valid := BY_KEY[key].valid(value)) != getattr(self.settings, key)}
        except ValueError as e:
            raise Refused(e.args[0]) from None
        if not changes:
            return {'message': t('Nenhuma alteração'), 'restarting': False}
        self._keep(changes)
        note('Ajustes alterados na página: ' + ', '.join(f'{BY_KEY[key].label} = {value}' for key, value in changes.items()))
        # o segundo modelo guarda uma cópia do limiar e da margem
        if all(BY_KEY[key].live for key in changes) and not (self.app.hub.second is not None and {'threshold', 'margin'} & changes.keys()):
            self._apply(changes)
            return {'message': t('Alterações salvas'), 'restarting': False, 'reload': 'language' in changes}
        return self._restart()

    def _apply(self, changes: dict[str, Any]) -> None:
        for key, value in changes.items():
            setattr(self.settings, key, value)
        self.app.gallery.protect = self.settings.suspend_samples
        self.app.panel.confirm_people = self.settings.confirm_people
        self.app.history.keep(self.settings.history_days)
        self.app.video.folder = self.settings.video_folder

    def _restart(self) -> dict:
        self.app.restart()
        return {'message': RESTARTING, 'restarting': True}

    # ------------------------------------------------------------- câmeras ---
    def camera(self, key: str) -> dict:
        """O que o formulário mostra. Sem identificador: uma câmera nova."""
        found = self._find(key) if key else CameraConfig('', '')
        return {'key': key, 'title': t('Câmera do ambiente {room}', room=found.room) if key else t('Acrescentar câmera'), 'name': found.room,
                'source': masked(found.source), 'detect_source': masked(found.detect_source), 'motion_entity': found.motion_entity,
                'can_delete': bool(key) and len(self.settings.cameras) > 1,
                'motion_label': '' if mode.STANDALONE else t('Sensor de movimento no Home Assistant (opcional)'),
                'delete_text': t('O App deixa de ver esta câmera. A região de exclusão dela é apagada. As pessoas e o histórico permanecem.') if mode.STANDALONE else t(
                    'O App deixa de ver esta câmera. A região de exclusão dela e as entidades do Home Assistant são apagadas. As pessoas e o histórico permanecem.')}

    def _find(self, key: str) -> CameraConfig:
        found = next((c for c in self.settings.cameras if c.slug == key), None)
        if found is None:
            raise Refused(t('Câmera não encontrada'))
        return found

    def _addresses(self, request) -> tuple[str, str]:
        if not isinstance(request, dict):
            raise Refused(t('Pedido inválido'))
        known = [address for c in self.settings.cameras for address in (c.source, c.detect_source) if address]
        try:
            source, light = (filled(str(request.get(name) or '')[:500], known) for name in ('source', 'detect_source'))
        except ValueError as e:
            raise Refused(e.args[0]) from None
        if not source:
            raise Refused(t('Digite o endereço da câmera'))
        return source, light

    def test(self, request) -> dict:
        """Abre os endereços do formulário e mostra uma imagem. Fora do laço principal: pode levar alguns segundos."""
        source, light = self._addresses(request)
        try:
            picture = take_picture(source)
        except ValueError as e:
            raise Refused(t('Endereço principal: {reason}', reason=e.args[0])) from None
        try:
            if light:
                take_picture(light)
        except ValueError as e:
            raise Refused(t('Endereço do vídeo leve: {reason}', reason=e.args[0])) from None
        return {'message': t('A câmera respondeu'), 'jpeg': base64.b64encode(picture).decode()}

    def _described(self, request, old: CameraConfig | None) -> CameraConfig:
        """A câmera como veio do formulário, conferida."""
        source, light = self._addresses(request)
        name, motion = clean_name(str(request.get('name') or ''))[:40], str(request.get('motion_entity') or '').strip()
        if not name:
            raise Refused(t('Digite o nome do ambiente'))
        if motion and not ENTITY.fullmatch(motion):
            raise Refused(t('Sensor de movimento inválido. Exemplo: binary_sensor.movimento_no_ambiente_sala'))
        if any(c.room.casefold() == name.casefold() for c in self.settings.cameras if c is not old):
            raise Refused(t('Já existe uma câmera com esse nome'))
        key = old.slug if old else CameraConfig(name, source).slug
        return CameraConfig(name, source, motion, light, key)

    def save_camera(self, request) -> dict:
        key = str(request.get('key') or '') if isinstance(request, dict) else ''
        old = self._find(key) if key else None
        new = self._described(request, old)
        cameras = [new if c is old else c for c in self.settings.cameras] + ([] if old else [new])
        if len(accepted_cameras(cameras, self.settings.shared)) < len(cameras):
            raise Refused(t('Este nome não pode ser usado: ele não tem letras ou números, ou é parecido demais com o de outra câmera'))
        if new == old:
            return {'message': t('Nenhuma alteração'), 'restarting': False}
        self._keep({'cameras': [camera_options(c) for c in cameras]})
        note(f'Câmera {new.of_room} {"alterada" if old else "acrescentada"} na página do App')
        return self._restart()

    def delete_camera(self, request) -> dict:
        old = self._find(str(request.get('key')) if isinstance(request, dict) else '')
        if len(self.settings.cameras) == 1:
            raise Refused(t('O App precisa de pelo menos uma câmera'))
        self._keep({'cameras': [camera_options(c) for c in self.settings.cameras if c is not old]})
        self.app.panel.forget_camera(old.slug)
        self.app.pub.forget_room(old.slug)
        note(f'Câmera {old.of_room} removida na página do App')
        return self._restart()
