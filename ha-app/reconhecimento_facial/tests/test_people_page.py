"""Aba Pessoas da página do App, com o App montado de verdade (câmera, modelos e broker falsos)."""

import http.client
import json
import time
import unittest
from unittest import mock

from adapters.homeassistant.people import NEW, Refused
from facerec.enrollment import Candidate
from facerec.gallery.suspects import Strong
from facerec.presence import Presence
from tests.helpers import random_person, sample_of
from tests.test_robustness import AppTest


class PeoplePageTest(AppTest):
    def setUp(self):
        super().setUp()
        self.page, self.gallery = self.app.panel.gallery, self.app.gallery
        self.who = self.gallery.by_name('Ana').id
        self.visitor = self.gallery.enroll([sample_of(random_person()) for _ in range(3)], None)

    def do(self, action, **request):
        return self.page.command({'action': action, **request})

    def test_the_gallery_and_the_record_of_each_person(self):
        shown = json.loads(json.dumps(self.page.overview()))
        self.assertEqual([(p['name'], p['id']) for p in shown['people']], [('Ana', self.who), ('Visitante', self.visitor.id)])
        self.assertIn('Último reconhecimento: Nunca', shown['people'][0]['lines'])
        self.assertEqual((shown['offer'], shown['suspects'], shown['suspended'], shown['pairs']), (None, [], [], []))
        ana, visitor = (json.loads(json.dumps(self.page.person(i))) for i in (self.who, self.visitor.id))
        self.assertEqual((ana['rename'], ana['delete']['typed'], ana['known']), ('Ana', True, None))
        self.assertEqual((visitor['rename'], visitor['delete']['typed'], [p['id'] for p in visitor['known']['people']]), ('', False, [self.who]))
        self.assertEqual(sum(int(n) for row in ana['angles']['rows'] for n in row[1:]), len(self.gallery.get(self.who).all_prototypes))
        self.assertTrue(all(len(row) == len(ana['samples']['head']) for row in ana['samples']['rows']))
        with self.assertRaises(Refused):
            self.page.person('FACE-00000000')

    def test_rename_and_delete_only_with_the_name_typed(self):
        self.assertIn('se chama Bia', self.do('rename', id=self.who, name='Bia')['message'])
        kept = self.do('delete', id=self.who, name='Ana')
        self.assertEqual((kept['gone'], 'Nada foi apagado' in kept['message']), (False, True))
        self.assertTrue(self.do('delete', id=self.who, name='Bia')['gone'])
        self.assertIsNone(self.gallery.get(self.who))
        with self.assertRaises(Refused):
            self.do('rename', id=self.who, name='Ana')

    def test_invalid_requests_are_refused(self):
        for request in ([], None, {}, {'action': 'x'}, {'action': 'delete', 'id': 5}, {'action': 'delete', 'id': ''},
                        {'action': 'guided_start', 'id': self.who, 'room': 'nada', 'seconds': 30}):
            with self.subTest(request=request), self.assertRaises(Refused):
                self.page.command(request)

    def test_guided_enrollment_from_the_page(self):
        with mock.patch.object(self.app, '_film') as film:
            self.do('guided_start', id=self.who, room='quarto', seconds=45, record=True)
        film.assert_called_once()
        self.app.tick_commands()
        capture = self.app.hub.guided.capture
        self.assertEqual((capture.identity.id, self.app.tasks.room, self.app.tasks.guided_seconds), (self.who, 'Quarto', 45))
        mine, other = (self.page.person(i)['tasks'][0] for i in (self.who, self.visitor.id))
        self.assertEqual(([b['action'] for b in mine['buttons']], mine['running']), (['guided_stop', 'guided_cancel'], True))
        camera = self.page.person(self.visitor.id)['camera']  # a mesma câmera em todas as fichas, presa enquanto houver tarefa
        self.assertEqual((camera['room'], camera['locked'], [r['slug'] for r in camera['rooms']]), ('quarto', True, ['sala', 'quarto']))
        with self.assertRaisesRegex(Refused, 'em andamento'):
            self.do('room', room='sala')
        self.assertTrue(mine['left'] and mine['status'])
        self.assertEqual((other['buttons'], other['busy'], other['status']), ([], 'Em andamento para Ana', ''))
        self.do('guided_cancel', id=self.who)
        self.assertIsNone(self.app.hub.guided.capture)
        self.do('room', room='sala')
        self.assertEqual((self.app.tasks.room, self.page.person(self.who)['camera']['locked']), ('Sala', False))
        self.assertEqual([b['action'] for b in self.page.person(self.who)['tasks'][0]['buttons']], ['guided_start'])
        with mock.patch.object(self.app.video, 'kept', return_value=[(self.who, time.time())]):
            self.assertIn('video_delete', [b['action'] for b in self.page.person(self.who)['tasks'][0]['buttons']])
        with mock.patch.object(self.app.video, 'forget', return_value=True) as forget:
            self.assertIn('apagado', self.do('video_delete', id=self.who)['message'])
        forget.assert_called_once_with(self.who)

    def test_photo_swap_from_the_page(self):
        self.gallery.photos.write(self.who, b'jpeg')
        self.assertEqual(self.page.photo(self.who), b'jpeg')
        self.gallery.get(self.who).photo_score = 444.88
        fact = self.page.person(self.who)['facts'][-1]
        self.assertEqual(fact['value'], 'Boa, nota 444')
        self.assertIn('Aceitável: de 120 a 399', fact['tip'])
        self.do('photo_start', id=self.who, room='sala', seconds=20)
        self.app.tick_commands()
        task = self.page.person(self.who)['tasks'][1]
        self.assertEqual((task['running'], task['seconds'], self.app.tasks.room), (True, 20, 'Sala'))
        self.do('photo_cancel', id=self.who)
        self.assertFalse(self.app.hub.photo_swap.active)
        self.do('photo_start', id=self.who, room='sala', seconds=20)
        self.do('photo_stop', id=self.who)
        self.assertFalse(self.app.hub.photo_swap.active)

    def offer(self):
        person = random_person()
        enrollment = self.app.hub.enrollment
        enrollment.candidate = Candidate(1, time.time(), Presence(20), samples=[sample_of(person) for _ in range(12)], qualities=[0.9] * 12,
                                         photo=b'jpeg', photo_score=90.0, offered=True)
        enrollment.active = True
        return enrollment

    def test_a_new_person_is_enrolled_only_with_the_photo_that_was_shown(self):
        self.offer()
        shown = self.page.overview()['offer']
        self.assertEqual((self.page.photo(NEW), shown['key']), (b'jpeg', self.page.overview()['offer']['key']))
        self.offer()  # chegou outra pessoa entre ver a foto e apertar o botão
        with self.assertRaises(Refused):
            self.do('enroll', name='Bia', offer=shown['key'])
        with self.assertRaises(Refused):
            self.do('enroll', name='Bia', offer='')
        self.do('enroll', name='Bia', offer=self.page.overview()['offer']['key'])
        self.assertIsNotNone(self.gallery.by_name('Bia'))
        self.assertIsNone(self.page.overview()['offer'])
        with self.assertRaises(Refused):
            self.page.photo(NEW)

    def test_the_new_person_is_someone_registered(self):
        for keep, more in ((False, 0), (True, 1)):
            with self.subTest(keep=keep):
                self.offer()
                shown, before = self.page.overview()['offer'], len(self.gallery.get(self.who).all_prototypes)
                self.assertEqual([p['id'] for p in shown['known']['people']], [self.who])
                with self.assertRaises(Refused):
                    self.do('new_was_person', person=self.who, offer='outra', keep=keep)
                self.assertIn('Escolha a pessoa', self.do('new_was_person', person='', offer=shown['key'], keep=keep)['message'])
                with mock.patch.object(self.gallery, '_screen', lambda who, embs: [Strong('sem evidência')] * len(embs)), \
                        mock.patch('facerec.enrollment.MIN_PHOTO_SCORE', 0.0):
                    self.assertIn('Ana', self.do('new_was_person', person=self.who, offer=shown['key'], keep=keep)['message'])
                self.assertEqual(len(self.gallery.get(self.who).all_prototypes) > before, bool(more))
                self.assertIsNone(self.page.overview()['offer'])

    def test_whoever_waits_for_a_name_stays_in_the_first_tab(self):
        waiting = lambda: self.app.panel.status()['waiting']  # noqa: E731
        self.assertEqual((waiting()['open'], waiting()['more']), (self.visitor.id, ''))
        self.offer()
        self.assertEqual((waiting()['open'], waiting()['photo_id'], waiting()['more']), ('', NEW, 'Mais 1 visitante sem nome na aba Pessoas'))
        self.app.hub.enrollment.close('')
        self.assertEqual(waiting()['open'], self.visitor.id)
        self.do('was_person', id=self.visitor.id, person=self.who, keep=False)
        self.assertIsNone(waiting())

    def test_a_person_still_being_collected_is_not_offered(self):
        self.offer().active = False
        self.assertIsNone(self.page.overview()['offer'])

    def test_suspended_samples_and_alike_pairs(self):
        ana = self.gallery.get(self.who)
        before = len(ana.prototypes)
        self.gallery.suspend([(self.who, False, ana.prototypes[0], Strong('', 'Bia', ('muito parecida',)))])
        item, = self.page.overview()['suspended']
        self.assertIn('Ana: parece Bia', item['lines'])
        self.assertIn('restaurada', self.do('restore', choice=item['choice'])['message'])
        self.assertEqual((len(ana.prototypes), self.page.overview()['suspended']), (before, []))
        bia = self.gallery.enroll([sample_of(random_person()) for _ in range(3)], 'Bia')
        self.gallery.set_different((self.who, bia.id), True)
        pair, = self.page.overview()['pairs']
        self.assertEqual(pair['action'], 'undo_different')
        self.do('undo_different', choice=pair['choice'])
        self.assertEqual(self.page.overview()['pairs'], [])
        self.assertIn('escolha um par', self.do('different', choice=pair['choice'])['message'])

    def test_suspects_are_shown_with_the_reason(self):
        self.app.hub.suspects.alerts = {'x': {'id': self.who, 'pessoa': 'Ana', 'tipo': 'parece outra pessoa', 'parece': 'Bia', 'evidencias': ['motivo'],
                                              'amostras': [{'amostra': 'a'}], 'desde': 1.0, 'atencao': 'cuidado'}}
        item, = self.page.overview()['suspects']
        self.assertEqual((item['title'], item['lines'][:3]), (f'Ana ({self.who})', ['parece outra pessoa: Bia', 'motivo', 'cuidado']))

    def test_the_addresses_of_the_page(self):
        server = self.app.panel.start(('127.0.0.1', 0), '127.0.0.1')
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.offer()
        with mock.patch.object(self.app.panel, 'ask', lambda job: job()):
            def ask(method, path, body=None):
                link = http.client.HTTPConnection('127.0.0.1', server.server_address[1], timeout=10)
                self.addCleanup(link.close)
                link.request(method, path, body, {'Content-Type': 'application/json', 'X-Remote-User-Groups': 'system-admin'})
                answer = link.getresponse()
                return answer.status, answer.read()

            self.assertEqual(len(json.loads(ask('GET', '/api/people')[1])['people']), 2)
            self.assertEqual(json.loads(ask('GET', f'/api/person?id={self.who}')[1])['name'], 'Ana')
            self.assertEqual(ask('GET', f'/api/photo?id={NEW}'), (200, b'jpeg'))
            self.assertEqual(ask('GET', '/api/photo?id=../x')[0], 409)
            done = ask('POST', '/api/person', json.dumps({'action': 'rename', 'id': self.who, 'name': 'Bia'}))
            self.assertEqual((done[0], json.loads(done[1])['gone']), (200, False))
            self.app.panel.gallery = None
            self.assertEqual(ask('GET', '/api/people')[0], 409)


if __name__ == '__main__':
    unittest.main()
