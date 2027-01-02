"""Textos em mais de um idioma: o português não muda e a tradução só acontece na entrega."""

import ast
import json
import re
import sqlite3
import time
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

import facerec
from adapters import homeassistant
from adapters.homeassistant import language, mqtt, storage, supervisor, terms
from adapters.homeassistant.language import AUTO, Languages
from facerec import i18n
from facerec.config import CameraConfig
from facerec.gallery import unknown_label
from facerec.history import LIGHT, PRESENCE, Event, Person, passage_lines
from facerec.i18n import EN, PT, capital, count, joined, moment, number, page, recognized, stored, t, translated
from facerec.presence import Presence, join_names, shown, shown_name

from .helpers import FakeFace
from .test_robustness import AppTest

APP = Path(homeassistant.__file__).parent
FOLDERS = (Path(facerec.__file__).parent, APP)
STYLES = {'%d/%m/%Y %H:%M'}  # o formato padrão de `moment`, que não aparece nas chamadas

LIST = {'Entram: {n}.': 'Added: {n}.', ' e ': ' and ', 'Ninguém': 'Nobody', '{n} amostras': '{n} samples', '%d/%m/%Y': '%Y-%m-%d'}


class TranslationTest(unittest.TestCase):
    def setUp(self):
        fake = mock.patch.object(i18n, 'catalog', lambda language: {} if language == PT else LIST)
        fake.start()
        self.addCleanup(fake.stop)

    def test_the_text_is_the_portuguese_one(self):
        text = t('Entram: {n}.', n=t('{n} amostras', n=3))
        self.assertEqual('Entram: 3 amostras.', text)
        self.assertEqual('Added: 3 samples.', text.to(EN))
        self.assertEqual('Entram: 3 amostras.', text.to(PT))

    def test_joined_keeps_names_and_translates_the_rest(self):
        text = joined(t(' e '), ['Ana', t('Ninguém')])
        self.assertEqual(('Ana e Ninguém', 'Ana and Nobody'), (text, text.to(EN)))

    def test_numbers_and_dates(self):
        self.assertEqual(('0,35', '0.35'), (number(0.35), number(0.35).to(EN)))
        self.assertEqual(('1.234', '1,234'), (number(1234, ',.0f'), number(1234, ',.0f').to(EN)))
        day = moment(1_798_800_000, '%d/%m/%Y')
        self.assertRegex(day, r'^\d\d/\d\d/20\d\d$')
        self.assertRegex(day.to(EN), r'^20\d\d-\d\d-\d\d$')

    def test_everything_inside_the_answer(self):
        content = {'a': [t('Ninguém'), 'Ninguém', 2, None], 'b': {'c': (t('Ninguém'),)}}
        self.assertEqual({'a': ['Nobody', 'Ninguém', 2, None], 'b': {'c': ['Nobody']}}, translated(content, EN))

    def test_a_field_with_braces_is_not_a_model(self):
        self.assertEqual('Added: {x}.', t('Entram: {n}.', n='{x}').to(EN))

    def test_the_database_and_json_take_it_as_plain_text(self):
        db = sqlite3.connect(':memory:')
        self.addCleanup(db.close)
        self.assertEqual(('Ninguém', 'text'), db.execute('SELECT ?1, typeof(?1)', (t('Ninguém'),)).fetchone())
        self.assertEqual('"Ana"', json.dumps(joined(', ', ['Ana'])))

    def test_page(self):
        self.assertEqual('<b>Nobody</b> x[0][1]', page('<b>«Ninguém»</b> x[0][1]', EN))
        self.assertEqual('<b>Ninguém</b>', page('<b>«Ninguém»</b>', PT))

    def test_chosen_language(self):
        self.assertEqual([PT, PT, EN, EN, EN], [i18n.nearest(x) for x in ('pt-BR', 'pt', 'en-GB', 'de', None)])
        self.assertEqual([PT, EN, EN], [i18n.accepted(x) for x in ('de-DE,pt-BR;q=0.8,en;q=0.5', 'en-US,pt;q=0.5', None)])


def models(node: ast.expr) -> Iterator[str]:
    if isinstance(node, ast.IfExp):
        yield from models(node.body)
        yield from models(node.orelse)
    else:
        assert isinstance(node, ast.Constant) and isinstance(node.value, str), f'linha {node.lineno}: o modelo precisa estar escrito ali'
        yield node.value


def used() -> dict[str, str]:
    """Todo modelo do código e das páginas, com o arquivo onde está."""
    found = dict.fromkeys(STYLES, 'i18n.py')
    for path in (p for folder in FOLDERS for p in folder.rglob('*.py') if p.name != 'i18n.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            name = node.func.id if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) else ''
            if name == 't':
                found |= dict.fromkeys(models(node.args[0]), path.name)
            elif name == 'count':
                found |= {f'{{n}} {model}': path.name for arg in node.args[1:] for model in models(arg)}
            elif name in ('moment', 'written_moment') and len(node.args) == 2 and isinstance(node.args[1], ast.Constant):
                found[node.args[1].value] = path.name
    for path in APP.glob('*.html'):
        found |= dict.fromkeys(re.findall('«(.*?)»', path.read_text(encoding='utf-8')), path.name)
    return found


def fields(model: str) -> set[str]:
    return set(re.findall(r'\{\w+(?::[^}]*)?\}', model))


class ListTest(unittest.TestCase):
    """Um acento esquecido no código ou na lista também aparece aqui: o texto fica sem par."""

    def test_every_text_has_a_translation_and_none_is_left_over(self):
        wanted = used()
        for code in i18n.LANGUAGES[1:]:
            with self.subTest(language=code):
                have = i18n.catalog(code)
                self.assertEqual({}, {model: where for model, where in wanted.items() if model not in have}, 'sem tradução')
                self.assertEqual([], [model for model in have if model not in wanted], 'não são mais usados')
                self.assertEqual([], [model for model, text in have.items() if fields(model) != fields(text)], 'campos diferentes')

    def test_the_log_has_no_loose_text(self):
        for path in (p for folder in FOLDERS for p in folder.rglob('*.py')):
            for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
                name = getattr(node.func, 'id', getattr(node.func, 'attr', '')) if isinstance(node, ast.Call) else ''
                if name in ('log', 'error_text', 'guarded', '_saved') and node.args and isinstance(node.args[0], (ast.Constant, ast.JoinedStr)):
                    pieces = node.args[0].values if isinstance(node.args[0], ast.JoinedStr) else [node.args[0]]
                    loose = ''.join(p.value for p in pieces if isinstance(p, ast.Constant)).replace('ffmpeg', '')
                    self.assertNotRegex(loose, r'[^\W\d_]{2}', f'{path.name}, linha {node.lineno}: falta o t()')

    def test_the_translation_does_not_break_the_page(self):
        for path in APP.glob('*.html'):
            for model in re.findall('«(.*?)»', path.read_text(encoding='utf-8')):
                with self.subTest(model=model):
                    self.assertNotRegex(i18n.catalog(EN)[model] + model, r"""['"<\\`]""")


class StoredTest(unittest.TestCase):
    """O que foi gravado já escrito, mesmo por uma versão antiga, aparece em outro idioma."""

    def test_texts_seen_in_a_real_installation(self):
        camera = CameraConfig('Kitchen', 'rtsp://x')
        self.assertEqual(translated(camera.in_room, EN), 'in Kitchen')
        self.assertEqual(translated(unknown_label('FACE-1'), EN), 'Unknown (FACE-1)')
        labels = ('De lado', 'Pequeno', 'Borrado ou coberto', 'Perto demais', 'Foto, tela ou sem detalhe')  # no banco, em português
        self.assertEqual([translated(stored(label), EN) for label in labels],
                         ['Turned', 'Small', 'Blurred or covered', 'Too close', 'Photo, screen or no detail'])

    def test_the_reasons_of_a_sighting(self):
        for text, expected in (
                ('rosto pequeno, borrado ou de lado em 3 de 5 quadros', 'small, blurred or turned face in 3 of 5 frames'),
                ('parecido com Ana, sem semelhança suficiente para dar o nome', 'resembles Ana, not similar enough to give the name'),
                ('parecido com Visitante FACE-1, sem semelhança suficiente para dar o nome', 'resembles Visitor FACE-1, not similar enough to give the name'),
                ('essas 3 se parecem entre si (mediana 0,61)', 'those 3 resemble each other (median 0.61)'),
                ('um texto que ninguém conhece', 'um texto que ninguém conhece')):
            with self.subTest(text=text):
                self.assertEqual(expected, translated(stored(text), EN))
                self.assertEqual(text, translated(stored(text), PT))

    def test_the_name_of_someone_is_never_translated(self):
        self.assertEqual('resembles Dom, not similar enough to give the name',
                         recognized('parecido com Dom, sem semelhança suficiente para dar o nome', EN))  # "Dom" também é domingo
        self.assertEqual(['Dom', 'Visitor FACE-1'], [translated(shown_name(name), EN) for name in ('Dom', 'Visitante FACE-1')])
        self.assertEqual('Dom, Ana and Unknown', translated(shown('Dom, Ana e Desconhecido', {'Dom', 'Ana'}), EN))
        self.assertEqual('Ana e Bia and Unknown', translated(shown('Ana e Bia e Desconhecido', {'Ana e Bia'}), EN))
        self.assertEqual(['Nobody', 'Camera disconnected'], [translated(shown(text, set()), EN) for text in ('Ninguém', 'Câmera desconectada')])

    def test_the_lines_of_a_sighting(self):
        row = {'reason': 'rosto perto demais da câmera em 2 de 2 quadros', 'guided': 'Ana', 'ended': 9.0, 'at': 4.0, 'side': 80, 'facing': 'de frente',
               'light': 'Luminosidade baixa'}
        lines = passage_lines(row, [Person('Ana', similarity=0.5)])
        self.assertEqual(['Rosto perto demais da câmera em 2 de 2 quadros', 'Juntar amostras de Ana', 'Semelhança: Ana 0,50',
                          'Duração: 5 s · Maior rosto: 80 px · De frente · Luminosidade baixa'], lines)
        self.assertEqual(['Face too close to the camera in 2 of 2 frames', 'Collecting samples of Ana', 'Similarity: Ana 0.50',
                          'Duration: 5 s · Largest face: 80 px · Facing the camera · Low light'], translated(lines, EN))

    def test_small_pieces(self):
        self.assertEqual(['1 sample', '2 samples'], [translated(count(n, 'amostra', 'amostras'), EN) for n in (1, 2)])
        self.assertEqual('Ana and Visitor FACE-1', translated(join_names(['Ana', t('Visitante {id}', id='FACE-1')]), EN))
        self.assertEqual('Facing the camera', translated(capital(t('de frente')), EN))


class LanguagesTest(unittest.TestCase):
    def chosen(self, choice: str, ha: str | None, browser: str | None, standalone: bool = False) -> str:
        with mock.patch.object(language, 'ha_language', lambda: ha), mock.patch.object(language.mode, 'STANDALONE', standalone):
            return Languages(lambda: choice).of(browser)

    def test_which_language_wins(self):
        self.assertEqual(PT, self.chosen('pt', 'en', 'en'))
        self.assertEqual(PT, self.chosen(AUTO, 'pt-BR', 'en-US'))
        self.assertEqual(EN, self.chosen(AUTO, 'de', 'pt-BR'))
        self.assertEqual(PT, self.chosen(AUTO, None, 'pt-BR,en;q=0.5'))  # o HA não respondeu
        self.assertEqual(EN, self.chosen(AUTO, 'pt-BR', 'en-US', standalone=True))

    def test_ha_is_asked_now_and_then_and_keeps_the_last_answer(self):
        answers = iter(['pt-BR', None])
        with mock.patch.object(language, 'ha_language', lambda: next(answers)):
            languages = Languages()
            self.assertEqual([PT, PT], [languages.of('en'), languages.of('en')])  # uma pergunta só
            languages._asked_at -= language.CHECK_AGAIN
            self.assertEqual(PT, languages.of('en'))

    def test_the_question_to_ha(self):
        good = mock.Mock(ok=True, json=lambda: {'language': 'pt-BR'})
        with mock.patch.dict('os.environ', SUPERVISOR_TOKEN='x'), mock.patch.object(supervisor.requests, 'get', side_effect=[good, mock.Mock(ok=False), OSError()]):
            self.assertEqual(['pt-BR', None, None], [supervisor.ha_language() for _ in range(3)])


class EnglishEntitiesTest(AppTest):
    """Uma instalação em inglês: nomes, estados e atributos no HA. Em português nada muda (ver test_rooms)."""

    def start(self, language: str) -> dict[str, str]:
        storage.save_terms({'version': 1}, language)
        pub = self.app.pub = mqtt.Publisher([room.camera for room in self.app.rooms])
        for runtime, entities in zip(self.app.rooms, pub.rooms):
            runtime.entities = entities
        self.client.publish.reset_mock()
        pub._on_connect(self.client)
        return self.sent()

    def sent(self) -> dict[str, str]:
        return {call.args[0]: call.args[1] for call in self.client.publish.call_args_list}

    def test_names_states_and_attributes(self):
        made = [json.loads(text) for topic, text in self.start(EN).items() if topic.endswith('/config') and text]
        self.assertEqual({'sensor.who_is_in_sala': 'Who is in Sala', 'sensor.confirmed_person_in_sala': 'Confirmed person in Sala',
                          'binary_sensor.invalid_exclusion_zone_sala': 'Invalid exclusion zone in Sala',
                          'switch.face_recognition_sala': 'Recognition in Sala', 'switch.confirm_people_sala': 'Confirm people in Sala'},
                         {c['default_entity_id']: c['name'] for c in made if c.get('default_entity_id', '').endswith('_sala')})
        self.assertEqual({'Face Recognition - Sala', 'Face Recognition - Quarto', 'Face Recognition - Enrollment and gallery'}, {c['device']['name'] for c in made})
        self.detector.faces = [FakeFace(100, 100)]
        self.turns(3)
        sent = self.sent()
        self.assertEqual('Ana', sent['reconhecimento_facial/sala/estado'])
        self.assertEqual({'people': ['Ana'], 'unidentified': False, 'error': None}, json.loads(sent['reconhecimento_facial/sala/atributos']))
        confirmed = json.loads(sent['reconhecimento_facial/sala/confirmada'])
        self.assertEqual({'text', 'confidence', 'people', 'last'}, set(confirmed))
        template = next(c for c in made if c['name'] == 'Confirmed person in Sala')
        for key in confirmed:  # os modelos leem os mesmos nomes que são publicados
            self.assertIn(f'value_json.{key}', template['value_template'] + template['json_attributes_template'])

    def test_a_confirmation_and_an_empty_room(self):
        self.start(EN)
        ana = self.app.gallery.by_name('Ana')
        found = self.app._confirmation(mock.Mock(identity_id=ana.id, sim=0.91, live=0.88, at=1_798_800_000))
        room = self.app.pub.rooms[0]
        room.confirmed(join_names([]), [], found)
        room.state(Presence(40.0).update(0.0).text, {'pessoas': [], 'nao_identificado': False, 'erro': None})
        sent = self.sent()
        confirmed = json.loads(sent['reconhecimento_facial/sala/confirmada'])
        self.assertEqual(('Nobody', 'Nobody', 'Ana', 91, 88), (sent['reconhecimento_facial/sala/estado'], confirmed['text'], *(
            confirmed['last'][key] for key in ('name', 'confidence', 'liveness'))))
        self.assertRegex(confirmed['last']['when'], r'^20\d\d-\d\d-\d\d ')

    def test_the_language_of_the_log(self):
        def asked(new: bool, ha: str | None = None, standalone: bool = False) -> str:
            with mock.patch.object(terms, 'needed', lambda: new), mock.patch.object(terms, 'ha_language', lambda: ha), \
                    mock.patch.object(terms.mode, 'STANDALONE', standalone):
                return terms.log_language()

        self.assertEqual([PT, EN, EN, EN], [asked(True, 'pt-BR'), asked(True, 'de'), asked(True), asked(True, 'pt-BR', True)])
        self.assertEqual(PT, asked(False, 'en'))  # instalada antes da 1.14.0
        storage.save_terms({'version': 1}, EN)
        self.assertEqual(EN, asked(False, 'pt-BR'))

    def test_the_language_of_the_page_does_not_change_it(self):
        self.app.settings.language = EN
        self.assertIn('Quem está no ambiente Sala', str([json.loads(x)['name'] for x in self.start(PT).values() if x.startswith('{')]))

    def test_an_installation_from_before_stays_in_portuguese(self):
        self.assertEqual(PT, storage.entity_language())
        storage.save_terms({'version': 1}, 'xx')
        self.assertEqual(PT, storage.entity_language())


class EnglishPageTest(AppTest):
    """Tudo o que a página mostra, pedido em inglês, sai sem nada em português."""

    def texts(self, content) -> Iterator[str]:
        if isinstance(content, dict):
            for key, value in content.items():
                yield from () if key in ('slug', 'command', 'value', 'choice', 'key', 'step', 'icon', 'color', 'action', 'room') else self.texts(value)
        elif isinstance(content, list):
            for item in content:
                yield from self.texts(item)
        elif isinstance(content, str):
            yield content

    def test_no_portuguese_left(self):
        self.turns(3)
        panel, now = self.app.panel, time.time()
        history, ana = self.app.history, self.app.gallery.by_name('Ana')
        for at, kind, title in ((now - 60, PRESENCE, 'Ana e Alguém não identificado'), (now - 50, LIGHT, 'Luminosidade baixa'), (now - 40, PRESENCE, 'Câmera desconectada')):
            history.add(Event(at, 'sala', kind, title))
        answers = [panel.status(), panel.config.tuning(), panel.config.camera('sala'), panel.past('', '', ''), panel.gallery.overview('', ''),
                   panel.gallery.person(ana.id), terms.TERMS, *(panel.stats.show(part, 'today', '') for part in ('summary', 'rooms', 'recognition', 'use'))]
        allowed = {'Português', 'Ana', 'Sala', 'Quarto'}
        left = {text for answer in answers for text in self.texts(translated(answer, EN))
                if text not in allowed and not text.startswith('https:') and re.search(r'[ãõçáéíóúâêô]|\b(de|da|com|sem|para|não|foto|nenhum|rosto|amostras?)\b', text, re.IGNORECASE)}
        self.assertEqual(set(), left)
        self.assertEqual(answers[0], translated(answers[0], PT))


if __name__ == '__main__':
    unittest.main()
