"""Camada do Home Assistant: comandos, lista do painel, arquivos do App, Supervisor e sensor de movimento."""

import itertools
import json
import os
import time
import types
import unittest
from unittest import mock

import cv2
import numpy as np

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import motion, storage, supervisor
from adapters.homeassistant import mqtt as mqtt_module
from facerec.config import CameraConfig, Settings
from facerec.confirm import REARM, Confirmation, _Visit
from facerec.engine import FaceView
from facerec.gallery import MAX_PROTOTYPES, Gallery, GalleryStore, NewerGalleryError, PhotoStore
from facerec.gallery.sample import SampleInfo, sample_rows, with_info

from tests import test_robustness as base
from tests.helpers import FakeFace, random_person, sample_of, with_similarity


def message(topic: str, text: str):
    return types.SimpleNamespace(topic=topic, payload=text.encode())


class SuspectsSensorTest(base.AppTest):
    def test_publishes_the_alerts_with_the_reason_only_when_they_change(self):
        app = self.app
        people = [random_person(), random_person()]
        for n, person in enumerate(people):
            app.gallery.enroll([with_similarity(person, 0.72) for _ in range(12)], ('Cleo', 'Bia')[n])
        app.gallery.protect = False  # opção desligada: só avisa
        app.gallery.by_name('Cleo').prototypes += [with_similarity(people[1], 0.72) for _ in range(2)]
        app.hub.suspects.check_now()
        with mock.patch.object(app.pub, 'suspects') as publish:
            app.publish_suspects()
            app.publish_suspects()
        publish.assert_called_once()
        count, report = publish.call_args.args
        self.assertEqual(count, 2)
        self.assertTrue(all(len(a['evidencias']) >= 3 and a['parece'] == 'Bia' for a in report['alertas']))
        with mock.patch.object(app.pub.cli, 'publish') as sent:
            app.pub.suspects(count, report)
        topics = {c.args[0].split('/', 2)[-1]: c.args[1] for c in sent.call_args_list}
        self.assertEqual(topics['galeria/suspeitas'], '2')
        self.assertEqual(json.loads(topics['galeria/suspeitas/atributos']), report)

    def test_suspended_samples_can_be_listed_and_restored_from_the_panel(self):
        app, people = self.app, [random_person(), random_person()]
        for n, person in enumerate(people):
            app.gallery.enroll([with_similarity(person, 0.72) for _ in range(12)], ('Cleo', 'Bia')[n])
        cleo = app.gallery.by_name('Cleo')
        cleo.prototypes += [with_similarity(people[1], 0.72) for _ in range(2)]
        app.hub.suspects.check_now()
        app.publish_suspects()
        self.assertEqual(len(app.pub.suspended_options), 3)  # as duas e "Todas de"
        self.assertEqual(len(cleo.prototypes), 13)
        app.pub._handle_message(self.client, message(f'{app.pub.base}/editar/restaurar/escolha/set', 'não existe'))
        app.pub._handle_message(self.client, message(f'{app.pub.base}/editar/restaurar/escolha/set',
                                                     f'Todas de Cleo ({cleo.id})'))
        app.pub._handle_message(self.client, message(f'{app.pub.base}/editar/restaurar', ''))
        app.handle_commands()
        self.assertEqual((len(cleo.prototypes), app.gallery.quarantine.samples), (15, []))
        self.assertIn('2 amostras restauradas em Cleo', app.pub._last_restore)
        app.publish_suspects()
        self.assertEqual((app.pub.suspended_options, app.pub.restore_choice), ([], mqtt_module.NO_SUSPENDED))
        app.pub.restore_requested = True
        app.handle_commands()
        self.assertIn('Escolha uma amostra', app.pub._last_restore)

    def test_similar_pair_is_confirmed_and_undone_from_the_panel(self):
        app, pub, person = self.app, self.app.pub, random_person()
        for name, who in (('Cleo', person), ('Bia', with_similarity(person, 0.48))):
            app.gallery.enroll([with_similarity(who, 0.72) for _ in range(12)], name)
        app.hub.suspects.check_now()
        app.publish_suspects()
        label = pub.pair_options[0]
        self.assertEqual((len(pub.pair_options), pub.pair_choice), (1, mqtt_module.CHOOSE_PAIR))
        pub.different_requested = True  # apertado sem escolher o par: nada muda
        app.handle_commands()
        self.assertEqual((pub._last_pair, app.gallery.quarantine.different), ('Primeiro, escolha um par na lista', []))
        for suffix, button, confirmed in (('', 'diferentes', 1), (': diferentes', 'desfazer', 0)):
            pub._handle_message(self.client, message(f'{pub.base}/editar/par/escolha/set', label + suffix))
            pub._handle_message(self.client, message(f'{pub.base}/editar/par/{button}', ''))
            app.handle_commands()
            app.publish_suspects()
            self.assertEqual(len(app.gallery.quarantine.different), confirmed)
            self.assertEqual(pub.pair_choice, mqtt_module.CHOOSE_PAIR)
        self.assertIn('desfeita', pub._last_pair)


class ChosenSamplesTest(base.AppTest):
    """De onde veio cada amostra do ID escolhido no painel."""

    def sent(self) -> list:
        calls = self.app.pub.cli.publish.call_args_list
        return [json.loads(c.args[1]) for c in calls if c.args[0].endswith('/amostras_id/atributos')]

    def test_publishes_only_when_the_samples_or_the_choice_change(self):
        app, ana = self.app, self.app.gallery.identities[0]
        app.pub.cli = mock.Mock()
        app.pub.edit_id = f'Ana ({ana.id})'
        old = len(ana.all_prototypes)
        early, late = (SampleInfo('Sala', at, 'aprendizado', 5, 139.6, -12.4, 3.0, 114.2, 0.613) for at in (1e9, 1.1e9))
        ana.prototypes.append(with_info(random_person(), early))
        ana.night_prototypes.append(with_info(random_person(), late))
        for _ in range(3):
            app.publish_chosen_samples()
        [report] = self.sent()
        self.assertEqual((report['id'], report['origem_desconhecida']), (ana.id, old))
        newest, oldest = report['amostras']
        self.assertEqual((newest['luz'], oldest['luz']), ('pouca', 'normal'))
        self.assertEqual({k: v for k, v in oldest.items() if k not in ('data', 'luz')},
                         {'ambiente': 'Sala', 'entrada': 'aprendizado', 'rosto_px': 140, 'lateral': -12, 'vertical': 3,
                          'brilho': 114, 'qualidade': 0.61})
        self.assertEqual(app.pub.cli.publish.call_args.args[1], str(old + 2))
        app.pub.edit_id = ''
        app.publish_chosen_samples()
        self.assertEqual(self.sent()[-1], {'pessoa': None, 'id': None, 'origem_desconhecida': 0, 'por_angulo': {},
                                          'fora_da_lista': 0, 'amostras': []})

    def test_samples_of_each_angle_set_of_everyone(self):
        app, ana = self.app, self.app.gallery.identities[0]
        old = len(ana.prototypes)
        ana.night_prototypes.clear()
        for group, yaw in ((ana.prototypes, 20.0), (ana.prototypes, 35.0), (ana.night_prototypes, -35.0)):
            group.append(with_info(random_person(), SampleInfo('Sala', 1e9, yaw=yaw)))
        with mock.patch.object(app.pub, 'gallery') as sent:
            app.pub.images_after = 0.0
            app.publish_gallery()
            [person] = [d for d in sent.call_args.args[0] if d['id'] == ana.id]
            self.assertEqual(person['amostras_por_angulo'], {
                'luz_normal': {'sem ângulo': old, 'de frente': 1, 'virado para a esquerda': 1},
                'pouca_luz': {'virado para a direita': 1}})
            app.publish_gallery()
            self.assertEqual(sent.call_count, 1)
            ana.night_prototypes[0] = with_info(random_person(), SampleInfo('Sala', 1e9, yaw=0.0))
            app.publish_gallery()  # mesma quantidade, outro conjunto
            self.assertEqual(sent.call_count, 2)

    def test_full_registration_fits_the_history_of_home_assistant(self):
        ana = self.app.gallery.identities[0]
        self.app.pub.cli, self.app.pub.edit_id = mock.Mock(), f'Ana ({ana.id})'
        info = SampleInfo('Escritório', 1e9, 'juntar amostras', 40, 1000.0, -45.0, -25.0, 200.0, 0.88)
        ana.prototypes = [with_info(random_person(), info) for _ in range(3 * MAX_PROTOTYPES)]
        ana.night_prototypes = list(ana.prototypes)
        self.app.publish_chosen_samples()
        text = next(c.args[1] for c in self.app.pub.cli.publish.call_args_list if c.args[0].endswith('atributos'))
        self.assertEqual(json.loads(text)['fora_da_lista'], 6 * MAX_PROTOTYPES - len(json.loads(text)['amostras']))
        self.assertLess(len(text.encode()), 15500)  # o HA não grava no histórico atributos acima de 16384 bytes

    def test_missing_measures(self):
        [row] = sample_rows([with_info(random_person(), SampleInfo('Sala'))], [])
        self.assertEqual((row['ambiente'], row['data'], row['qualidade'], row['lateral']), ('Sala', None, None, None))


class CommandsTest(base.AppTest):
    def setUp(self):
        super().setUp()
        self.pub, self.cli = self.app.pub, mock.Mock()
        self.ident = self.app.gallery.identities[0].id

    def send(self, command: str, text: str = 'PRESS') -> dict:
        """Comando vindo do HA; devolve o que o App publicou de volta, por tópico."""
        self.cli.reset_mock()
        self.pub._handle_message(self.cli, message(f'{self.pub.base}/{command}', text))
        return {c.args[0].removeprefix(f'{self.pub.base}/'): c.args[1] for c in self.cli.publish.call_args_list}

    def test_each_button_calls_its_own_action(self):
        hub = self.app.hub
        self.send('editar/id/set', f'Ana ({self.ident})')
        for command, owner, method in (
            ('cadastro/iniciar', hub, 'enroll'), ('editar/renomear', hub, 'rename'),
            ('editar/trocar_foto', hub, 'swap_photo'), ('editar/trocar_foto/parar', hub.photo_swap, 'stop'),
            ('editar/trocar_foto/cancelar', hub, 'cancel_photo_swap'), ('editar/juntar', hub, 'start_guided'),
            ('editar/juntar/cancelar', hub, 'cancel_guided'), ('editar/juntar/parar', hub, 'stop_guided'),
        ):
            with self.subTest(command), mock.patch.object(owner, method, return_value='feito') as action:
                self.send(command)
                self.app.handle_commands()
                self.app.handle_commands()  # um aperto, uma vez só
                action.assert_called_once()

    def test_renaming_from_the_panel(self):
        self.assertEqual(self.send('editar/id/set', f'Ana ({self.ident})'),
                         {'editar/id': f'Ana ({self.ident})', 'editar/nome': 'Ana', 'editar/apagar/nome': ''})
        self.assertEqual(self.send('editar/nome/set', 'Bia' + 'x' * 60)['editar/nome'], 'Bia' + 'x' * 37)
        self.send('editar/nome/set', 'Bia')
        self.send('editar/renomear')
        self.app.handle_commands()
        self.assertEqual(self.app.gallery.identities[0].name, 'Bia')

    def test_visitor_has_no_name_to_edit(self):
        self.assertEqual(self.send('editar/id/set', 'Visitante (FACE-1)')['editar/nome'], '')

    def test_choice_kept_by_the_broker_comes_back_after_a_restart(self):
        self.pub.id_options = ['Ana (FACE-1)']
        self.send('editar/id', 'Outra (FACE-2)')  # não existe mais
        self.assertEqual(self.pub.edit_id, '')
        self.send('editar/id', 'Ana (FACE-1)')
        self.assertEqual(self.pub.edit_id, 'Ana (FACE-1)')

    def test_camera_and_time_of_each_command_are_kept(self):
        for command, room, seconds in (('juntar', 'guided_room', 'guided_seconds'),
                                       ('trocar_foto', 'photo_room', 'photo_seconds')):
            with self.subTest(command):
                self.assertEqual(self.send(f'editar/{command}/camera/set', 'Quarto'), {f'editar/{command}/camera': 'Quarto'})
                self.assertEqual(self.send(f'editar/{command}/camera/set', 'Porão'), {f'editar/{command}/camera': 'Quarto'})
                self.assertEqual(self.send(f'editar/{command}/tempo/set', '45'), {f'editar/{command}/tempo': '45'})
                self.assertEqual(self.send(f'editar/{command}/tempo/set', 'abc'), {f'editar/{command}/tempo': '45'})
                self.assertEqual((getattr(self.pub, room), getattr(self.pub, seconds)), ('Quarto', 45))
        self.assertEqual(storage.load_prefs(), {'guided_room': 'Quarto', 'guided_seconds': 45,
                                               'photo_swap_room': 'Quarto', 'photo_swap_seconds': 45})
        again = mqtt_module.Publisher(self.app.settings.cameras)  # App reiniciado
        self.assertEqual((again.guided_room, again.photo_room, again.guided_seconds, again.photo_seconds),
                         ('Quarto', 'Quarto', 45, 45))

    def test_general_switch_closes_every_camera_and_survives_a_restart(self):
        self.app.sync_video(self.app.rooms[0])
        self.assertEqual(self.send('geral/set', 'OFF'), {'geral/estado': 'OFF'})
        self.app.sync_video(self.app.rooms[0])
        self.assertFalse(self.app.rooms[0].on)
        self.assertFalse(storage.load_switches()[0])

    def test_switches_of_a_room(self):
        room = self.app.rooms[0].entities
        for command, attr in (('ligado', 'enabled'), ('foto', 'photo_on'), ('confirmar', 'confirm_on'),
                              ('angulo', 'angle_on'),
                              ('marcar', 'marks_on'), ('malha', 'mesh_on')):
            for text in ('ON', 'OFF'):
                with self.subTest(command=command, text=text):
                    self.assertTrue(room.on_message(self.cli, f'{room.base}/{command}/set', text))
                    self.assertEqual(getattr(room, attr), text == 'ON')
                    self.assertEqual(self.cli.publish.call_args.args[:2], (f'{room.base}/{command}/estado', text))
        self.assertFalse(room.on_message(self.cli, f'{room.base}/outro/set', 'ON'))
        self.assertEqual(storage.load_switches(), (True, {'rooms_off': {room.slug}, 'photos_off': {room.slug}, 'confirm_off': {room.slug},
                                                          'angle_on': set(), 'motion_off': set()}))
        self.assertFalse(mqtt_module.Publisher([room.camera]).rooms[0].confirm_on)  # vale depois de reiniciar

    def test_angle_switch_starts_off_and_reaches_only_its_room(self):
        first, second = self.app.rooms[:2]
        self.app.sync_room(first)
        self.assertFalse(first.entities.angle_on or first.engine.measure_angle)
        first.entities.on_message(self.cli, f'{first.entities.base}/angulo/set', 'ON')
        for room in (first, second):
            self.app.sync_room(room)
        self.assertEqual((first.engine.measure_angle, second.engine.measure_angle), (True, False))
        again = mqtt_module.Publisher([first.camera, second.camera])  # vale depois de reiniciar
        self.assertEqual([r.angle_on for r in again.rooms], [True, False])

    def test_live_angle(self):
        room = self.app.rooms[0]
        clock = mock.patch.object(mqtt_module.time, 'monotonic', side_effect=itertools.count(1000.0, 0.6))

        def sent(faces=(), connected=True):
            self.cli.publish.reset_mock()
            self.pub.cli.publish.reset_mock()
            with mock.patch.object(type(room), 'connected', connected), \
                    mock.patch.object(room.engine, 'angles_now', return_value=list(faces)):
                self.app.publish_angle(room)
            return [c.args[1] for c in self.pub.cli.publish.call_args_list]

        room.open()
        with clock:
            self.assertEqual(sent(['Ana, virado (30°)']), ['Desligado'])
            room.entities.angle_on = True
            self.assertEqual(sent(), [])  # menos de 1 s depois da última mudança: espera
            self.assertEqual(sent(), ['Nenhum rosto'])
            sent()
            self.assertEqual(sent(['Ana, virado (30°)', 'Bia, de frente (5°)']), ['Ana, virado (30°); Bia, de frente (5°)'])
            self.assertEqual(sent(['Ana, virado (30°)', 'Bia, de frente (5°)']), [])
            self.assertEqual(sent(connected=False), ['Sem câmera'])

    def test_home_assistant_restart_sends_the_images_again(self):
        for room in self.app.rooms:
            room.entities.photos_pending = False
        self.pub._handle_message(self.cli, message('homeassistant/status', 'offline'))
        self.assertFalse(self.app.rooms[0].entities.photos_pending)
        self.pub._handle_message(self.cli, message('homeassistant/status', 'online'))
        self.assertTrue(self.pub.gallery_pending and self.app.rooms[0].entities.photos_pending)
        self.assertGreater(self.pub.images_after, time.monotonic())

    def test_unknown_command_is_ignored(self):
        self.assertEqual(self.send('nao/existe'), {})

    def test_status_is_published_only_when_it_changes(self):
        cli = self.pub.cli
        for method, values in ((self.pub.photo_left, ('43 s', '42 s')), (self.pub.guided_left, ('43 s', '42 s')),
                               (self.app.rooms[0].entities.light, ('Luminosidade normal', 'Baixa luminosidade')),
                               (self.app.rooms[0].entities.countdown, ('00:10', '00:09'))):
            cli.publish.reset_mock()
            for value in (values[0], values[0], values[1]):
                method(value)
            self.assertEqual([c.args[1] for c in cli.publish.call_args_list], list(values))

    def test_progress_of_the_commands_reaches_the_panel(self):
        with mock.patch.object(self.app.hub, 'tick', return_value='juntando'), \
                mock.patch.object(self.app.hub.photo_swap, 'tick', return_value='trocando'), \
                mock.patch.object(self.app.hub, 'suggested_name', return_value='Ana'):
            self.app.tick_commands()
        self.assertEqual((self.pub.guided_text, self.pub.photo_text, self.pub.enroll_name), ('juntando', 'trocando', 'Ana'))


class ConfirmedTest(base.AppTest):
    """Sensores da pessoa confirmada e da confiança."""

    def setUp(self):
        super().setUp()
        self.room, self.ana = self.app.rooms[0], self.app.gallery.identities[0]
        self.app.settings.confirm_people = True
        self.room.open()
        self.confirmer = self.room.engine.confirmer

    def confirm(self, identity, sim, ago=0.0):
        now = time.time() - ago
        found = Confirmation(identity.id, 'nome antigo', 'Sala', now, sim, 0.98)
        self.confirmer._confirmed[identity.id] = _Visit(found, now)
        self.confirmer.last = found

    def sent(self, connected=True):
        self.client.publish.reset_mock()
        self.room.entities._last_confirmed = None
        with mock.patch.object(type(self.room), 'connected', connected):
            self.app.publish_confirmed(self.room)
        [call] = [c for c in self.client.publish.call_args_list if c.args[0].endswith('/confirmada')]
        return json.loads(call.args[1])

    def test_nobody_yet(self):
        self.assertEqual(self.sent(), {'texto': 'Ninguém', 'confianca': None, 'pessoas': [], 'ultima': None})

    def test_name_and_the_lowest_confidence(self):
        bia = self.app.gallery.enroll([sample_of(random_person())], 'Bia')
        self.confirm(self.ana, 0.853)
        self.confirm(bia, 0.71)
        sent = self.sent()
        self.assertEqual((sent['texto'], sent['confianca']), ('Ana e Bia', 71))
        self.assertEqual((sent['pessoas'][0]['confianca'], sent['pessoas'][0]['rosto_de_verdade']), (85, 98))

    def test_who_left_is_only_the_last_one(self):
        self.confirm(self.ana, 0.8, ago=REARM + 1)
        sent = self.sent()
        self.assertEqual((sent['texto'], sent['confianca'], sent['ultima']['nome']), ('Ninguém', None, 'Ana'))

    def test_without_seeing_the_room_nobody_is_confirmed(self):
        self.confirm(self.ana, 0.8)
        self.assertEqual((self.sent(connected=False)['texto'], self.sent(connected=False)['pessoas']), ('Sem câmera', []))
        with mock.patch.object(type(self.room), 'error', 'falhou'):
            self.assertEqual(self.sent()['texto'], 'Erro na análise')
        self.app.settings.confirm_people = False
        self.assertEqual(self.sent()['texto'], 'Desligado na aba Ajustes')
        self.app.settings.confirm_people = True
        self.room.close()
        self.assertEqual(self.sent()['texto'], 'Desligado')

    def test_switch_of_the_room_turns_it_off_at_once_and_only_there(self):
        self.confirm(self.ana, 0.8)
        for room in self.app.rooms:
            room.entities.confirm_on = room is not self.room
            self.app.sync_room(room)
        sent = self.sent()
        self.assertEqual((sent['texto'], sent['confianca'], sent['pessoas']), ('Desligado', None, []))
        self.assertTrue(self.app.rooms[1].engine.confirmer.enabled)
        self.room.entities.confirm_on = True
        self.app.sync_room(self.room)
        self.assertEqual(self.sent()['texto'], 'Ninguém')  # religado: precisa confirmar de novo

    def test_old_switches_file_starts_with_it_on(self):
        storage.SWITCHES.write_text('{"all_on": true, "rooms_off": [], "photos_off": ["sala"]}', encoding='utf-8')
        self.assertEqual(storage.load_switches(), (True, {'rooms_off': set(), 'photos_off': {'sala'}}))

    def test_deleted_person_disappears(self):
        self.confirm(self.ana, 0.8)
        self.app.gallery.delete([self.ana.id])
        self.assertEqual((self.sent()['texto'], self.sent()['ultima']), ('Ninguém', None))

    def test_published_only_when_it_changes(self):
        self.client.publish.reset_mock()
        for _ in range(3):
            self.app.publish_confirmed(self.room)
        self.assertEqual(sum(c.args[0].endswith('/confirmada') for c in self.client.publish.call_args_list), 1)


class ListTest(base.AppTest):
    """Lista de quem está no ambiente."""

    def setUp(self):
        super().setUp()
        self.room = self.app.rooms[0]
        self.room.open()
        self.panel = mock.patch.object(app_module, 'room_panel', wraps=app_module.room_panel).start()
        self.room.entities.photos = self.sent = mock.Mock()
        self.room.frame = np.full((480, 640, 3), 120, np.uint8)

    def publish(self, *views, known=(), unknown=()):
        self.room.faces, self.room.faces_at = list(views), time.monotonic()
        self.room.list_key = None
        self.app.publish_list(self.room, types.SimpleNamespace(known=list(known), unknown=list(unknown), unidentified=False))
        return self.panel.call_args.args

    def view(self, **kwargs):
        ana = self.app.gallery.identities[0]
        return FaceView(FakeFace(100, 100), **{'title': 'Ana', 'detail': '', 'sim': 0.8, 'known': True, 'track_id': 1,
                                               'identity_id': ana.id, **kwargs})

    def stranger(self, **kwargs):
        return self.view(title='Desconhecido', detail='4 amostras', known=False, identity_id=None, **kwargs)

    def test_person_with_and_without_the_mesh(self):
        (row,), mesh_on, *_ = self.publish(self.view(), known=['Ana'])
        self.assertEqual((row.name, row.ident, row.status, row.live, mesh_on),
                         ('Ana', self.app.gallery.identities[0].id, '', None, False))
        self.room.entities.mesh_on = True
        mesher = mock.Mock(**{'predict.return_value': [types.SimpleNamespace(landmarks=np.zeros((478, 3)))]})
        with mock.patch.object(app_module, 'load_mesher', return_value=(mesher, mock.Mock())) as load:
            (row, face), *_ = self.publish(self.view(), self.stranger(), known=['Ana'])
            self.publish(self.view(), known=['Ana'])
        load.assert_called_once()
        self.assertEqual((row.status, row.extra), ('na imagem agora', 'semelhança 0.80, rosto 120 px'))
        self.assertIsNotNone(row.live)
        self.assertEqual((face.name, face.ident, face.known), ('Desconhecido', '4 amostras', False))
        (row,), *_ = self.publish(known=['Ana'])
        self.assertEqual((row.status, row.live), ('fora de vista', None))

    def test_new_person_appears_only_with_the_offer_open(self):
        new, view = app_module.NEW_PERSON, self.stranger(new_person=True)
        self.assertEqual(self.publish(view, unknown=[new])[0], [])
        self.assertEqual(self.panel.call_args.args[2], 'Ninguem reconhecido')
        self.app.hub.enrollment.candidate = types.SimpleNamespace(photo=None)
        self.app.hub.enrollment.active = True
        self.assertEqual([r.name for r in self.publish(view, unknown=[new])[0]], ['Pessoa nova'])

    def test_visitor_is_not_shown_as_a_name(self):
        visitor = self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)])
        (row,), *_ = self.publish(unknown=[self.app.gallery.display_name(visitor)])
        self.assertEqual((row.name, row.ident, row.known), ('Visitante', visitor.id, False))

    def test_empty_list_is_drawn_again_when_only_its_text_changes(self):
        self.publish()
        seen = types.SimpleNamespace(known=[], unknown=[], unidentified=True)
        for _ in range(2):  # viu um rosto sem nome: a imagem não pode continuar "Sala vazia"
            self.app.publish_list(self.room, seen)
        self.assertEqual(self.sent.call_count, 2)  # a vazia e a do rosto, uma vez cada
        self.assertEqual(self.panel.call_args.args[2], 'Rosto visto, sem identificar')

    def test_empty_list_is_sent_again_from_time_to_time(self):
        self.publish()
        nobody = types.SimpleNamespace(known=[], unknown=[], unidentified=False)
        self.app.publish_list(self.room, nobody)
        self.assertEqual(self.sent.call_count, 1)
        self.room.list_sent_at -= app_module.LIST_RESEND  # um celular que perdeu o envio ainda mostraria quem saiu
        self.app.publish_list(self.room, nobody)
        self.assertEqual(self.sent.call_count, 2)

    def test_no_image_with_the_photo_and_the_mesh_off(self):
        ana = types.SimpleNamespace(known=['Ana'], unknown=[], unidentified=False)
        self.publish(known=['Ana'])
        entities = self.room.entities
        entities.photo_on, entities.photos_pending = False, True  # o que o interruptor faz
        for _ in range(3):
            self.app.publish_list(self.room, ana)
            self.room.list_sent_at -= app_module.LIST_RESEND
        self.assertEqual(self.sent.call_count, 2)  # a lista e um único aviso no lugar dela
        self.assertEqual(self.panel.call_args.args[:3], ([], False, app_module.LIST_OFF))
        for switch in ('photo_on', 'mesh_on'):  # qualquer um dos dois traz a lista de volta na hora
            with self.subTest(switch), mock.patch.object(entities, switch, True):
                entities.photos_pending = True
                self.app.publish_list(self.room, ana)
                self.assertEqual([r.name for r in self.panel.call_args.args[0]], ['Ana'])

    def test_text_of_an_empty_list(self):
        self.assertIn('Sala', self.publish()[2])
        seen = types.SimpleNamespace(known=[], unknown=[], unidentified=True)
        self.assertEqual(self.app._empty_text(self.room, seen), 'Rosto visto, sem identificar')
        self.room.entities.mesh_on = True
        self.assertEqual(self.publish()[2], 'Nenhum rosto na imagem')
        self.room.on = False
        self.assertEqual(self.publish()[2], 'Reconhecimento desligado')

    def test_same_list_is_not_sent_again(self):
        presence = types.SimpleNamespace(known=[], unknown=[], unidentified=False)
        self.publish()
        self.room.entities.photos_pending = False
        self.app.publish_list(self.room, presence)
        self.sent.assert_called_once()
        self.app.pub.images_after = time.monotonic() + 60  # HA reiniciando
        self.room.list_key = None
        self.app.publish_list(self.room, presence)
        self.sent.assert_called_once()

    def test_panel_boxes_only_with_the_switch_on(self):
        self.detector.faces = [FakeFace(64, 48, 96)]
        self.recognizer.embeddings = {64 + 96 * 0.3: self.ana}
        marks = self.room.entities.marks = mock.Mock()
        self.room.entities.marks_on = False
        self.app.process_room(self.room)
        marks.assert_not_called()
        self.room.entities.marks_on, self.room.engine._last_detection = True, 0.0
        self.app.process_room(self.room)
        marks.assert_called_once_with([[10.0, 10.0, 15.0, 20.0]])


class StartTest(base.TempDataTest):
    def setUp(self):
        super().setUp()
        mock.patch.object(storage, 'DATA', self.dir).start()

    def gallery(self) -> Gallery:
        return Gallery(GalleryStore(storage.GALLERY), PhotoStore(storage.PHOTOS))

    def test_options_converted_from_the_old_format_win(self):
        (self.dir / 'options.json').write_text(json.dumps({'threshold': 0.5, 'cameras': [{'room': 'Sala', 'source': 'x'}]}))
        with mock.patch.object(app_module, 'migrate_options', return_value=None):
            self.assertEqual(app_module.load_settings().threshold, 0.5)
        with mock.patch.object(app_module, 'migrate_options', return_value={'threshold': 0.42}):
            storage.SETTINGS.unlink()  # a página ainda não tem ajustes próprios
            self.assertEqual(app_module.load_settings().threshold, 0.42)

    def test_opening_deletes_the_ids_of_the_option(self):
        gallery = self.gallery()
        gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Ana')
        bia = gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Bia')
        gallery.save(force=True)
        opened = app_module.open_gallery(Settings(delete_ids=[bia.id]))
        self.assertEqual([i.name for i in opened.identities], ['Ana'])

    def test_gallery_of_a_newer_version_is_never_touched(self):
        with mock.patch.object(app_module, 'Gallery', side_effect=NewerGalleryError('versão 9')), \
                self.assertRaises(SystemExit):
            app_module.open_gallery(Settings())
        self.assertTrue(any('Nada foi alterado' in line for line in self.logged))

    def test_app_without_a_valid_room_stops_with_a_reason(self):
        with mock.patch.object(app_module, 'load_settings', lambda: Settings(cameras=[])), self.assertRaises(SystemExit):
            app_module.HomeAssistantApp()
        self.assertTrue(any('nenhum ambiente válido' in line for line in self.logged))

    def test_password_is_hidden_in_the_camera_list(self):
        text = app_module.camera_text(CameraConfig('Sala', 'rtsp://u:segredo@h/1', detect_source='rtsp://u:segredo@h/2'))
        self.assertIn('detecção', text)
        self.assertNotIn('segredo', text + app_module.camera_text(CameraConfig('Sala', 'rtsp://u:segredo@h/1')))

    def test_new_installation_imports_the_exported_gallery(self):
        storage.import_from_share()  # nada exportado
        self.assertFalse(storage.GALLERY.exists())
        (storage.SHARE / 'fotos').mkdir(parents=True)
        (storage.SHARE / 'fotos' / 'a.jpg').write_bytes(b'jpeg')
        (storage.SHARE / 'gallery.json').write_text('{}')
        storage.import_from_share()
        self.assertTrue(storage.GALLERY.exists() and (storage.PHOTOS / 'a.jpg').exists())
        (storage.SHARE / 'gallery.json').write_text('outra')
        storage.import_from_share()  # já tem galeria: nunca por cima
        self.assertEqual(storage.GALLERY.read_text(), '{}')

    def test_old_photo_folder_and_gallery(self):
        storage.LEGACY_PHOTOS.mkdir()
        storage.migrate_photo_folder()
        self.assertTrue(storage.PHOTOS.is_dir() and not storage.LEGACY_PHOTOS.exists())
        old = storage.LEGACY_GALLERY.with_name(storage.LEGACY_GALLERY.name + '.migrada')
        old.write_text('{}')
        storage.GALLERY.write_text('{}')
        storage.remove_migrated_gallery()
        self.assertTrue(old.exists())  # convertida agora: ainda é a segurança
        os.utime(old, (time.time() - 2 * storage.MIGRATED_KEEP,) * 2)
        storage.remove_migrated_gallery()
        self.assertFalse(old.exists())

    def test_old_samples_come_back_once(self):
        gallery, person = self.gallery(), random_person()
        ana = gallery.enroll([sample_of(person) for _ in range(3)], 'Ana')
        storage.SHARE.mkdir()
        storage.RESTORE.write_text(json.dumps({'items': [
            {'id': ana.id, 'prototypes': [with_similarity(ana.prototypes[0], 0.7).tolist()]}, {'id': 'FACE-SUMIU000', 'prototypes': [[1.0]]}]}))
        before = len(ana.prototypes)
        storage.restore_samples_from_share(gallery)
        self.assertEqual(len(ana.prototypes), before + 1)
        self.assertFalse(storage.RESTORE.exists())
        self.assertTrue(any('não existe mais' in line for line in self.logged))
        storage.RESTORE.write_text('estragado')
        storage.restore_samples_from_share(gallery)
        self.assertTrue(any('ignorado' in line for line in self.logged))

    def test_broken_files_go_back_to_the_defaults(self):
        for path, load, default in ((storage.SWITCHES, storage.load_switches, (True, {})),
                                    (storage.PREFS, storage.load_prefs, {}), (storage.LIGHT, storage.load_light_days, {})):
            for content in (None, '{estragado', '[]', b'\xff\xfe'):
                with self.subTest(path=path.name, content=content):
                    if content is not None:
                        path.write_bytes(content if isinstance(content, bytes) else content.encode())
                    self.assertEqual(load(), default)
        storage.save_light_days({'Sala': {'1': 2}})
        self.assertEqual(storage.load_light_days(), {'Sala': {'1': 2}})


class SupervisorTest(base.TempDataTest):
    def setUp(self):
        super().setUp()
        mock.patch.dict('os.environ', SUPERVISOR_TOKEN='x').start()
        self.get = mock.patch.object(supervisor.requests, 'get').start()
        self.post = mock.patch.object(supervisor.requests, 'post').start()

    def test_state_of_an_entity(self):
        self.get.return_value = mock.Mock(ok=True, **{'json.return_value': {'state': 'on'}})
        self.assertEqual(supervisor.ha_state('binary_sensor.x'), 'on')
        self.get.return_value.ok = False
        self.assertIsNone(supervisor.ha_state('binary_sensor.x'))
        self.get.side_effect = OSError('fora do ar')
        self.assertIsNone(supervisor.ha_state('binary_sensor.x'))

    def options(self, saved):
        self.get.return_value = mock.Mock(**{'json.return_value': {'data': {'options': saved}}})

    def test_only_the_old_format_is_converted(self):
        self.options({'threshold': 0.5})
        self.assertIsNone(supervisor.migrate_options({'threshold'}))
        self.post.assert_not_called()
        with mock.patch.object(supervisor, 'has_legacy_options', return_value=True), \
                mock.patch.object(supervisor, 'migrate_option_keys', return_value={'threshold': 0.5, 'sumiu': 1}):
            self.assertEqual(supervisor.migrate_options({'threshold'}), {'threshold': 0.5})
            self.assertEqual(self.post.call_args.kwargs['json'], {'options': {'threshold': 0.5}})
            self.post.side_effect = OSError('fora do ar')
            self.assertIsNone(supervisor.migrate_options({'threshold'}))  # segue com as que recebeu


class StateChangesTest(unittest.TestCase):
    """Avisos do HA pelo WebSocket, com um HA de mentira."""

    def setUp(self):
        mock.patch.dict('os.environ', SUPERVISOR_TOKEN='segredo').start()
        self.ws = mock.Mock()
        mock.patch.object(supervisor.websocket, 'create_connection', return_value=self.ws).start()
        self.addCleanup(mock.patch.stopall)

    def play(self, *answers):
        """Os estados recebidos até o HA de mentira acabar, e o erro que encerrou."""
        self.ws.recv.side_effect = [a if isinstance(a, Exception) else json.dumps(a) for a in answers]
        got = []
        try:
            for states in supervisor.ha_state_changes(['x', 'y']):
                got.append(states)
        except Exception as e:  # noqa: BLE001
            self.ws.close.assert_called_once()
            return got, type(e)
        self.fail('devia terminar com erro')

    def sent(self):
        return [json.loads(call.args[0]) for call in self.ws.send.call_args_list]

    LOGIN = ({'type': 'auth_required'}, {'type': 'auth_ok'}, {'id': 1, 'type': 'result', 'success': True})
    QUIET = supervisor.websocket.WebSocketTimeoutException('quieto')

    def test_current_states_then_changes(self):
        event = lambda **e: {'id': 1, 'type': 'event', 'event': e}  # noqa: E731
        got, _ = self.play(*self.LOGIN, event(a={'x': {'s': 'off', 'a': {}}}), event(c={'x': {'+': {'s': 'on'}}}),
                           event(c={'x': {'+': {'a': {'bateria': 1}}}}), event(r=['x']), ConnectionResetError())
        self.assertEqual(got, [{'x': 'off'}, {'x': 'on'}, {'x': None}])  # só o atributo mudou: nada a dizer
        self.assertEqual(self.sent(), [{'type': 'auth', 'access_token': 'segredo'},
                                       {'id': 1, 'type': 'subscribe_entities', 'entity_ids': ['x', 'y']}])

    def test_quiet_connection_is_checked(self):
        got, error = self.play(*self.LOGIN, self.QUIET, {'id': 2, 'type': 'pong'}, self.QUIET, self.QUIET)
        self.assertEqual((got, error), ([], supervisor.websocket.WebSocketTimeoutException))  # sem resposta: caiu
        self.assertEqual(self.sent()[2:], [{'id': 2, 'type': 'ping'}, {'id': 3, 'type': 'ping'}])

    def test_refused(self):
        self.assertEqual(self.play({'type': 'auth_required'}, {'type': 'auth_invalid'}), ([], ConnectionError))
        self.ws.close.reset_mock()
        self.assertEqual(self.play(*self.LOGIN[:2], {'type': 'result', 'success': False}), ([], ConnectionError))


class MotionSensorTest(unittest.TestCase):
    def setUp(self):
        self.logged = []
        patch = mock.patch.object(motion, 'log', self.logged.append)
        patch.start()
        self.addCleanup(patch.stop)

    def test_reads_in_the_background_and_warns_once(self):
        states = iter(['on', 'off', None, None, 'on', None])
        with mock.patch.object(motion.threading, 'Thread') as thread:
            sensor = motion.CameraMotion(['a', '', 'a'], read=lambda _e: next(states))
            motion.CameraMotion(['', ''])
        thread.assert_called_once()  # sem sensor nenhum, nem lê
        seen = []
        for _ in range(6):
            sensor.poll_once()
            seen.append(sensor.moving('a'))
        self.assertEqual(seen, [True, False, None, None, True, None])
        self.assertEqual(sum('indisponível' in line for line in self.logged), 2)  # uma vez por queda
        self.assertIsNone(sensor.moving('outra'))

    def sensor(self, changes, read=lambda _e: 'off'):
        with mock.patch.object(motion.threading, 'Thread'):
            return motion.CameraMotion(['a', 'b'], read=read, changes=changes)

    def test_the_ha_tells_every_change_without_polling(self):
        seen, asked = [], []

        def changes(entities):
            asked.append(entities)
            for states in ({'a': 'on'}, {'a': 'off'}, {'a': None}, {'b': 'on', 'outra': 'on'}):
                yield states
                seen.append((sensor.moving('a'), sensor.moving('b')))
            raise base.Stop

        sensor = self.sensor(changes, read=mock.Mock(side_effect=AssertionError('não devia perguntar')))
        with self.assertRaises(base.Stop):
            sensor._loop()
        self.assertEqual(asked, [['a', 'b']])
        self.assertEqual(seen, [(True, None), (False, None), (None, None), (None, True)])
        self.assertIsNone(sensor.moving('outra'))
        self.assertEqual(sum('sensor' in line.lower() and 'b indisponível' in line for line in self.logged), 1)

    def test_without_the_events_it_polls_and_tries_again(self):
        clock, calls = [0.0], []

        def changes(_entities):
            calls.append(clock[0])
            if len(calls) == 3:
                yield {'a': 'on', 'b': 'off'}
                self.assertTrue(sensor.moving('a'))
                raise base.Stop
            raise OSError('fora do ar')

        sensor = self.sensor(changes)
        sleep = lambda s: clock.__setitem__(0, clock[0] + s)  # noqa: E731
        with mock.patch.object(motion.time, 'sleep', sleep), \
                mock.patch.object(motion.time, 'monotonic', lambda: clock[0]), self.assertRaises(base.Stop):
            sensor._loop()
        self.assertEqual(calls, [0.0, motion.EVENTS_RETRY, 2 * motion.EVENTS_RETRY])
        self.assertFalse(sensor.moving('b'))  # lido enquanto isso
        self.assertEqual(sum('sem os avisos' in line for line in self.logged), 1)  # uma vez por queda


class PanelImageTest(unittest.TestCase):
    def test_gallery_grid(self):
        jpeg = cv2.imencode('.jpg', np.full((50, 50, 3), 200, np.uint8))[1].tobytes()
        entries = [('Ana', 'FACE-1', jpeg), ('Desconhecido (FACE-2)', 'FACE-2', None)]
        image = cv2.imdecode(np.frombuffer(app_module.gallery_panel(entries * 3), np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(image.shape, (2 * 304, 4 * 240, 3))
        self.assertGreater(image[120, 120].mean(), 150)  # a foto
        self.assertTrue(app_module.gallery_panel([]))


if __name__ == '__main__':
    unittest.main()
