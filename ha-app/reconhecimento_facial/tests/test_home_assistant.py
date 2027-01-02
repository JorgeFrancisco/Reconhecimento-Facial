"""Camada do Home Assistant: comandos, lista do painel, arquivos do App, Supervisor e sensor de movimento."""

import json
import time
import types
import unittest
from unittest import mock

import numpy as np

from adapters.homeassistant import __main__ as app_module
from adapters.homeassistant import motion, storage, supervisor
from adapters.homeassistant import mqtt as mqtt_module
from adapters.homeassistant.tasks import Tasks
from facerec.config import CameraConfig, Settings
from facerec.confirm import REARM, Confirmation, _Visit
from facerec.engine import FaceView
from facerec.i18n import translated
from facerec.gallery import Gallery, NewerGalleryError
from facerec.gallery.sample import SampleInfo, sample_rows, with_info

from tests import test_robustness as base
from tests.helpers import FakeFace, random_person, sample_of, with_similarity


def message(topic: str, text: str):
    return types.SimpleNamespace(topic=topic, payload=text.encode())


class SampleRowsTest(unittest.TestCase):
    def test_missing_measures(self):
        [row] = sample_rows([with_info(random_person(), SampleInfo('Sala'))], [])
        self.assertEqual((row['ambiente'], row['data'], row['qualidade'], row['lateral']), ('Sala', None, None, None))


class CommandsTest(base.AppTest):
    def setUp(self):
        super().setUp()
        self.pub, self.cli = self.app.pub, mock.Mock()

    def send(self, command: str, text: str = 'PRESS') -> dict:
        """Comando vindo do HA; devolve o que o App publicou de volta, por tópico."""
        self.cli.reset_mock()
        self.pub._handle_message(self.cli, message(f'{self.pub.base}/{command}', text))
        return {c.args[0].removeprefix(f'{self.pub.base}/'): c.args[1] for c in self.cli.publish.call_args_list}

    def test_camera_and_time_of_each_task_are_kept(self):
        tasks = self.app.tasks
        tasks.choose_room('Quarto')
        tasks.choose_guided(45, True)
        tasks.choose_photo('abc')  # tempo inválido: fica o anterior
        self.assertEqual(storage.load_prefs(), {'guided_room': 'Quarto', 'guided_seconds': 45, 'record_guided': True,
                                               'photo_swap_seconds': 120})
        again = Tasks(['Sala', 'Quarto'])  # App reiniciado
        self.assertEqual((again.room, again.guided_seconds, again.photo_seconds, again.record_guided),
                         ('Quarto', 45, 120, True))
        self.assertEqual(Tasks(['Sala']).room, 'Sala')  # a câmera escolhida foi removida

    def test_general_switch_closes_every_camera_and_survives_a_restart(self):
        self.app.sync_video(self.app.rooms[0])
        self.assertEqual(self.send('geral/set', 'OFF'), {'geral/estado': 'OFF'})
        self.app.sync_video(self.app.rooms[0])
        self.assertFalse(self.app.rooms[0].on)
        self.assertFalse(storage.load_switches()[0])

    def test_switches_of_a_room(self):
        room = self.app.rooms[0].entities
        for command, attr in (('ligado', 'enabled'), ('confirmar', 'confirm_on')):
            for text in ('ON', 'OFF'):
                with self.subTest(command=command, text=text):
                    self.assertTrue(room.on_message(self.cli, f'{room.base}/{command}/set', text))
                    self.assertEqual(getattr(room, attr), text == 'ON')
                    self.assertEqual(self.cli.publish.call_args.args[:2], (f'{room.base}/{command}/estado', text))
        self.cli.reset_mock()
        for switch in mqtt_module.SWITCHES:
            if not switch.entity:  # só na página do App: o HA não manda nem recebe
                room.turn(switch, True, self.cli)
                room.turn(switch, False, self.cli)
                self.assertFalse(room.on_message(self.cli, f'{room.base}/{switch.command}/set', 'ON'))
        self.cli.publish.assert_not_called()
        self.assertFalse(room.on_message(self.cli, f'{room.base}/outro/set', 'ON'))
        self.assertEqual(storage.load_switches(), (True, {'rooms_off': {room.slug}, 'photos_off': {room.slug}, 'confirm_off': {room.slug},
                                                          'motion_off': {room.slug}}))
        self.assertFalse(mqtt_module.Publisher([room.camera]).rooms[0].confirm_on)  # vale depois de reiniciar

    def test_angle_switch_starts_off_and_reaches_only_its_room(self):
        first, second = self.app.rooms[:2]
        self.app.sync_room(first)
        self.assertFalse(first.entities.angle_on or first.engine.measure_angle)
        first.entities.turn(next(s for s in mqtt_module.SWITCHES if s.command == 'angulo'), True)
        for room in (first, second):
            self.app.sync_room(room)
        self.assertEqual((first.engine.measure_angle, second.engine.measure_angle), (True, False))
        again = mqtt_module.Publisher([first.camera, second.camera])  # vale depois de reiniciar
        self.assertEqual([r.angle_on for r in again.rooms], [True, False])

    def test_live_angle(self):
        room = self.app.rooms[0]

        def now(faces=(), connected=True):
            with mock.patch.object(type(room), 'connected', connected), \
                    mock.patch.object(room.engine, 'angles_now', return_value=list(faces)):
                self.app.publish_angle(room)
            return room.entities.angle_now

        room.open()
        self.assertEqual(now(['Ana, virado (30°)']), 'Desligado')
        room.entities.angle_on = True
        self.assertEqual(now(), 'Nenhum rosto')
        self.assertEqual(now(['Ana, virado (30°)', 'Bia, de frente (5°)']), 'Ana, virado (30°); Bia, de frente (5°)')
        self.assertEqual(now(connected=False), 'Sem câmera')

    def test_unknown_command_is_ignored(self):
        self.assertEqual(self.send('nao/existe'), {})

    def test_progress_of_the_tasks_reaches_the_page(self):
        with mock.patch.object(self.app.hub, 'tick', return_value='juntando'), \
                mock.patch.object(self.app.hub.photo_swap, 'tick', return_value='trocando'), \
                mock.patch.object(self.app.hub, 'suggested_name', return_value='Ana'):
            self.app.tick_commands()
        self.assertEqual((self.app.tasks.guided_text, self.app.tasks.photo_text, self.app.tasks.enroll_name), ('juntando', 'trocando', 'Ana'))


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
        self.confirmer._confirmed[identity.id] = _Visit(found, now, now, np.zeros(1))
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

    def proofs(self, **room) -> dict[str, str]:
        now = time.time()
        self.room.engine.presence.seen = {i.name or self.app.gallery.display_name(i): now for i in self.app.gallery.identities}
        self.sent(**room)
        return self.room.entities.proofs

    def test_the_card_of_each_person_says_if_it_is_confirmed(self):
        bia = self.app.gallery.enroll([sample_of(random_person())], 'Bia')
        self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)], 'Caio')
        self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)])  # um visitante: nada aparece
        self.confirm(self.ana, 0.9)
        self.confirmer._tell(bia.id, 'rosto_pequeno', time.time())
        self.assertEqual(self.proofs(), {'Ana': 'Identidade confirmada', 'Bia': 'Identidade não confirmada: longe da câmera', 'Caio': 'Identidade não confirmada'})
        self.assertEqual({name: translated(text, 'en') for name, text in self.room.entities.proofs.items()},
                         {'Ana': 'Identity confirmed', 'Bia': 'Identity not confirmed: far from the camera', 'Caio': 'Identity not confirmed'})
        for photos in (True, False):
            self.room.entities.photo_on, self.room.entities.mesh_on, self.room.list_key = photos, False, None
            self.room.names = ['Ana', 'Bia']
            self.app.publish_list(self.room, types.SimpleNamespace(known=['Ana', 'Bia'], unknown=[], unidentified=False, left={'Ana': 'agora'}))
            self.assertEqual([c['notes'][-1] for c in self.app.people_in(self.room.camera.slug)], ['Identidade confirmada', 'Identidade não confirmada: longe da câmera'])
        self.assertEqual(self.proofs(connected=False), {})
        self.confirmer.turn(False)
        self.assertEqual(self.proofs(), {})

    def test_the_countdown_says_why_and_shows_only_when_not_renewed(self):
        self.confirm(self.ana, 0.9)
        visit = self.confirmer._confirmed[self.ana.id]
        for seen, proved, text in ((0.5, 2.2, 'Identidade confirmada'), (3.5, 3.5, 'Identidade confirmada, termina em 00:07: fora de vista'),
                                   (0.5, 12.5, 'Identidade confirmada, termina em 00:18: sem nova prova de vida'),  # à vista, mas de lado ou longe
                                   (5.5, 28.5, 'Identidade confirmada, termina em 00:02: sem nova prova de vida')):  # o que vier primeiro
            now = time.time()
            visit.seen, visit.proved = now - seen, now - proved
            self.assertEqual(self.proofs(), {'Ana': text})
        visit.seen, visit.proved = time.time(), time.time() - 31
        self.confirmer._drop_expired(time.time())
        self.assertEqual(self.proofs(), {'Ana': 'Identidade não confirmada: sem prova de vida recente'})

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
        (self.dir / 'switches.json').write_text('{"all_on": true, "rooms_off": [], "photos_off": ["sala", "outra"]}', encoding='utf-8')
        storage.database().set(files_converted=None)
        storage._open.clear()
        self.assertEqual(storage.load_switches(), (True, {'photos_off': {'sala'}}))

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
        self.room.frame = np.full((480, 640, 3), 120, np.uint8)

    def publish(self, *views, known=(), unknown=(), left=None):
        self.room.faces, self.room.faces_at = list(views), time.monotonic()
        self.room.list_key = None
        self.app.publish_list(self.room, types.SimpleNamespace(known=list(known), unknown=list(unknown), unidentified=False, left=left or {}))
        return self.room.entities.listed

    def view(self, **kwargs):
        ana = self.app.gallery.identities[0]
        return FaceView(FakeFace(100, 100), **{'title': 'Ana', 'detail': '', 'sim': 0.8, 'known': True, 'track_id': 1,
                                               'identity_id': ana.id, **kwargs})

    def stranger(self, **kwargs):
        return self.view(title='Desconhecido', detail='4 amostras', known=False, identity_id=None, **kwargs)

    def test_person_with_and_without_the_mesh(self):
        ana = self.app.gallery.identities[0]
        listed = self.publish(self.view(), known=['Ana'])
        self.assertEqual([(c['name'], c['id'], c['notes']) for c in listed.cards], [('Ana', ana.id, ['Na imagem agora'])])
        self.assertEqual(listed.live, [None])
        self.room.entities.mesh_on = True
        with mock.patch.object(app_module, 'load_mesher') as load:  # nenhuma página aberta: nada é desenhado
            self.assertEqual(self.publish(self.view(), known=['Ana']).live, [None])
        load.assert_not_called()
        self.app.panel.asked_at[self.room.camera.slug] = time.monotonic()
        mesher = mock.Mock(**{'predict.return_value': [types.SimpleNamespace(landmarks=np.zeros((478, 3)))]})
        with mock.patch.object(app_module, 'load_mesher', return_value=(mesher, mock.Mock())) as load:
            listed = self.publish(self.view(), self.stranger(), known=['Ana'])
            self.publish(self.view(), known=['Ana'])
        load.assert_called_once()
        self.assertEqual(listed.cards[0]['notes'], ['Na imagem agora', 'Semelhança 0,80, rosto 120 px'])
        self.assertIsNotNone(listed.live[0])
        self.assertEqual((listed.cards[1]['name'], listed.cards[1]['id']), ('Desconhecido', '4 amostras'))
        listed = self.publish(known=['Ana'], left={'Ana': '00:12'})
        self.assertEqual((listed.cards[0]['notes'], listed.live), (['Fora de vista, sai em 00:12'], [None]))

    def test_new_person_appears_only_with_the_offer_open(self):
        new, view = app_module.NEW_PERSON, self.stranger(new_person=True)
        self.assertEqual(self.publish(view, unknown=[new]).cards, [])
        self.app.hub.enrollment.candidate = types.SimpleNamespace(photo=None)
        self.app.hub.enrollment.active = True
        self.assertEqual([c['name'] for c in self.publish(view, unknown=[new]).cards], ['Pessoa nova'])

    def test_visitor_is_not_shown_as_a_name(self):
        visitor = self.app.gallery.enroll([sample_of(random_person()) for _ in range(8)])
        [card] = self.publish(unknown=[self.app.gallery.display_name(visitor)]).cards
        self.assertEqual((card['name'], card['id'], card['color']), ('Visitante', visitor.id, '#969696'))

    def test_same_list_is_made_again_only_from_time_to_time(self):
        first = self.publish(known=['Ana'])
        ana = types.SimpleNamespace(known=['Ana'], unknown=[], unidentified=False, left={})
        self.app.publish_list(self.room, ana)
        self.assertIs(self.room.entities.listed, first)
        self.room.list_sent_at -= app_module.LIST_RESEND  # tira o rosto ao vivo de quem saiu da imagem
        self.app.publish_list(self.room, ana)
        self.assertIsNot(self.room.entities.listed, first)

    def test_no_list_with_the_photo_and_the_mesh_off(self):
        self.publish(known=['Ana'])
        entities, ana = self.room.entities, types.SimpleNamespace(known=['Ana'], unknown=[], unidentified=False, left={})
        entities.photo_on = False
        self.app.publish_list(self.room, ana)
        self.assertIsNone(entities.listed)
        for switch in ('photo_on', 'mesh_on'):  # qualquer um dos dois traz a lista de volta na hora
            with self.subTest(switch), mock.patch.object(entities, switch, True):
                self.app.publish_list(self.room, ana)
                self.assertEqual([c['name'] for c in entities.listed.cards], ['Ana'])

    def test_panel_boxes_only_with_the_switch_on(self):
        self.detector.faces = [FakeFace(64, 48, 96)]
        self.recognizer.embeddings = {64 + 96 * 0.3: self.ana}
        self.room.entities.marks_on = False
        self.app.process_room(self.room)
        self.assertEqual(self.room.entities.boxes, [])
        self.room.entities.marks_on, self.room.engine._last_detection = True, 0.0
        self.app.process_room(self.room)
        self.assertEqual(self.room.entities.boxes, [[10.0, 10.0, 15.0, 20.0]])


class StartTest(base.TempDataTest):
    def setUp(self):
        super().setUp()
        mock.patch.object(storage, 'DATA', self.dir).start()

    def gallery(self) -> Gallery:
        store = storage.people()
        return Gallery(store, store.photos)

    def test_options_converted_from_the_old_format_win(self):
        (self.dir / 'options.json').write_text(json.dumps({'threshold': 0.5, 'cameras': [{'room': 'Sala', 'source': 'x'}]}))
        with mock.patch.object(app_module, 'migrate_options', return_value=None):
            self.assertEqual(app_module.load_settings().threshold, 0.5)
        with mock.patch.object(app_module, 'migrate_options', return_value={'threshold': 0.42}):
            (self.dir / 'app.db').unlink()  # a página ainda não tem ajustes próprios
            storage._open.clear()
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

    def test_old_photo_folder(self):
        storage.LEGACY_PHOTOS.mkdir()
        storage.migrate_photo_folder()
        self.assertTrue(storage.PHOTOS.is_dir() and not storage.LEGACY_PHOTOS.exists())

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


if __name__ == '__main__':
    unittest.main()
