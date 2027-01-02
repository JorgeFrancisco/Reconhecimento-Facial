"""Aba Pessoas da página do App, com o App montado de verdade (câmera, modelos e broker falsos)."""

import http.client
import json
import time
import unittest
from pathlib import Path
from unittest import mock

from adapters.homeassistant import storage
from adapters.homeassistant.people import NEW, Refused, short_count
from facerec.gallery import Identity
from facerec.enrollment import Candidate
from facerec.gallery import Gallery
from facerec.gallery.suspects import Strong, fingerprint
from facerec.presence import Presence
from tests.helpers import random_person, sample_of, with_similarity
from tests.test_robustness import AppTest


class PeoplePageTest(AppTest):
    def setUp(self):
        super().setUp()
        self.page, self.gallery = self.app.panel.gallery, self.app.gallery
        self.who = self.gallery.by_name('Ana').id
        self.visitor = self.gallery.enroll([sample_of(random_person()) for _ in range(3)], None)

    def do(self, action, **request):
        return self.page.command({'action': action, **request})

    def test_the_count_is_short_only_on_the_page(self):
        for number, text in ((0, '0'), (68, '68'), (999, '999'), (1000, '1 mil'), (1099, '1 mil'), (3600, '3,6 mil'), (3690, '3,6 mil'),
                             (13200, '13,2 mil'), (999_999, '999,9 mil'), (1_000_000, '1 milhão'), (1_250_000, '1,2 milhão'),
                             (2_000_000, '2 milhões'), (12_340_000, '12,3 milhões')):
            with self.subTest(number=number):
                self.assertEqual(short_count(number), text)
        ana = self.app.gallery.by_name('Ana')
        ana.recognitions = 3690
        facts = {f['label']: f['value'] for f in self.page.person(ana.id)['facts']}
        self.assertEqual((facts['Reconhecimentos'], ana.recognitions), ('3,6 mil', 3690))

    def test_the_gallery_and_the_record_of_each_person(self):
        shown = json.loads(json.dumps(self.page.overview()))
        self.assertEqual([(p['name'], p['id']) for p in shown['people']], [('Ana', self.who), ('Visitante', self.visitor.id)])
        self.assertIn('Último reconhecimento: Nunca', shown['people'][0]['lines'])
        self.assertEqual((shown['offer'], shown['suspects'], shown['suspended'], shown['pairs']), (None, [], [], []))
        ana, visitor = (json.loads(json.dumps(self.page.person(i))) for i in (self.who, self.visitor.id))
        self.assertEqual((ana['rename'], ana['delete']['typed'], ana['who']), ('Ana', True, None))
        self.assertEqual((visitor['rename'], visitor['delete']['typed'], [p['id'] for p in visitor['who']['options']]), ('', False, [self.who, 'nova']))
        self.assertEqual(sum(int(n) for row in ana['angles']['rows'] for n in row[1:]), len(self.gallery.get(self.who).all_prototypes))
        self.assertTrue(all(len(row) == len(ana['samples']['head']) for row in ana['samples']['rows']))
        with self.assertRaises(Refused):
            self.page.person('FACE-00000000')

    def test_a_large_gallery_is_searched_and_shown_in_parts(self):
        shown = self.page.overview()
        self.assertEqual((shown['search'], shown['total'], shown['more']), ('', '', None))  # cabe tudo: sem busca
        names = ['João', 'joana', *(f'Pessoa {n:03}' for n in range(130))]
        self.gallery.identities.extend(Identity(f'FACE-{n:08X}', [sample_of(random_person())], name=name) for n, name in enumerate(names, 0xA00))
        shown = self.page.overview()
        self.assertEqual((len(shown['people']), shown['total'], shown['more']['limit']), (60, 'Mostrando 60 de 134 pessoas', 120))
        self.assertEqual([p['name'] for p in shown['people'][:3]], ['Ana', 'joana', 'João'])
        everyone = self.page.overview(limit='180')
        self.assertEqual((len(everyone['people']), everyone['total'], everyone['more']), (134, '134 pessoas', None))
        self.assertEqual(everyone['people'][-1]['name'], 'Visitante')  # no fim
        for search, found in (('joao', ['João']), (' JOA ', ['joana', 'João']), ('face-00000a02', ['Pessoa 000']), ('ninguém', [])):
            with self.subTest(search=search):
                self.assertEqual([p['name'] for p in self.page.overview(search)['people']], found)
        self.assertEqual(self.page.overview('ninguém')['empty'], 'Nenhuma pessoa encontrada')
        for limit in ('-1', 'x', '9' * 30, '²'):
            self.assertEqual(len(self.page.overview(limit=limit)['people']), 60)
        self.gallery.by_name('João').name = 'Zeca'
        self.assertEqual((self.page.overview('joao')['people'], len(self.page.overview('zeca')['people'])), ([], 1))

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
        with mock.patch.object(self.app.video, 'kept', return_value=(Path(f'{self.who}.mp4'), time.time())):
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
        for key in (shown['key'], ''):
            with self.assertRaises(Refused):
                self.do('identify', offer=key)
        self.assertEqual(len(self.gallery.identities), 2)
        ident = self.do('identify', offer=self.page.overview()['offer']['key'])['open']
        self.assertEqual((self.page.overview()['offer']['open'], self.app.panel.status()['waiting']['open']), (ident, ident))
        self.assertEqual(self.do('identify', offer=self.page.overview()['offer']['key'])['open'], ident)  # de novo: não guarda outro
        with self.assertRaisesRegex(Refused, 'já está na galeria'):
            self.do('name_visitor', id=ident, name='ana')
        self.assertIn('Digite', self.do('name_visitor', id=ident, name=' ')['message'])
        self.assertIn('Bia', self.do('name_visitor', id=ident, name='Bia')['message'])
        self.assertEqual(self.gallery.by_name('Bia').id, ident)
        with self.assertRaisesRegex(Refused, 'já tem nome'):
            self.do('name_visitor', id=ident, name='Caio')
        self.assertIsNone(self.page.overview()['offer'])
        with self.assertRaises(Refused):
            self.page.photo(NEW)

    def test_a_new_person_without_enough_images_is_not_kept(self):
        for change in ({'photo': None}, {'qualities': [0.0] * 12}):
            with self.subTest(change=list(change)):
                candidate = self.offer().candidate
                for name, value in change.items():
                    setattr(candidate, name, value)
                with self.assertRaisesRegex(Refused, 'Ainda não há'):
                    self.do('identify', offer=self.page.overview()['offer']['key'])
                self.assertEqual(len(self.gallery.identities), 2)

    def test_a_visitor_out_of_sight_gets_a_name(self):
        self.assertIn('se chama Bia', self.do('name_visitor', id=self.visitor.id, name='Bia')['message'])
        self.assertIsNone(self.page.person(self.visitor.id)['who'])

    def test_saying_who_the_visitor_is_moves_the_files_and_ends_the_folder(self):
        face = random_person()
        cleo = self.gallery.enroll([with_similarity(face, 0.72) for _ in range(6)], 'Cleo')
        visitor = self.gallery.enroll([with_similarity(face, 0.72) for _ in range(4)])
        self.gallery.save_photo(visitor, b'foto do visitante', 300.0)
        self.gallery.save(force=True)
        folder = self.gallery.store.folder

        def stored(who) -> set[str]:
            return {c for c, in self.gallery.store.samples.rows('SELECT code FROM samples WHERE person_id = ?', (who.id,))}
        mine, arriving = stored(cleo), stored(visitor)
        for keep in (False, True):
            with self.subTest(keep=keep):
                if keep:
                    visitor = self.gallery.enroll([with_similarity(face, 0.72) for _ in range(4)])
                    self.gallery.save_photo(visitor, b'foto do visitante', 300.0)
                    self.gallery.save(force=True)
                    arriving = stored(visitor)
                answer = self.do('was_person', id=visitor.id, person=cleo.id, keep=keep)
                self.assertIn('era Cleo', answer['message'])
                self.assertFalse((folder / visitor.id).exists())
                self.assertEqual(stored(cleo), mine | arriving if keep else mine)
                self.assertEqual((folder / cleo.id / 'photo.jpg').exists(), keep)
                again = Gallery(storage.people(), storage.people().photos)  # o App reiniciando
                self.assertEqual({fingerprint(e) for e in again.by_name('Cleo').all_prototypes}, mine | arriving if keep else mine)
                self.assertIsNone(again.get(visitor.id))

    def test_who_is_it_shows_the_most_alike_and_searches_the_others(self):
        face = random_person()
        self.gallery.identities.extend(Identity(f'FACE-{n:08X}', [sample_of(random_person())], name=f'Pessoa {n:03}') for n in range(100))
        near = self.gallery.enroll([sample_of(face) for _ in range(3)], 'João')
        visitor = self.gallery.enroll([sample_of(face) for _ in range(3)])
        asked = self.page.person(visitor.id)['who']
        self.assertEqual((len(asked['options']), asked['options'][0]['id'], asked['selected']), (61, near.id, near.id))
        self.assertEqual((asked['search'], asked['total']), ('Buscar por nome ou ID', 'Mostrando as 60 mais parecidas de 102'))
        for text, names, total in (('joao', ['João'], 'Encontradas: 1'), ('PESSOA 09', [f'Pessoa 09{n}' for n in range(10)], 'Encontradas: 10'),
                                   ('FACE-00000007', ['Pessoa 007'], 'Encontradas: 1'), ('ninguém assim', [], 'Nenhuma pessoa encontrada')):
            with self.subTest(text=text):
                found = self.page.who(visitor.id, text)
                self.assertEqual((sorted(p['name'].split(' (')[0] for p in found['options'][:-1]), found['total'], found['selected']), (names, total, ''))
                self.assertEqual(found['options'][-1]['id'], 'nova')
        with self.assertRaises(Refused):
            self.page.who(near.id, '')

    def test_the_most_alike_person_comes_first(self):
        face = random_person()
        bia = self.gallery.enroll([sample_of(face) for _ in range(3)], 'Bia')
        visitor = self.gallery.enroll([sample_of(face) for _ in range(3)])
        asked = self.page.person(visitor.id)['who']
        self.assertEqual((asked['selected'], asked['options'][0]['id'], 'Bia' in asked['text']), (bia.id, bia.id, True))
        self.assertEqual(self.page.person(self.visitor.id)['who']['selected'], '')  # não parece ninguém: o usuário escolhe
        self.assertFalse(self.page.join_preview(self.visitor.id, bia.id)['buttons'][0]['main'])
        for ident, person in ((bia.id, self.who), (visitor.id, self.visitor.id), (visitor.id, 'FACE-00000000')):
            with self.assertRaises(Refused):
                self.page.join_preview(ident, person)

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
            self.assertIn('advice', json.loads(ask('GET', f'/api/join?id={self.visitor.id}&person={self.who}')[1]))
            self.assertEqual([p['id'] for p in json.loads(ask('GET', f'/api/join?id={self.visitor.id}&search=ana')[1])['options']], [self.who, 'nova'])
            self.assertEqual(ask('GET', f'/api/join?id={self.who}')[0], 409)  # já tem nome
            self.assertEqual(ask('GET', f'/api/photo?id={NEW}'), (200, b'jpeg'))
            self.assertEqual(ask('GET', '/api/photo?id=../x')[0], 409)
            done = ask('POST', '/api/person', json.dumps({'action': 'rename', 'id': self.who, 'name': 'Bia'}))
            self.assertEqual((done[0], json.loads(done[1])['gone']), (200, False))
            self.app.panel.gallery = None
            self.assertEqual(ask('GET', '/api/people')[0], 409)


if __name__ == '__main__':
    unittest.main()
