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
    pub.rooms = [m.Room(pub, CameraConfig(r, 'x')) for r in rooms]
    pub.shared_slug = pub.rooms[0].slug
    pub.base = f'{m.PREFIX}/{pub.shared_slug}'
    pub.availability = f'{pub.base}/status'
    pub.all_on, pub.enroll_name, pub.edit_name, pub.edit_id = True, '', '', ''
    pub._last_edit = pub.guided_text = pub._last_enroll_status = ''
    pub._new_person, pub.id_options = False, []
    pub.guided_seconds, pub.guided_room, pub._guided_left = 30.0, pub.rooms[0].camera.room, '—'
    pub.record_guided, pub._video = False, '—'
    pub.photo_seconds, pub._photo_left = 120.0, '—'
    pub.suspended_options, pub.restore_choice, pub._last_restore = [], m.NO_SUSPENDED, ''
    pub.pair_options, pub.pair_choice, pub._last_pair = [], m.NO_PAIR, ''
    pub.person_options, pub.person_choice, pub.delete_name, pub._last_delete = [], m.CHOOSE_PERSON, '', ''
    pub.photo_room, pub.photo_text = pub.rooms[0].camera.room, ''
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
            ('foto', '_foto', 'foto_do_cadastro', 'Foto do cadastro'), ('malha', '_malha', 'malha_facial', 'Malha facial'),
            ('angulo', '_angulo', 'medir_angulo_do_rosto', 'Medir ângulo do rosto'),
            ('marcar', '_marcar', 'marcar_rostos_no_video', 'Marcar rostos no vídeo'),
            ('movimento', '_movimento', 'usar_sensor_de_movimento', 'Usar o sensor de movimento')})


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


if __name__ == '__main__':
    unittest.main()


class FakeMessage:
    def __init__(self, topic: str, text: str) -> None:
        self.topic, self.payload = topic, text.encode()


class RestartedChoiceTest(unittest.TestCase):
    """O App reiniciou: a lista "ID para editar" no HA continua com a escolha de antes."""

    def publisher(self):
        pub = object.__new__(m.Publisher)
        pub._announced = {}
        pub.rooms = [m.Room(pub, CameraConfig('Sala', 'x'))]
        pub.base = f'{m.PREFIX}/sala'
        pub.edit_id, pub.id_options = '', ['Ana (FACE-0000000A)', 'Bia (FACE-0000000B)']
        return pub

    def test_the_retained_choice_is_used_again(self):
        pub = self.publisher()
        pub._on_message(FakeClient(), None, FakeMessage(f'{pub.base}/editar/id', 'Ana (FACE-0000000A)'))
        self.assertEqual(pub.selected_id(), 'FACE-0000000A')

    def test_a_choice_made_after_starting_is_not_replaced(self):
        pub = self.publisher()
        pub.edit_id = 'Bia (FACE-0000000B)'
        pub._on_message(FakeClient(), None, FakeMessage(f'{pub.base}/editar/id', 'Ana (FACE-0000000A)'))
        self.assertEqual(pub.selected_id(), 'FACE-0000000B')

    def test_a_deleted_id_is_not_used(self):
        pub = self.publisher()
        pub._on_message(FakeClient(), None, FakeMessage(f'{pub.base}/editar/id', 'Cleo (FACE-0000000C)'))
        self.assertEqual(pub.selected_id(), '')

    def test_starting_up_does_not_erase_the_retained_choice(self):
        pub = self.publisher()
        pub.id_options, pub.cli = [], FakeClient()
        pub._announce_id_list = lambda cli: None
        pub.id_list(['Ana (FACE-0000000A)'])  # a galeria chega antes da escolha guardada
        self.assertNotIn((f'{pub.base}/editar/id', ''), pub.cli.published)
        pub._on_message(pub.cli, None, FakeMessage(f'{pub.base}/editar/id', 'Ana (FACE-0000000A)'))
        self.assertEqual(pub.selected_id(), 'FACE-0000000A')
        pub.id_list(['Bia (FACE-0000000B)'])  # o ID escolhido saiu da galeria: aí sim limpa
        self.assertEqual(pub.selected_id(), '')
        self.assertIn((f'{pub.base}/editar/id', ''), pub.cli.published)


class GuidedPayloadTest(unittest.TestCase):
    def test_long_result_fits_the_state_and_keeps_the_whole_text(self):
        msg = 'Ana: 68 rostos bons. ' + 'Luminosidade normal: 49 rostos → 15 variados. ' * 12
        payload = json.loads(m.guided_payload(msg))
        self.assertLessEqual(len(payload['resumo']), 255)
        self.assertTrue(payload['resumo'].endswith('…'))
        self.assertEqual(payload['texto'], msg)

    def test_short_result_is_the_same_in_both(self):
        payload = json.loads(m.guided_payload('Ana: cancelado'))
        self.assertEqual(payload['resumo'], payload['texto'])


class FaceMarksTest(unittest.TestCase):
    """Quadrados no vídeo: caixas em % do quadro, publicadas só com o interruptor ligado e quando mudam."""

    def room(self):
        pub = object.__new__(m.Publisher)
        pub._announced = {}
        pub.cli = FakeClient()
        room = m.Room(pub, CameraConfig('Sala', 'x'))
        return room, pub.cli

    def marks_sent(self, cli):
        return [json.loads(p) for t, p in cli.published if t == f'{m.PREFIX}/sala/rostos']

    def test_boxes_are_percent_of_the_frame_and_clipped(self):
        from types import SimpleNamespace

        from facerec.render import face_boxes
        from tests.helpers import FakeFace

        faces = [SimpleNamespace(face=FakeFace(192, 108, side=96)), SimpleNamespace(face=FakeFace(1900, -20, side=60))]
        self.assertEqual(face_boxes(faces, 1920, 1080), [[10.0, 10.0, 5.0, 8.9], [99.0, 0.0, 1.0, 3.7]])

    def test_switch_turns_marks_on_and_off(self):
        room, cli = self.room()
        room.on_message(cli, f'{m.PREFIX}/sala/marcar/set', 'ON')
        self.assertTrue(room.marks_on)
        self.assertIn((f'{m.PREFIX}/sala/marcar/estado', 'ON'), cli.published)
        room.marks([[10.0, 10.0, 5.0, 8.9]])
        room.on_message(cli, f'{m.PREFIX}/sala/marcar/set', 'OFF')
        self.assertFalse(room.marks_on)
        self.assertEqual(self.marks_sent(cli)[-1], {'quantidade': 0, 'rostos': []})  # tira os quadrados

    def test_turning_on_again_republishes_even_without_change(self):
        room, cli = self.room()
        room.on_message(cli, f'{m.PREFIX}/sala/marcar/set', 'OFF')
        room.on_message(cli, f'{m.PREFIX}/sala/marcar/set', 'ON')
        room.marks([])  # nada mudou para o App, mas o HA pode ter outra coisa no sensor
        self.assertEqual(len(self.marks_sent(cli)), 2)

    def test_same_boxes_are_not_published_again(self):
        room, cli = self.room()
        room.marks([[10.0, 10.0, 5.0, 8.9]])
        room.marks([[10.0, 10.0, 5.0, 8.9]])
        room.marks([])
        room.marks([])
        self.assertEqual(self.marks_sent(cli), [{'quantidade': 1, 'rostos': [[10.0, 10.0, 5.0, 8.9]]},
                                                {'quantidade': 0, 'rostos': []}])
