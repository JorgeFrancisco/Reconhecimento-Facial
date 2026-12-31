"""Câmeras e ajustes pela página do App: endereço sem senha à vista, cópia das opções do HA e identificador fixo."""

import json
import subprocess
import types
import unittest
from unittest import mock

import numpy as np

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import config_page, mode, storage
from adapters.homeassistant.config_page import ConfigPage, load
from adapters.homeassistant.people import Refused
from facerec import camera_address
from facerec.camera_address import MASK, filled, masked, take_picture
from facerec.tuning import BY_KEY, OPTIONS
from tests.helpers import FakeFace
from tests.test_robustness import AppTest, TempDataTest

FULL = 'rtsp://user:p@ss:1@10.0.0.9:554/cam?subtype=0'
SHOWN = f'rtsp://user:{MASK}@10.0.0.9:554/cam?subtype=0'
OLD = {'threshold': 0.45, 'cameras': [{'room': 'Sala', 'source': FULL}, {'room': 'Escritório', 'source': 'rtsp://b/2', 'article': 'o'}]}


class AddressTest(unittest.TestCase):
    def test_the_password_never_shows(self):
        self.assertEqual(masked(FULL), SHOWN)
        self.assertEqual(masked('rtsp://h/x?user=a&password=abc&c=1'), f'rtsp://h/x?user=a&password={MASK}&c=1')
        self.assertEqual(masked('rtsp://user@h/x'), 'rtsp://user@h/x')
        self.assertEqual((masked('rtsp://h/x'), masked('')), ('rtsp://h/x', ''))

    def test_the_kept_password_returns_only_to_the_same_camera_and_user(self):
        self.assertEqual(filled(f' {SHOWN} ', [FULL]), FULL)
        self.assertEqual(filled(SHOWN.replace('subtype=0', 'subtype=1'), [FULL]), FULL.replace('subtype=0', 'subtype=1'))
        self.assertEqual(filled('rtsp://user:nova@10.0.0.9:554/cam', [FULL]), 'rtsp://user:nova@10.0.0.9:554/cam')
        self.assertEqual(filled('', [FULL]), '')
        for typed in (SHOWN.replace('10.0.0.9', '10.0.0.8'), SHOWN.replace('user:', 'admin:'), SHOWN.replace(':554', ':555'),
                      f'rtsp://10.0.0.9:554/x?password={MASK}'):
            with self.subTest(typed), self.assertRaisesRegex(ValueError, 'senha'):
                filled(typed, [FULL])

    def test_only_a_network_camera_address_is_accepted(self):
        for typed in ('/etc/passwd', 'file:///data/options.json', 'http://h/x', 'concat:a|b', 'rtsp://h/a b', 'rtsp://h:porta/x', 'rtsp://:1/x', '-i'):
            with self.subTest(typed), self.assertRaises(ValueError):
                filled(typed, [])

    def test_a_picture_or_the_reason_without_the_address(self):
        def run(out=b'', err=b''):
            return mock.patch.object(camera_address.subprocess, 'run', return_value=types.SimpleNamespace(stdout=out, stderr=err))

        with run(b'jpeg'):
            self.assertEqual(take_picture(FULL), b'jpeg')
        for err, reason in ((b'401 Unauthorized', 'senha'), (b'404 Not Found', 'vídeo nesse endereço'), (f'{FULL}: refused'.encode(), 'não respondeu')):
            with run(err=err), self.assertRaisesRegex(ValueError, reason) as found:
                take_picture(FULL)
            self.assertNotIn('p@ss', str(found.exception))
        with mock.patch.object(camera_address.subprocess, 'run', side_effect=subprocess.TimeoutExpired('x', 1)), self.assertRaisesRegex(ValueError, 'a tempo'):
            take_picture(FULL)


class LoadTest(TempDataTest):
    def test_the_options_are_copied_once_and_then_the_page_wins(self):
        with mock.patch.object(config_page, 'log'):
            first = load(OLD)
        self.assertEqual((first.threshold, [c.key for c in first.cameras], first.shared), (0.45, ['sala', 'escritorio'], 'sala'))
        self.assertTrue(first.confirm_people)  # no HA, a opção vem ligada
        again = load({'threshold': 0.8, 'cameras': [], 'names': ['FACE-1=Ana'], 'delete_ids': ['FACE-2']})
        self.assertEqual((again.threshold, len(again.cameras), again.fixed_names, again.delete_ids), (0.45, 2, {'FACE-1': 'Ana'}, ['FACE-2']))

    def test_a_broken_file_uses_the_copy_from_before(self):
        with mock.patch.object(config_page, 'log'):
            load(OLD)
        storage.save_settings({**storage.load_settings(), 'threshold': 0.7})
        storage.SETTINGS.write_text('{', encoding='utf-8')
        self.assertEqual(load({}).threshold, 0.45)
        self.assertIn('settings.json ilegível: JSONDecodeError', self.logged)
        storage.SETTINGS.write_text('{}', encoding='utf-8')
        self.assertEqual(load({}).threshold, 0.45)

    def test_without_a_camera_it_starts_empty_until_one_comes(self):
        with mock.patch.object(config_page, 'log') as log:
            self.assertEqual(load({'cameras': [{'room': '!!!', 'source': 'x'}]}).cameras, [])
            empty = load({'cameras': [], 'threshold': 0.8})  # os ajustes já são os da página
            self.assertEqual((empty.cameras, empty.threshold, empty.shared), ([], 0.5, mode.SHARED))
            log.assert_not_called()
            storage.save_settings({**storage.load_settings(), 'threshold': 0.6})
            found = load({'cameras': [{'room': 'Sala', 'source': 'x'}]})
            self.assertEqual(([c.room for c in found.cameras], found.threshold, found.shared), (['Sala'], 0.6, mode.SHARED))
            self.assertEqual([c.room for c in load({'cameras': [{'room': 'Quarto', 'source': 'y'}]}).cameras], ['Sala'])


class FirstStartTest(AppTest):
    def test_in_ha_the_app_runs_without_cameras(self):
        with mock.patch.object(app_module, 'load_settings', lambda: load({'cameras': []})):
            app = app_module.HomeAssistantApp()
        self.addCleanup(app.history.close)
        self.assertTrue(any('Nenhuma câmera cadastrada' in line for line in self.logged))
        self.assertIn('aba Câmeras', app.panel.status()['empty'])
        app.pub._on_connect(self.client)
        self.app = app
        self.assertEqual(self.turns(3), 3)


class ConfigPageTest(AppTest):
    def setUp(self):
        super().setUp()
        self.app.settings.cameras[0].source = FULL
        self.page: ConfigPage = self.app.panel.config
        mock.patch.object(config_page, 'log', self.logged.append).start()

    def kept(self) -> dict:
        return storage.load_settings()

    def refused(self, text, job, *args):
        with self.assertRaisesRegex(Refused, text):
            job(*args)
        self.assertIsNone(self.app.restart_at)

    def test_every_option_is_a_setting_with_a_valid_factory_value(self):
        for o in OPTIONS:
            with self.subTest(o.key):
                self.assertTrue(hasattr(self.app.settings, o.key))
                self.assertEqual(o.valid(o.factory), o.factory)
        shown = [i for g in self.page.tuning()['groups'] for i in g['items']]
        self.assertEqual([i['key'] for i in shown], [o.key for o in OPTIONS])
        self.assertEqual(next(i for i in shown if i['key'] == 'learn_min_quality')['factory_text'], 'Padrão: 0,35')

    def test_some_settings_apply_at_once(self):
        answer = self.page.tune({'values': {'threshold': 0.55, 'confirm_people': True, 'suspend_samples': False, 'history_days': 10}})
        self.assertFalse(answer['restarting'])
        self.assertEqual((self.app.settings.threshold, self.app.panel.confirm_people, self.app.gallery.protect, self.app.history.days), (0.55, True, False, 10))
        self.assertEqual((self.kept()['threshold'], len(self.kept()['cameras'])), (0.55, 2))
        self.assertEqual(self.page.tune({'values': {'threshold': 0.55}})['message'], 'Nenhuma alteração')
        self.assertIsNone(self.app.restart_at)

    def test_the_others_restart_the_app(self):
        for values in ({'fps': 5}, {'threshold': 0.6}):
            self.app.restart_at = None
            self.app.hub.second = object() if 'threshold' in values else None  # o segundo modelo guarda uma cópia do limiar
            self.assertTrue(self.page.tune({'values': values})['restarting'])
            self.assertIsNotNone(self.app.restart_at)
        self.app.hub.second = None

    def test_invalid_values_change_nothing(self):
        for values in ({'threshold': None}, {'threshold': 2}, {'threshold': '0.5'}, {'threshold': True}, {'fps': float('nan')}, {'threads': 1.5},
                       {'second_model': 1}, {'detector': 'x'}, {'threshold': 0.55, 'fps': 99}, {'cameras': []}, {'shared': 'x'}, None):
            with self.subTest(values):
                self.refused('', self.page.tune, {'values': values})
        self.refused('Pedido', self.page.tune, [])
        self.assertEqual(self.app.settings.threshold, 0.5)
        with mock.patch.object(storage, 'save_settings', return_value=False):
            self.refused('Não foi possível gravar', self.page.tune, {'values': {'threshold': 0.6}})
        self.assertEqual((self.app.settings.threshold, storage.SETTINGS.exists()), (0.5, False))
        self.assertEqual(BY_KEY['threads'].valid(3.0), 3)

    def test_renaming_keeps_the_identifier_and_the_password_is_hidden(self):
        form = self.page.camera('sala')
        self.assertEqual((form['source'], form['title'], form['can_delete']), (SHOWN, 'Câmera do ambiente Sala', True))
        self.page.save_camera({**form, 'name': 'Sala de Jantar', 'motion_entity': 'binary_sensor.sala'})
        kept = self.kept()['cameras'][0]
        self.assertEqual((kept['key'], kept['room'], kept['source'], kept['motion_entity']), ('sala', 'Sala de Jantar', FULL, 'binary_sensor.sala'))
        self.assertFalse(any('p@ss' in line for line in self.logged))
        self.assertIsNotNone(self.app.restart_at)

    def test_a_new_camera(self):
        self.assertEqual((self.page.camera('')['title'], self.page.camera('')['can_delete']), ('Acrescentar câmera', False))
        new = {'key': '', 'name': ' Área  Externa ', 'source': 'rtsp://h/1'}
        for change, reason in (({'name': ''}, 'nome'), ({'name': 'sala'}, 'Já existe'), ({'name': 'Sala Luz'}, 'não pode ser usado'), ({'name': '東京'}, 'não pode ser usado'),
                               ({'source': ''}, 'endereço'), ({'source': '/etc/x'}, 'rtsp'), ({'motion_entity': 'x y'}, 'Sensor'), ({'key': 'x'}, 'não encontrada')):
            with self.subTest(change):
                self.refused(reason, self.page.save_camera, {**new, **change})
        self.refused('Pedido', self.page.save_camera, None)
        self.page.save_camera(new)
        self.assertEqual([(c['key'], c['room']) for c in self.kept()['cameras']], [('sala', 'Sala'), ('quarto', 'Quarto'), ('area_externa', 'Área Externa')])

    def test_removing_the_first_camera_keeps_the_shared_entities(self):
        self.turns(1)
        self.app.pub._on_connect(self.client)
        self.app.panel.saved, self.app.panel.steps = {'sala': {'cells': []}}, {'sala': 'Alto'}
        self.client.publish.reset_mock()
        self.page.delete_camera({'key': 'sala'})
        cleared = [c.args[0] for c in self.client.publish.call_args_list if c.args[1] == '']
        self.assertIn('homeassistant/sensor/reconhecimento_facial_sala/config', cleared)
        self.assertFalse([t for t in cleared if 'geral_ligado' in t or 'quarto' in t])
        self.assertEqual((self.app.panel.saved, self.app.panel.steps, storage.load_regions()), ({}, {}, {}))
        with mock.patch.object(config_page, 'log'):
            after = load({})
        self.assertEqual((after.shared, [c.slug for c in after.cameras]), ('sala', ['quarto']))
        self.app.settings.cameras = after.cameras
        self.app.restart_at = None
        self.refused('pelo menos uma', self.page.delete_camera, {'key': 'quarto'})
        self.refused('não encontrada', self.page.delete_camera, None)

    def test_the_test_says_which_address_failed(self):
        form = {'source': SHOWN, 'detect_source': 'rtsp://h/leve'}
        with mock.patch.object(config_page, 'take_picture', return_value=b'x') as take:
            self.assertEqual(self.page.test(form)['jpeg'], 'eA==')
            self.assertEqual([c.args[0] for c in take.call_args_list], [FULL, 'rtsp://h/leve'])
        with mock.patch.object(config_page, 'take_picture', side_effect=[b'x', ValueError('sem resposta')]):
            self.refused('vídeo leve: sem resposta', self.page.test, form)
        with mock.patch.object(config_page, 'take_picture', side_effect=ValueError('sem resposta')):
            self.refused('principal: sem resposta', self.page.test, form)

    def test_the_loop_ends_to_restart_and_the_program_starts_again(self):
        self.app.restart_at = 0.0
        self.app.loop()  # termina sem erro
        with mock.patch.object(app_module, 'HomeAssistantApp'), mock.patch.object(app_module.signal, 'signal'), \
                mock.patch.object(app_module.terms, 'wait') as wait, mock.patch.object(app_module.os, 'execv') as again, mock.patch.object(app_module, 'log'):
            app_module.main()
        wait.assert_called_once()
        again.assert_called_once()
        with mock.patch.object(app_module, 'CLOSING', 0):
            self.app.close()
        self.client.disconnect.assert_called()


class FacesOnThePageTest(AppTest):
    def test_the_photo_and_the_live_mesh_reach_the_page(self):
        room, panel = self.app.rooms[0], self.app.panel
        tile = np.zeros((240, 240, 3), np.uint8)
        self.detector.faces = [FakeFace(100, 100)]
        with mock.patch.object(self.app.gallery, 'best_photo', return_value=b'jpeg'), mock.patch.object(app_module, 'load_mesher', return_value=(None, None)), \
                mock.patch.object(app_module, 'face_live', return_value=(tile, tile)):
            self.turns(4)
            person = panel.people('sala')[0]
            self.assertEqual(person['name'], 'Ana')
            self.assertRegex(person['photo'], r'^api/photo\?id=FACE-\w+&v=\d+$')
            self.assertEqual(panel.faces('sala', '')['people'], [])  # malha desligada: não há nada ao vivo
            room.entities.mesh_on = True
            self.assertTrue(panel.watching('sala'))  # o pedido da página, acima, liga o desenho
            self.turns(2)
        found = panel.faces('sala', '')
        self.assertTrue(found['people'][0]['face'].startswith('data:image/jpeg;base64,'))
        self.assertTrue(found['people'][0]['mesh'])
        self.assertRegex(found['people'][0]['notes'][1], r'^Semelhança \d')
        json.dumps(found)
        with mock.patch('adapters.homeassistant.panel.NEW_BOXES', 0.1):
            self.assertEqual(panel.faces('sala', found['version'])['version'], found['version'])  # nada novo: espera e devolve a mesma
        room.entities.listed = room.entities.listed._replace(cards=[], live=[])
        self.assertEqual(len(panel.faces('sala', '')['people']), 1)  # só o aviso
        room.entities.mesh_on = room.entities.photo_on = False
        self.turns(1)
        self.assertIsNone(room.entities.listed)


if __name__ == '__main__':
    unittest.main()
