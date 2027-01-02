"""Ambientes no HA: nomes diferentes que gerariam entidades com o mesmo identificador são recusados."""

import json
import unittest
from collections import Counter

from adapters.homeassistant import mqtt as m
from facerec.config import CameraConfig


class FakeClient:
    """Só registra o que seria publicado (sem broker)."""

    def __init__(self):
        self.published = []
        self.subscribed = []

    def publish(self, topic, payload=None, retain=False):
        self.published.append((topic, payload))

    def subscribe(self, topic):
        self.subscribed.append(topic)


def announced(rooms: list[str]) -> list[tuple[str, str]]:
    """(unique_id, dono) de tudo que o App anuncia ou apaga no HA para esses ambientes."""
    pub = object.__new__(m.Publisher)
    pub._announced = {}
    pub.language = 'pt'
    pub.rooms = [m.Room(pub, CameraConfig(r, 'x')) for r in rooms]
    pub.shared_slug = pub.rooms[0].slug
    pub.base = f'{m.PREFIX}/{pub.shared_slug}'
    pub.availability = f'{pub.base}/status'
    pub.all_on, pub._new_person = True, False
    pub.cli = cli = FakeClient()
    pub._on_connect(cli)
    found = []
    for topic, payload in cli.published:
        if topic.startswith('homeassistant/') and topic.endswith('/config'):
            uid = topic.split('/')[2]
            owner = json.loads(payload)['device']['name'] if payload else 'apagada'
            found.append((uid, owner))
    announced.client = cli
    return found


def command_topics(cli) -> set[str]:
    """Tópicos de comando de tudo que o App anuncia (botões, campos, interruptores)."""
    return {json.loads(payload)['command_topic'] for topic, payload in cli.published
            if topic.startswith('homeassistant/') and topic.endswith('/config') and payload
            and 'command_topic' in json.loads(payload)}


def rooms_of(names: list[str]) -> list[str]:
    return [c.room for c in m.accepted_cameras([CameraConfig(n, 'x') for n in names])]


class SuffixListTest(unittest.TestCase):
    def test_suffix_lists_cover_everything_the_app_announces(self):
        # entidade nova sem sufixo na lista escaparia da verificação de colisão
        expected = {f'{m.PREFIX}_sala{s}' for s in m.ROOM_SUFFIXES + m.SHARED_SUFFIXES}
        expected |= {f'{m.PREFIX}_escritorio{s}' for s in m.ROOM_SUFFIXES}
        self.assertEqual({uid for uid, _ in announced(['Sala', 'Escritório'])}, expected)


    def test_every_room_has_the_same_pattern_of_names(self):
        announced(['Sala', 'Escritório'])
        found = {json.loads(p)['default_entity_id']: json.loads(p)['name'] for t, p in announced.client.published
                 if t.startswith('homeassistant/sensor/') and p}
        self.assertEqual(found, {
            'sensor.quem_esta_no_ambiente_sala': 'Quem está no ambiente Sala',
            'sensor.quem_esta_no_ambiente_escritorio': 'Quem está no ambiente Escritório',
            'sensor.pessoa_confirmada_no_ambiente_sala': 'Pessoa confirmada no ambiente Sala',
            'sensor.pessoa_confirmada_no_ambiente_escritorio': 'Pessoa confirmada no ambiente Escritório'})

    def test_the_app_listens_to_every_command_it_announces(self):
        # o botão "Trocar foto do ID" saiu na 1.3.3 sem inscrição: apertar não fazia nada
        announced(['Sala', 'Escritório'])
        cli = announced.client
        self.assertEqual(command_topics(cli) - set(cli.subscribed), set())

    def test_the_switches_keep_the_identifiers_of_the_first_versions(self):
        # trocar um unique_id recriaria a entidade no HA e quebraria painéis e automações
        self.assertEqual({(s.command, s.suffix, s.entity, s.name) for s in m.SWITCHES}, {
            ('ligado', '_ligado', 'reconhecimento', 'Reconhecimento'),
            ('confirmar', '_confirmar', 'confirmar_pessoas', 'Confirmar pessoas'),
            ('foto', '', '', 'Foto do cadastro'), ('malha', '', '', 'Malha facial'), ('angulo', '', '', 'Medir ângulo do rosto'),
            ('marcar', '', '', 'Marcar rostos no vídeo'), ('movimento', '', '', 'Usar o sensor de movimento')})  # só na página do App

    def test_home_assistant_keeps_only_what_automations_use(self):
        found = announced(['Sala', 'Escritório'])
        kept = {uid.removeprefix(m.PREFIX) for uid, owner in found if owner != 'apagada'}
        self.assertEqual(kept, {f'_{room}{s}' for room in ('sala', 'escritorio') for s in ('', '_confirmada', '_regiao_invalida', '_ligado', '_confirmar')}
                         | {'_sala_geral_ligado', '_sala_pessoa_nova'})
        published = announced.client.published
        for topic in ('sala/luz', 'escritorio/contagem', 'sala/galeria/atributos', 'sala/editar/id'):  # o broker não guarda mais o valor antigo
            self.assertIn((f'{m.PREFIX}/{topic}', ''), published)
        used = {json.loads(p)[k] for t, p in published if t.endswith('/config') and p for k in ('state_topic', 'json_attributes_topic') if k in json.loads(p)}
        self.assertFalse(used & {t for t, p in published if p == ''})  # nenhum tópico em uso é apagado
        confirmed = next(json.loads(p) for t, p in published if t.endswith('_sala_confirmada/config'))
        self.assertNotIn('texto', confirmed['json_attributes_template'])  # já é o estado
        for name in ('confianca', 'pessoas', 'ultima'):
            self.assertIn(f"'{name}': value_json.{name}", confirmed['json_attributes_template'])


class AcceptedCamerasTest(unittest.TestCase):
    def test_current_rooms_are_kept(self):
        self.assertEqual(rooms_of(['Sala', 'Escritório']), ['Sala', 'Escritório'])

    def test_names_with_the_same_slug_keep_only_the_first(self):
        self.assertEqual(rooms_of(['Sala 1', 'Sala-1']), ['Sala 1'])
        self.assertEqual(rooms_of(['Escritório', 'Escritorio']), ['Escritório'])
        self.assertEqual(rooms_of(['Sala', 'SALA', 'Quarto']), ['Sala', 'Quarto'])

    def test_slug_equal_to_another_room_plus_a_suffix_is_refused(self):
        self.assertEqual(rooms_of(['Sala', 'Sala Luz']), ['Sala'])  # "Luz na Sala"
        self.assertEqual(rooms_of(['Sala Luz', 'Sala']), ['Sala Luz'])  # na outra ordem também
        self.assertEqual(rooms_of(['Sala', 'Sala Cadastro']), ['Sala'])  # entidade comum "Cadastro de rosto"

    def test_shared_suffix_only_matters_for_the_first_room(self):
        # as entidades comuns usam o slug do primeiro ambiente; "Quarto Cadastro" não colide com nada
        self.assertEqual(rooms_of(['Sala', 'Quarto', 'Quarto Cadastro']), ['Sala', 'Quarto', 'Quarto Cadastro'])

    def test_name_without_latin_letters_is_refused_and_the_next_becomes_first(self):
        self.assertEqual(rooms_of(['Квартира', 'Escritório']), ['Escritório'])
        self.assertEqual(rooms_of(['---', 'Sala']), ['Sala'])

    def test_different_punctuation_runs_do_not_collide(self):
        # cada caractere vira um "_": "Sala - 1" é sala___1, diferente de sala_1
        self.assertEqual(rooms_of(['Sala 1', 'Sala - 1']), ['Sala 1', 'Sala - 1'])

    def test_accepted_rooms_never_share_a_unique_id(self):
        names = ['Sala', 'Sala Luz', 'Sala 1', 'Sala-1', 'Escritório', 'Escritorio', 'Sala Cadastro',
                 'Quarto', 'Quarto Malha', 'Sala Fotos', 'Квартира', 'Varanda']
        counts = Counter(uid for uid, _ in announced(rooms_of(names)))
        self.assertEqual([uid for uid, n in counts.items() if n > 1], [])


class FaceMarksTest(unittest.TestCase):
    """Quadrados no vídeo da página: caixas em % do quadro."""

    def test_boxes_are_percent_of_the_frame_and_clipped(self):
        from types import SimpleNamespace

        from facerec.render import face_boxes
        from tests.helpers import FakeFace

        faces = [SimpleNamespace(face=FakeFace(192, 108, side=96)), SimpleNamespace(face=FakeFace(1900, -20, side=60))]
        self.assertEqual(face_boxes(faces, 1920, 1080), [[10.0, 10.0, 5.0, 8.9], [99.0, 0.0, 1.0, 3.7]])

    def test_turning_the_switch_off_clears_the_boxes(self):
        pub = object.__new__(m.Publisher)
        pub.cli = FakeClient()
        room = m.Room(pub, CameraConfig('Sala', 'x'))
        [switch] = [s for s in m.SWITCHES if s.command == 'marcar']
        room.turn(switch, True)
        room.boxes = [[10.0, 10.0, 5.0, 8.9]]
        room.turn(switch, False)
        self.assertEqual((room.boxes, room.marks_on, pub.cli.published), ([], False, []))


if __name__ == '__main__':
    unittest.main()
