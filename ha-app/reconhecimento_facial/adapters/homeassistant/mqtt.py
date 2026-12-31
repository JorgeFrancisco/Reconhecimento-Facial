"""Entidades do HA por MQTT discovery e os comandos que chegam delas.

- Um dispositivo por ambiente ("Reconhecimento Facial - Sala"...), que pode ser posto na área do
  ambiente: quem está lá, contagem até ficar vazio, passagens (histórico) e a lista de quem
  está lá (foto, nome e ID), com a malha facial ao lado quando o interruptor está ligado.
- Com o interruptor "Marcar rostos no vídeo" ligado, a caixa de cada rosto que o detector achou
  (em % da imagem) vai num sensor do ambiente, e o painel desenha os quadrados por cima do vídeo.
- Um dispositivo comum ("Reconhecimento Facial - Cadastro e galeria"): cadastro de pessoa nova, galeria e troca de
  nomes, que valem para todas as câmeras.

Os tópicos e os `unique_id` são os mesmos desde as primeiras versões: as entidades comuns
usam o nome do primeiro ambiente, como quando havia uma câmera só. Trocá-los recriaria as
entidades no HA e quebraria automações e painéis. Os nomes exibidos ficam em pt-BR.
"""

from __future__ import annotations

import json
import time
from typing import NamedTuple

import paho.mqtt.client as mqtt

from facerec.config import CameraConfig
from facerec import photo_swap
from facerec.enrollment import READY
from facerec.guided import DURATION, MAX_DURATION, MIN_DURATION
from facerec.log import error_text, log

from . import storage
from .supervisor import mqtt_service

IMAGES_DELAY = 5.0  # s depois de anunciar as câmeras (ou de o HA reiniciar) antes de enviar imagens
# O cartão "ao vivo" do HA manda as imagens como MJPEG, e o navegador só desenha uma imagem quando
# chega a seguinte. Como a lista só muda quando alguém entra ou sai, cada imagem ganha uma cópia
# FLUSH_DELAY s depois, com um byte a mais depois do fim do JPEG (os decodificadores ignoram):
# para o HA é outra imagem, e é ela que empurra a anterior para a tela.
FLUSH_DELAY = 1.0
NO_SUSPENDED = 'Nenhuma amostra suspensa'
RESTORE_HINT = 'Escolha a amostra suspensa e aperte Restaurar'
NO_PAIR, CHOOSE_PAIR = 'Nenhum par parecido', 'Escolha um par'
PAIR_HINT = 'Se os dois do par são pessoas diferentes, escolha o par e confirme'
EDIT_HINT = 'Escolha um ID, digite o novo nome e aperte Renomear'
DELETE_HINT = 'Escolha o ID e aperte Apagar ID. Esta ação não pode ser desfeita'
CHOOSE_PERSON = 'Escolha a pessoa'
PHOTO_HINT = 'Escolha o ID e a câmera e aperte Trocar foto, com a pessoa de frente para ela'
GUIDED_HINT = 'Escolha o ID e a câmera e aperte Juntar amostras, com a pessoa sozinha na frente dela'
PREFIX = 'reconhecimento_facial'
MODEL = {'manufacturer': 'uniface', 'model': 'RetinaFace + ArcFace'}
SHARED_DEVICE = {'identifiers': [PREFIX], 'name': 'Reconhecimento Facial - Cadastro e galeria', **MODEL}
# Sufixos dos unique_ids (reconhecimento_facial_<slug><sufixo>): os de cada ambiente e os das entidades
# comuns, que usam o slug do primeiro ambiente. Dois ambientes não podem gerar o mesmo unique_id (ex.:
# "Sala 1" e "Sala-1" dão o mesmo slug; "Sala Luz" + "" = "Sala" + "_luz"). `_malha_imagem` é de uma
# entidade antiga que o App apaga ao conectar: também não pode coincidir com a de outro ambiente.
ROOM_SUFFIXES = (
    '', '_malha', '_ligado', '_foto', '_contagem', '_fotos', '_passagens', '_luz', '_malha_imagem', '_marcar', '_rostos',
    '_confirmada', '_confianca', '_confirmar', '_angulo', '_angulo_agora', '_regiao_invalida',
    '_movimento',
)
SHARED_SUFFIXES = (
    '_amostras_id', '_amostras_suspeitas', '_amostras_suspensas', '_restaurar_escolha', '_restaurar', '_restaurar_resultado',
    '_pares', '_par_escolha', '_par_diferentes', '_par_desfazer', '_par_resultado',
    '_geral_ligado', '_nome_cadastro', '_cadastrar', '_cadastro', '_pessoa_nova', '_foto_nova', '_cadastrados',
    '_galeria', '_editar_nome', '_renomear', '_juntar_amostras', '_edicao', '_juntar_resultado', '_editar_id',
    '_juntar_tempo', '_juntar_cancelar', '_juntar_camera', '_juntar_parar', '_juntar_falta', '_juntar_gravar', '_juntar_video',
    '_juntar_video_apagar', '_trocar_foto',
    '_trocar_foto_tempo', '_trocar_foto_falta', '_trocar_foto_resultado', '_trocar_foto_camera', '_trocar_foto_parar',
    '_trocar_foto_cancelar', '_apagar', '_apagar_nome', '_apagar_resultado', '_era', '_era_escolha',
)


def accepted_cameras(cameras: list[CameraConfig], shared: str = '') -> list[CameraConfig]:
    """Ambientes cujas entidades não colidem com as de um ambiente anterior (na ordem das opções).

    Recusa, com o motivo no log, o ambiente de nome sem letras ou números latinos (slug vazio) e o
    que geraria um unique_id já usado: mesmo slug ("Sala 1" e "Sala-1", "Escritório" e
    "Escritorio") ou slug igual ao de outro ambiente com um sufixo ("Sala Luz" e a "Luz na Sala").
    `shared`: identificador das entidades comuns, mesmo que a câmera dele não exista mais ('': o do primeiro aceito).
    """
    accepted: list[CameraConfig] = []
    # unique_id -> quem já usa
    owner = {f'{shared}{suffix}': 'as entidades comuns' for suffix in SHARED_SUFFIXES} if shared else {}
    for camera in cameras:
        slug = camera.slug
        if not slug.strip('_'):
            log(f'Ambiente "{camera.room}" ignorado: o nome precisa ter letras ou números sem acento '
                '(eles formam o identificador das entidades no HA)')
            continue
        uids = {f'{slug}{suffix}': f'"{camera.room}"' for suffix in ROOM_SUFFIXES}
        if not accepted and not shared:
            uids |= {f'{slug}{suffix}': 'as entidades comuns' for suffix in SHARED_SUFFIXES}
        clash = next((uid for uid in uids if uid in owner), None)
        if clash is not None:
            log(f'Ambiente "{camera.room}" ignorado: as entidades dele no HA teriam o mesmo identificador '
                f'(reconhecimento_facial_{clash}) que as de {owner[clash]}. Use um nome mais diferente')
            continue
        owner |= uids
        accepted.append(camera)
    return accepted


def guided_seconds(value, fallback: float = DURATION) -> float:
    """Tempo do Juntar amostras vindo do HA ou do arquivo, dentro dos limites (inválido: fica o anterior)."""
    try:
        return min(max(float(value), MIN_DURATION), MAX_DURATION)
    except (TypeError, ValueError):
        return fallback


ANGLE_INTERVAL = 1.0  # s entre mudanças do ângulo ao vivo (cada uma vira uma linha no histórico do HA)
STATE_MAX = 255  # o HA recusa estado de sensor maior que isso


def guided_payload(msg: str) -> str:
    """Resultado do Juntar amostras: resumo que cabe no estado do sensor e o texto inteiro."""
    summary = msg if len(msg) <= STATE_MAX else msg[:STATE_MAX - 1].rsplit(' ', 1)[0] + '…'
    return json.dumps({'resumo': summary, 'texto': msg}, ensure_ascii=False)


def saved_guided_seconds() -> float:
    return guided_seconds(storage.load_prefs().get('guided_seconds', DURATION))


def photo_seconds(value, fallback: float = photo_swap.DURATION) -> float:
    """Tempo do Trocar foto vindo do HA ou do arquivo, dentro dos limites (inválido: fica o anterior)."""
    try:
        return min(max(float(value), photo_swap.MIN_DURATION), photo_swap.MAX_DURATION)
    except (TypeError, ValueError):
        return fallback


class Listed(NamedTuple):
    """A lista de quem está no ambiente, como a página a mostra. Trocada inteira: a página lê fora do laço principal."""
    version: str
    cards: list[dict]
    live: list[tuple | None]  # (rosto, malha) ao vivo de cada linha, se houver


class Switch(NamedTuple):
    """Interruptor de cada câmera. O HA e a página do App mostram os desta lista: um novo entra só aqui (e no Room)."""
    command: str  # tópico <ambiente>/<command>/set
    attr: str  # atributo do Room
    name: str  # nome no HA e no log ("Reconhecimento" da Sala)
    label: str  # nome na página do App
    suffix: str  # do unique_id: não pode mudar
    entity: str  # começo do entity_id sugerido
    icon: str
    kept: str = ''  # chave no arquivo dos ambientes fora do padrão (vazio: não é guardado)
    needs_sensor: bool = False  # só para câmera com sensor de movimento

    def fits(self, camera: CameraConfig) -> bool:
        return bool(camera.motion_entity) or not self.needs_sensor


SWITCHES = (
    # com o geral desligado, o Reconhecimento continua disponível e guarda o estado (ao religar o geral, o ambiente
    # volta como estava); o painel mostra o botão desabilitado ("indisponível" no HA parece erro da integração)
    Switch('ligado', 'enabled', 'Reconhecimento', 'Reconhecer rostos', '_ligado', 'reconhecimento', 'mdi:cctv', 'rooms_off'),
    Switch('confirmar', 'confirm_on', 'Confirmar pessoas', 'Confirmar pessoas', '_confirmar', 'confirmar_pessoas',
           'mdi:account-check', 'confirm_off'),
    # desligado, a lista mostra só nome e ID (a malha continua com o próprio interruptor)
    Switch('foto', 'photo_on', 'Foto do cadastro', 'Foto do cadastro na lista', '_foto', 'foto_do_cadastro',
           'mdi:account-box', 'photos_off'),
    Switch('malha', 'mesh_on', 'Malha facial', 'Malha facial na lista', '_malha', 'malha_facial', 'mdi:face-man-shimmer'),
    # só registro (log e atributos das Passagens); desligado, o modelo do ângulo não roda
    Switch('angulo', 'angle_on', 'Medir ângulo do rosto', 'Medir ângulo do rosto', '_angulo', 'medir_angulo_do_rosto',
           'mdi:angle-acute', 'angle_on'),
    Switch('marcar', 'marks_on', 'Marcar rostos no vídeo', 'Marcar rostos no vídeo', '_marcar', 'marcar_rostos_no_video',
           'mdi:selection'),
    # desligado, o App usa só a detecção de movimento dele, como numa câmera sem sensor
    Switch('movimento', 'motion_on', 'Usar o sensor de movimento', 'Usar o sensor de movimento da câmera', '_movimento',
           'usar_sensor_de_movimento', 'mdi:motion-sensor', 'motion_off', needs_sensor=True),
)


class Room:
    """Entidades de um ambiente."""

    def __init__(self, link: Publisher, camera: CameraConfig) -> None:
        self.link, self.camera = link, camera
        self.slug = camera.slug
        self.base = f'{PREFIX}/{self.slug}'
        self.device = {
            'identifiers': [f'{PREFIX}_{self.slug}'], 'name': f'Reconhecimento Facial - {camera.room}',
            'via_device': PREFIX, **MODEL,
        }
        # um atributo por interruptor de SWITCHES (o Publisher carrega os salvos)
        self.enabled = self.photo_on = self.confirm_on = self.motion_on = True
        self.mesh_on = self.angle_on = self.marks_on = False
        self.photos_pending = True  # republica a lista de quem está no ambiente
        self.boxes: list[list[float]] = []  # os quadrados de agora (em %)
        self.listed: Listed | None = None  # a lista de quem está no ambiente, para a página (None: só os nomes)
        self._last_marks: str | None = None
        self._last_countdown = '—'
        self._last_state: tuple | None = None
        self._last_light: str | None = None
        self._last_confirmed: str | None = None
        self.confirmed_names: list[str] = []  # quem está confirmado agora, para a página do App
        self._last_angle: str | None = None
        self._last_region: bool | None = None
        self._angle_sent_at = 0.0

    def announce(self, cli) -> None:
        c, b, s = self.camera, self.base, self.slug
        announce = self.link.announce
        announce(cli, 'sensor', s, '', self.device, f'sensor.quem_esta_{c.in_room.split()[0]}_{s}', {
            'name': f'Quem está {c.in_room}', 'state_topic': f'{b}/estado',
            'json_attributes_topic': f'{b}/atributos', 'icon': 'mdi:face-recognition',
        })
        # a imagem da malha separada saiu (a malha agora aparece na lista): apaga a entidade antiga
        cli.publish(f'homeassistant/camera/{PREFIX}_{s}_malha_imagem/config', '', retain=True)
        announce(cli, 'sensor', s, '_contagem', self.device, f'sensor.{s}_{c.empty}_em', {
            'name': f'{c.room} {c.empty} em', 'state_topic': f'{b}/contagem', 'icon': 'mdi:timer-sand',
        })
        announce(cli, 'camera', s, '_fotos', self.device, f'camera.fotos_quem_esta_{c.in_room.split()[0]}_{s}', {
            'name': f'Lista de quem está {c.in_room}', 'topic': f'{b}/fotos', 'icon': 'mdi:account-group',
        })
        announce(cli, 'sensor', s, '_passagens', self.device, f'sensor.passagens_{c.in_room.split()[0]}_{s}', {
            # uma mensagem só (JSON) muda o estado e os detalhes juntos, sem linha pela metade no histórico
            'name': f'Passagens {c.in_room}', 'state_topic': f'{b}/passagem', 'value_template': '{{ value_json.texto }}',
            'json_attributes_topic': f'{b}/passagem', 'icon': 'mdi:account-clock-outline',
        }, always_available=True)
        announce(cli, 'sensor', s, '_luz', self.device, f'sensor.luz_{c.in_room.split()[0]}_{s}', {
            # Luminosidade normal, Luminosidade baixa ou Infravermelho: o histórico do HA guarda cada troca
            'name': f'Luz {c.in_room}', 'state_topic': f'{b}/luz', 'icon': 'mdi:theme-light-dark',
        })
        # uma mensagem só (JSON) para os dois: o nome e a confiança mudam juntos
        announce(cli, 'sensor', s, '_confirmada', self.device, f'sensor.pessoa_confirmada_{c.in_room.split()[0]}_{s}', {
            'name': f'Pessoa confirmada {c.in_room}', 'state_topic': f'{b}/confirmada',
            'value_template': '{{ value_json.texto }}', 'json_attributes_topic': f'{b}/confirmada',
            'icon': 'mdi:account-check',
        })
        announce(cli, 'sensor', s, '_confianca', self.device,
                 f'sensor.confianca_da_pessoa_confirmada_{c.in_room.split()[0]}_{s}', {
            # menor semelhança dos quadros (0 a 100): não é porcentagem de certeza, por isso sem %
            'name': f'Confiança da pessoa confirmada {c.in_room}', 'state_topic': f'{b}/confirmada',
            'value_template': '{{ value_json.confianca }}', 'state_class': 'measurement', 'icon': 'mdi:gauge',
        })
        announce(cli, 'sensor', s, '_angulo_agora', self.device, f'sensor.angulo_do_rosto_{s}', {
            'name': f'Ângulo do rosto agora {c.in_room}', 'state_topic': f'{b}/angulo/agora', 'icon': 'mdi:angle-acute',
        })
        announce(cli, 'sensor', s, '_rostos', self.device, f'sensor.rostos_no_video_{s}', {
            # quantos rostos e, no atributo `rostos`, a caixa de cada um em % ([x, y, largura, altura]);
            # só muda com o interruptor "Marcar rostos no vídeo" ligado
            'name': f'Rostos no vídeo {c.of_room}', 'state_topic': f'{b}/rostos',
            'value_template': '{{ value_json.quantidade }}', 'json_attributes_topic': f'{b}/rostos',
            'icon': 'mdi:face-recognition',
        })
        announce(cli, 'binary_sensor', s, '_regiao_invalida', self.device, f'binary_sensor.regiao_de_exclusao_invalida_{s}', {
            'name': f'Região de exclusão inválida {c.in_room}', 'state_topic': f'{b}/regiao_invalida',
            'device_class': 'problem', 'icon': 'mdi:selection-off',
        })
        for switch in SWITCHES:
            if not switch.fits(c):  # a câmera não tem o recurso: sem interruptor (e apaga o de antes, se havia)
                cli.publish(f'homeassistant/switch/{PREFIX}_{s}{switch.suffix}/config', '', retain=True)
                continue
            announce(cli, 'switch', s, switch.suffix, self.device, f'switch.{switch.entity}_{s}', {
                'name': f'{switch.name} {c.of_room}', 'command_topic': f'{b}/{switch.command}/set',
                'state_topic': f'{b}/{switch.command}/estado', 'icon': switch.icon,
            })
            cli.subscribe(f'{b}/{switch.command}/set')
            cli.publish(f'{b}/{switch.command}/estado', 'ON' if self.is_on(switch) else 'OFF', retain=True)
        cli.publish(f'{b}/contagem', self._last_countdown, retain=True)
        self._last_marks = None
        self.marks([], cli)  # nenhum quadrado até a próxima detecção
        self.photos_pending = True  # republica a lista após reconectar
        self._last_state = None  # republica o estado após reconectar
        self._last_light = self._last_confirmed = self._last_angle = self._last_region = None

    def is_on(self, switch: Switch) -> bool:
        return getattr(self, switch.attr)

    def switches(self) -> list[Switch]:
        """Os interruptores que esta câmera tem."""
        return [switch for switch in SWITCHES if switch.fits(self.camera)]

    def turn(self, switch: Switch, on: bool, cli=None) -> bool:
        """Liga ou desliga, pelo HA ou pela página do App; o laço aplica na próxima volta. False: não foi possível gravar."""
        cli, saved = cli or self.link.cli, True
        if on != self.is_on(switch):
            setattr(self, switch.attr, on)
            log(f'{switch.name} {self.camera.of_room}: {"ligado" if on else "desligado"}')
            if switch.kept:
                saved = self.link.save_switches()
            self.photos_pending = True  # a lista pode mudar (com ou sem a foto ou a malha)
        if switch.attr == 'marks_on':
            self._last_marks = None  # ligado: a próxima detecção publica mesmo sem mudança
            if not on:
                self.marks([], cli)  # tira os quadrados do vídeo
        cli.publish(f'{self.base}/{switch.command}/estado', 'ON' if on else 'OFF', retain=True)
        return saved

    def on_message(self, cli, topic: str, text: str) -> bool:
        for switch in self.switches():
            if topic == f'{self.base}/{switch.command}/set':
                self.turn(switch, text.upper() == 'ON', cli)
                return True
        return False

    @property
    def shown(self) -> tuple[str, str]:
        """(quem está, luz) como publicados por último, para a página do App."""
        state = self._last_state
        return state[0] if state else '', self._last_light or ''

    @property
    def in_view(self) -> str:
        """Se alguém está à vista agora ou em quanto tempo o ambiente fica vazio, por extenso ('': ninguém)."""
        left = self._last_countdown
        return 'Visto agora' if left == 'agora' else f'Fora de vista, sai em {left}' if ':' in left else ''

    @property
    def angle_now(self) -> str:
        """Ângulo de quem está na imagem, como publicado por último."""
        return self._last_angle or ''

    @property
    def region_warning(self) -> bool:
        return self._last_region is True

    def state(self, text: str, attributes: dict) -> None:
        key = (text, json.dumps(attributes, sort_keys=True, default=str))
        if key == self._last_state:
            return
        self._last_state = key
        self.link.cli.publish(f'{self.base}/estado', text, retain=True)
        self.link.cli.publish(f'{self.base}/atributos', key[1], retain=True)
        log(f'{self.camera.room}: {text}')

    def marks(self, boxes: list[list[float]], cli=None) -> None:
        """Caixas dos rostos na imagem (em %), para o painel desenhar sobre o vídeo; só publica quando mudam."""
        self.boxes = boxes
        payload = json.dumps({'quantidade': len(boxes), 'rostos': boxes})
        if payload == self._last_marks:
            return
        self._last_marks = payload
        (cli or self.link.cli).publish(f'{self.base}/rostos', payload, retain=False)

    def light(self, mode: str) -> None:
        """Luz do ambiente (Luminosidade normal, Luminosidade baixa, Infravermelho ligado ou Desligado); só publica quando muda."""
        if mode != self._last_light:
            self._last_light = mode
            self.link.cli.publish(f'{self.base}/luz', mode, retain=True)

    def region_invalid(self, invalid: bool) -> None:
        """A região de exclusão deixou de ser válida e espera a revalidação; só publica quando muda."""
        if invalid != self._last_region:
            self._last_region = invalid
            self.link.cli.publish(f'{self.base}/regiao_invalida', 'ON' if invalid else 'OFF', retain=True)

    def angle(self, text: str) -> None:
        """Ângulo de quem está na imagem; só publica quando muda, no máximo uma vez a cada ANGLE_INTERVAL s."""
        text = text[:STATE_MAX]
        now = time.monotonic()
        if text != self._last_angle and (self._last_angle is None or now - self._angle_sent_at >= ANGLE_INTERVAL):
            self._last_angle, self._angle_sent_at = text, now
            self.link.cli.publish(f'{self.base}/angulo/agora', text, retain=True)

    def confirmed(self, text: str, people: list[dict], last: dict | None) -> None:
        """Pessoa confirmada no ambiente e a confiança (a menor, se houver mais de uma); só publica quando muda."""
        self.confirmed_names = [p['nome'] for p in people]
        payload = json.dumps({
            'texto': text, 'confianca': min((p['confianca'] for p in people), default=None), 'pessoas': people,
            'ultima': last,
        }, ensure_ascii=False)
        if payload != self._last_confirmed:
            self._last_confirmed = payload
            self.link.cli.publish(f'{self.base}/confirmada', payload, retain=True)

    def passage(self, passage: dict) -> None:
        """Uma passagem terminada (só texto e números): o histórico do HA guarda cada uma."""
        self.link.cli.publish(f'{self.base}/passagem', json.dumps(passage, ensure_ascii=False), retain=True)

    def countdown(self, text: str) -> None:
        """Tempo (mm:ss) até o ambiente ficar vazio; só publica quando muda."""
        if text != self._last_countdown:
            self._last_countdown = text
            self.link.cli.publish(f'{self.base}/contagem', text, retain=True)

    def photos(self, jpeg: bytes) -> None:
        # lista de quem está no ambiente (com a malha, se ligada), só para a tela: não retida nem gravada
        self.link.send_image(f'{self.base}/fotos', jpeg)


class Publisher:
    def __init__(self, cameras: list[CameraConfig], shared: str = '') -> None:
        service = mqtt_service()
        self.rooms = [Room(self, c) for c in cameras]
        # interruptor geral (desligado, nenhuma câmera é processada) e os de cada ambiente, salvos em /data
        self.all_on, kept = storage.load_switches()
        for room in self.rooms:
            for switch in SWITCHES:
                if room.slug in kept.get(switch.kept, ()):  # fora do padrão do interruptor
                    setattr(room, switch.attr, not getattr(room, switch.attr))
        self.shared_slug = shared or self.rooms[0].slug  # entidades comuns: IDs do primeiro ambiente (compatibilidade)
        self._announced: dict[str, set[str]] = {}  # ambiente -> tópicos em que as entidades dele foram anunciadas
        self.base = f'{PREFIX}/{self.shared_slug}'
        self.availability = f'{self.base}/status'
        self.gallery_pending = True  # republica a lista e a imagem da galeria
        self.images_after = 0.0  # só envia imagens depois disto: o HA precisa ouvir as câmeras novas
        self.enroll_name = ''  # campo "Nome para cadastrar"
        self.enroll_requested = False  # botão "Cadastrar pessoa" apertado
        self.id_options: list[str] = []  # lista "ID para editar" ("Nome (FACE-XXXXXXXX)")
        self.edit_id = ''  # ID escolhido na lista
        self.edit_name = ''  # campo "Novo nome do ID"
        self.suspended_options: list[str] = []  # lista "Amostra suspensa para restaurar"
        self.restore_choice = NO_SUSPENDED
        self.restore_requested = False  # botão "Restaurar amostra suspensa" apertado
        self._last_restore = ''
        self.pair_options: list[str] = []  # lista "Par parecido"
        self.pair_choice = NO_PAIR
        self.different_requested = False  # botão "São pessoas diferentes" apertado
        self.undo_different_requested = False  # botão "Desfazer pessoas diferentes" apertado
        self._last_pair = ''
        self.rename_requested = False  # botão "Renomear ID" apertado
        self.delete_requested = False  # botão "Apagar ID" apertado
        self.delete_name = ''  # campo "Nome para confirmar" (exigido para apagar quem tem nome)
        self.was_person_requested = False  # botão "É esta pessoa" apertado
        self.person_options: list[str] = []  # lista "Pessoa certa" (só quem tem nome)
        self.person_choice = CHOOSE_PERSON
        self._last_delete = ''
        self.photo_reset_requested = False  # botão "Trocar foto do ID" apertado
        self.photo_stop_requested = False  # botão "Parar Trocar foto" apertado
        self.photo_cancel_requested = False  # botão "Cancelar e voltar foto" apertado
        self._photo_left = '—'  # tempo restante do Trocar foto publicado por último
        self.guided_requested = False  # botão "Juntar amostras do ID" apertado
        self.guided_cancel_requested = False  # botão "Cancelar e descartar" apertado
        self.guided_stop_requested = False  # botão "Parar e guardar" apertado
        self.video_delete_requested = False  # botão "Apagar vídeo" apertado
        self._guided_left = '—'  # tempo restante publicado por último
        self.guided_seconds = saved_guided_seconds()  # campo "Tempo do Juntar amostras" (salvo em /data)
        prefs = storage.load_prefs()
        self.photo_seconds = photo_seconds(prefs.get('photo_swap_seconds', photo_swap.DURATION))  # salvo em /data
        self.record_guided = prefs.get('record_guided') is True  # "Gravar vídeo do Juntar amostras" (vem desligado)
        self._video = '—'  # situação dos vídeos publicada por último
        rooms = [r.camera.room for r in self.rooms]
        # campo "Câmera do Juntar amostras" (salvo em /data): só essa câmera conta no cadastro guiado
        self.guided_room = prefs.get('guided_room') if prefs.get('guided_room') in rooms else rooms[0]
        # campo "Câmera do Trocar foto" (salvo em /data): só essa câmera troca a foto
        self.photo_room = prefs.get('photo_swap_room') if prefs.get('photo_swap_room') in rooms else rooms[0]
        self.photo_text = ''
        self._last_edit = ''
        self.guided_text = ''
        self._new_person = False
        self._flush: dict[str, tuple[float, bytes]] = {}  # tópico -> (quando, imagem) da cópia que falta enviar
        self._last_enroll_status = ''
        self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f'{PREFIX}_{self.shared_slug}')
        if service.get('username'):
            self.cli.username_pw_set(service['username'], service.get('password'))
        self.cli.will_set(self.availability, 'offline', retain=True)
        self.cli.on_connect = self._on_connect
        self.cli.on_message = self._on_message
        # sem esperar: com o broker fora do ar, a thread do paho tenta até ele voltar
        self.cli.connect_async(service['host'], int(service['port']))
        self.cli.loop_start()

    # --------------------------------------------------------- discovery ---
    def announce(self, cli, kind: str, slug: str, suffix: str, device: dict, entity_id: str | None, config: dict,
                 always_available: bool = False) -> None:
        """Anuncia a entidade no HA. `always_available`: não fica indisponível com o App fora (o valor
        guardado continua valendo, ex.: a última passagem; senão cada reinício vira linha no histórico)."""
        uid = f'{PREFIX}_{slug}{suffix}'
        availability = {} if always_available else {'availability_topic': self.availability}
        config = {'unique_id': uid, **availability, 'device': device, **config}
        if entity_id:
            config['default_entity_id'] = entity_id  # só vale para entidade nova (as que já existem não mudam)
        topic = f'homeassistant/{kind}/{uid}/config'
        if device is not SHARED_DEVICE:
            self._announced.setdefault(slug, set()).add(topic)
        cli.publish(topic, json.dumps(config), retain=True)

    def forget_room(self, slug: str) -> None:
        """A câmera foi removida: o HA apaga as entidades dela. As comuns ficam."""
        for topic in sorted(self._announced.pop(slug, ())):
            self.cli.publish(topic, '', retain=True)

    def _shared(self, cli, kind: str, suffix: str, config: dict, entity_id: str | None = None) -> None:
        self.announce(cli, kind, self.shared_slug, suffix, SHARED_DEVICE, entity_id, config)

    def save_switches(self) -> bool:
        # as chaves dizem o que foge do padrão: "..._off" lista os desligados, "angle_on" os ligados
        return storage.save_switches(self.all_on, {
            switch.kept: {r.slug for r in self.rooms if r.is_on(switch) != switch.kept.endswith('_off')}
            for switch in SWITCHES if switch.kept})

    def room_active(self, room: Room) -> bool:
        """O ambiente é processado: interruptor geral e o do ambiente ligados."""
        return self.all_on and room.enabled

    def _on_connect(self, cli, _userdata=None, _flags=None, reason=None, _properties=None):
        if reason is not None and reason.is_failure:
            log(f'O broker MQTT recusou a conexão: {reason}')  # o paho tenta de novo sozinho
            return
        log('MQTT conectado')
        b = self.base
        for room in self.rooms:
            room.announce(cli)
        # sufixo diferente do interruptor do ambiente: as entidades comuns usam o slug do primeiro ambiente
        self._shared(cli, 'switch', '_geral_ligado', {
            'name': 'Reconhecimento facial (todas as câmeras)', 'command_topic': f'{b}/geral/set',
            'state_topic': f'{b}/geral/estado', 'icon': 'mdi:face-recognition',
        }, 'switch.reconhecimento_facial_geral')  # switch.reconhecimento_facial é o do Supervisor (liga o App)
        self._shared(cli, 'text', '_nome_cadastro', {
            'name': 'Nome para cadastrar', 'command_topic': f'{b}/cadastro/nome/set',
            'state_topic': f'{b}/cadastro/nome', 'min': 0, 'max': 40, 'icon': 'mdi:account-edit',
        })
        self._shared(cli, 'button', '_cadastrar', {
            'name': 'Cadastrar pessoa', 'command_topic': f'{b}/cadastro/iniciar', 'icon': 'mdi:account-plus',
        })
        self._shared(cli, 'sensor', '_cadastro', {
            'name': 'Cadastro de rosto', 'state_topic': f'{b}/cadastro/status', 'icon': 'mdi:account-clock',
        })
        self._shared(cli, 'binary_sensor', '_pessoa_nova', {
            'name': 'Pessoa nova para cadastrar', 'state_topic': f'{b}/cadastro/pessoa_nova',
            'icon': 'mdi:account-question',
        })
        self._shared(cli, 'camera', '_foto_nova', {
            'name': 'Rosto da pessoa nova', 'topic': f'{b}/cadastro/foto', 'icon': 'mdi:account-box',
        })
        self._shared(cli, 'sensor', '_cadastrados', {
            'name': 'Pessoas cadastradas', 'state_topic': f'{b}/galeria/estado',
            'json_attributes_topic': f'{b}/galeria/atributos', 'unit_of_measurement': 'IDs',
            'icon': 'mdi:card-account-details',
        })
        self._shared(cli, 'camera', '_galeria', {
            'name': 'Galeria de cadastrados', 'topic': f'{b}/galeria/imagem', 'icon': 'mdi:account-box-multiple',
        })
        self._shared(cli, 'sensor', '_amostras_id', {
            # de onde veio cada amostra do ID escolhido em "ID para editar"
            'name': 'Amostras do ID escolhido', 'state_topic': f'{b}/galeria/amostras_id',
            'json_attributes_topic': f'{b}/galeria/amostras_id/atributos', 'unit_of_measurement': 'amostras',
            'icon': 'mdi:image-search-outline',
        }, 'sensor.reconhecimento_facial_amostras_do_id_escolhido')
        self._shared(cli, 'sensor', '_amostras_suspeitas', {
            # só avisa: quantas amostras podem ser de outra pessoa; quais e por quê vai nos atributos
            'name': 'Amostras suspeitas', 'state_topic': f'{b}/galeria/suspeitas',
            'json_attributes_topic': f'{b}/galeria/suspeitas/atributos', 'unit_of_measurement': 'amostras',
            'icon': 'mdi:account-alert',
        }, 'sensor.reconhecimento_facial_amostras_suspeitas')
        self._shared(cli, 'sensor', '_amostras_suspensas', {
            'name': 'Amostras suspensas', 'state_topic': f'{b}/galeria/suspensas',
            'json_attributes_topic': f'{b}/galeria/suspensas/atributos', 'unit_of_measurement': 'amostras',
            'icon': 'mdi:account-cancel',
        }, 'sensor.reconhecimento_facial_amostras_suspensas')
        self._shared(cli, 'button', '_restaurar', {
            'name': 'Restaurar amostra suspensa', 'command_topic': f'{b}/editar/restaurar', 'icon': 'mdi:restore',
        }, 'button.reconhecimento_facial_restaurar_amostra_suspensa')
        self._shared(cli, 'sensor', '_restaurar_resultado', {
            'name': 'Restaurar amostra - resultado', 'state_topic': f'{b}/editar/restaurar/status',
            'icon': 'mdi:restore',
        }, 'sensor.reconhecimento_facial_restaurar_amostra_resultado')
        self._announce_suspended(cli)
        self._shared(cli, 'sensor', '_pares', {
            # cadastros tão parecidos que o App não suspende nada entre eles sem a confirmação do usuário
            'name': 'Pares parecidos', 'state_topic': f'{b}/galeria/pares',
            'json_attributes_topic': f'{b}/galeria/pares/atributos', 'unit_of_measurement': 'pares',
            'icon': 'mdi:account-multiple',
        }, 'sensor.reconhecimento_facial_pares_parecidos')
        self._shared(cli, 'button', '_par_diferentes', {
            'name': 'São pessoas diferentes', 'command_topic': f'{b}/editar/par/diferentes', 'icon': 'mdi:account-multiple-check',
        }, 'button.reconhecimento_facial_sao_pessoas_diferentes')
        self._shared(cli, 'button', '_par_desfazer', {
            'name': 'Desfazer pessoas diferentes', 'command_topic': f'{b}/editar/par/desfazer', 'icon': 'mdi:undo',
        }, 'button.reconhecimento_facial_desfazer_pessoas_diferentes')
        self._shared(cli, 'sensor', '_par_resultado', {
            'name': 'Pessoas diferentes - resultado', 'state_topic': f'{b}/editar/par/status',
            'icon': 'mdi:account-multiple-check',
        }, 'sensor.reconhecimento_facial_pessoas_diferentes_resultado')
        self._announce_pairs(cli)
        self._announce_id_list(cli)
        self._shared(cli, 'text', '_editar_nome', {
            'name': 'Novo nome do ID', 'command_topic': f'{b}/editar/nome/set',
            'state_topic': f'{b}/editar/nome', 'min': 0, 'max': 40, 'icon': 'mdi:rename',
        })
        self._shared(cli, 'button', '_renomear', {
            'name': 'Renomear ID', 'command_topic': f'{b}/editar/renomear', 'icon': 'mdi:account-check',
        })
        self._shared(cli, 'text', '_apagar_nome', {
            'name': 'Nome para confirmar', 'command_topic': f'{b}/editar/apagar/nome/set',
            'state_topic': f'{b}/editar/apagar/nome', 'min': 0, 'max': 40, 'icon': 'mdi:form-textbox',
        }, 'text.reconhecimento_facial_nome_para_apagar')
        self._shared(cli, 'button', '_apagar', {
            'name': 'Apagar ID', 'command_topic': f'{b}/editar/apagar', 'icon': 'mdi:account-remove',
        }, 'button.reconhecimento_facial_apagar_id')
        self._announce_people(cli)
        self._shared(cli, 'button', '_era', {
            # o visitante escolhido em "ID para editar" era a pessoa da lista: sai sem passar nada a ela
            'name': 'É esta pessoa', 'command_topic': f'{b}/editar/era', 'icon': 'mdi:account-arrow-right',
        }, 'button.reconhecimento_facial_e_esta_pessoa')
        self._shared(cli, 'sensor', '_apagar_resultado', {
            'name': 'Apagar ID - resultado', 'state_topic': f'{b}/editar/apagar/status', 'icon': 'mdi:account-remove',
        }, 'sensor.reconhecimento_facial_apagar_id_resultado')
        self._shared(cli, 'button', '_trocar_foto', {
            # a foto atual fica até chegar uma aceitável (ex.: mão na frente do rosto que o App não viu)
            'name': 'Trocar foto do ID', 'command_topic': f'{b}/editar/trocar_foto', 'icon': 'mdi:camera-retake',
        }, 'button.reconhecimento_facial_trocar_foto_do_id')
        self._shared(cli, 'number', '_trocar_foto_tempo', {
            'name': 'Tempo do Trocar foto', 'command_topic': f'{b}/editar/trocar_foto/tempo/set',
            'state_topic': f'{b}/editar/trocar_foto/tempo', 'min': photo_swap.MIN_DURATION,
            'max': photo_swap.MAX_DURATION, 'step': 10, 'unit_of_measurement': 's', 'mode': 'slider',
            'icon': 'mdi:timer-cog-outline',
        }, 'number.reconhecimento_facial_tempo_do_trocar_foto')
        self._shared(cli, 'sensor', '_trocar_foto_falta', {
            'name': 'Tempo restante do Trocar foto', 'state_topic': f'{b}/editar/trocar_foto/falta',
            'icon': 'mdi:timer-sand',
        }, 'sensor.reconhecimento_facial_tempo_restante_trocar_foto')
        self._shared(cli, 'sensor', '_trocar_foto_resultado', {
            'name': 'Trocar foto - resultado', 'state_topic': f'{b}/editar/trocar_foto/status',
            'icon': 'mdi:camera-retake',
        }, 'sensor.reconhecimento_facial_trocar_foto_resultado')
        self._shared(cli, 'button', '_trocar_foto_parar', {
            # encerra antes do tempo: fica a foto nova, se veio alguma aceitável; senão a anterior
            'name': 'Parar Trocar foto', 'command_topic': f'{b}/editar/trocar_foto/parar', 'icon': 'mdi:stop-circle-outline',
        }, 'button.reconhecimento_facial_parar_trocar_foto')
        self._shared(cli, 'button', '_trocar_foto_cancelar', {
            # encerra e volta a foto de antes da troca, mesmo se veio uma nova
            'name': 'Cancelar e voltar foto', 'command_topic': f'{b}/editar/trocar_foto/cancelar', 'icon': 'mdi:undo',
        }, 'button.reconhecimento_facial_cancelar_voltar_foto')
        self._shared(cli, 'select', '_trocar_foto_camera', {
            'name': 'Câmera do Trocar foto', 'command_topic': f'{b}/editar/trocar_foto/camera/set',
            'state_topic': f'{b}/editar/trocar_foto/camera', 'options': [r.camera.room for r in self.rooms],
            'icon': 'mdi:cctv',
        }, 'select.reconhecimento_facial_camera_do_trocar_foto')
        self._shared(cli, 'button', '_juntar_amostras', {
            'name': 'Juntar amostras do ID', 'command_topic': f'{b}/editar/juntar', 'icon': 'mdi:account-sync',
        })
        self._shared(cli, 'sensor', '_edicao', {
            'name': 'Edição de nomes', 'state_topic': f'{b}/editar/status', 'icon': 'mdi:account-edit',
        })
        self._shared(cli, 'sensor', '_juntar_resultado', {
            # o HA recusa estado com mais de 255 caracteres (o sensor fica "unknown"): o estado é o
            # resumo e o texto inteiro, com as etapas de cada luz, vai no atributo `texto`
            'name': 'Juntar amostras - resultado', 'state_topic': f'{b}/editar/juntar/status',
            'value_template': '{{ value_json.resumo }}', 'json_attributes_topic': f'{b}/editar/juntar/status',
            'icon': 'mdi:account-sync',
        }, 'sensor.reconhecimento_facial_juntar_amostras_resultado')
        self._shared(cli, 'number', '_juntar_tempo', {
            'name': 'Tempo do Juntar amostras', 'command_topic': f'{b}/editar/juntar/tempo/set',
            'state_topic': f'{b}/editar/juntar/tempo', 'min': MIN_DURATION, 'max': MAX_DURATION, 'step': 5,
            'unit_of_measurement': 's', 'mode': 'slider', 'icon': 'mdi:timer-cog-outline',
        }, 'number.reconhecimento_facial_tempo_do_juntar_amostras')
        self._shared(cli, 'button', '_juntar_cancelar', {
            # descarta o que foi juntado; para guardar antes do tempo, "Parar e guardar"
            'name': 'Cancelar e descartar amostras', 'command_topic': f'{b}/editar/juntar/cancelar', 'icon': 'mdi:cancel',
        }, 'button.reconhecimento_facial_cancelar_descartar_amostras')
        self._shared(cli, 'sensor', '_juntar_falta', {
            # contagem regressiva do Juntar amostras ('43 s'), separada do resultado (texto curto)
            'name': 'Tempo restante do Juntar amostras', 'state_topic': f'{b}/editar/juntar/falta',
            'icon': 'mdi:timer-sand',
        }, 'sensor.reconhecimento_facial_tempo_restante_juntar_amostras')
        self._shared(cli, 'button', '_juntar_parar', {
            'name': 'Parar e guardar amostras', 'command_topic': f'{b}/editar/juntar/parar',
            'icon': 'mdi:stop-circle-outline',
        }, 'button.reconhecimento_facial_parar_guardar_amostras')
        self._shared(cli, 'switch', '_juntar_gravar', {
            'name': 'Gravar vídeo do Juntar amostras', 'command_topic': f'{b}/editar/juntar/gravar/set',
            'state_topic': f'{b}/editar/juntar/gravar', 'icon': 'mdi:record-rec',
        }, 'switch.reconhecimento_facial_gravar_video_do_juntar_amostras')
        self._shared(cli, 'sensor', '_juntar_video', {
            'name': 'Vídeo do Juntar amostras', 'state_topic': f'{b}/editar/juntar/video', 'icon': 'mdi:filmstrip',
        }, 'sensor.reconhecimento_facial_video_do_juntar_amostras')
        self._shared(cli, 'button', '_juntar_video_apagar', {
            # o vídeo do ID escolhido; o resultado aparece no sensor do vídeo
            'name': 'Apagar vídeo do Juntar amostras', 'command_topic': f'{b}/editar/juntar/video/apagar',
            'icon': 'mdi:delete-outline',
        }, 'button.reconhecimento_facial_apagar_video_do_juntar_amostras')
        self._shared(cli, 'select', '_juntar_camera', {
            # só a câmera escolhida conta: outra pessoa sozinha em outro ambiente não entra no cadastro
            'name': 'Câmera do Juntar amostras', 'command_topic': f'{b}/editar/juntar/camera/set',
            'state_topic': f'{b}/editar/juntar/camera', 'options': [r.camera.room for r in self.rooms],
            'icon': 'mdi:cctv',
        }, 'select.reconhecimento_facial_camera_do_juntar_amostras')
        self.gallery_pending = True
        self.images_after = time.monotonic() + IMAGES_DELAY
        for topic in ('geral/set', 'cadastro/nome/set', 'cadastro/iniciar', 'editar/id/set', 'editar/nome/set', 'editar/renomear',
                      'editar/juntar', 'editar/juntar/tempo/set', 'editar/juntar/cancelar', 'editar/juntar/parar',
                      'editar/juntar/camera/set', 'editar/juntar/gravar/set',
                      'editar/juntar/video/apagar', 'editar/id', 'editar/trocar_foto', 'editar/trocar_foto/tempo/set',
                      'editar/trocar_foto/camera/set', 'editar/trocar_foto/parar',
                      'editar/trocar_foto/cancelar', 'editar/restaurar', 'editar/restaurar/escolha/set',
                      'editar/par/escolha/set', 'editar/par/diferentes', 'editar/par/desfazer',
                      'editar/apagar', 'editar/apagar/nome/set', 'editar/era', 'editar/era/escolha/set'):
            cli.subscribe(f'{b}/{topic}')
        cli.subscribe('homeassistant/status')  # HA reiniciou: republica as imagens (não são retidas)
        cli.publish(f'{b}/geral/estado', 'ON' if self.all_on else 'OFF', retain=True)
        cli.publish(f'{b}/cadastro/nome', self.enroll_name, retain=True)
        cli.publish(f'{b}/editar/nome', self.edit_name, retain=True)
        cli.publish(f'{b}/editar/status', self._last_edit or EDIT_HINT, retain=True)
        cli.publish(f'{b}/editar/apagar/nome', self.delete_name, retain=True)
        cli.publish(f'{b}/editar/apagar/status', self._last_delete or DELETE_HINT, retain=True)
        cli.publish(f'{b}/editar/era/escolha', self.person_choice, retain=True)
        cli.publish(f'{b}/editar/juntar/status', guided_payload(self.guided_text or GUIDED_HINT), retain=True)
        cli.publish(f'{b}/editar/juntar/tempo', f'{self.guided_seconds:g}', retain=True)
        cli.publish(f'{b}/editar/juntar/falta', self._guided_left, retain=True)
        cli.publish(f'{b}/editar/trocar_foto/tempo', f'{self.photo_seconds:g}', retain=True)
        cli.publish(f'{b}/editar/trocar_foto/falta', self._photo_left, retain=True)
        cli.publish(f'{b}/editar/trocar_foto/camera', self.photo_room, retain=True)
        cli.publish(f'{b}/editar/trocar_foto/status', self.photo_text or PHOTO_HINT, retain=True)
        cli.publish(f'{b}/editar/juntar/camera', self.guided_room, retain=True)
        cli.publish(f'{b}/editar/juntar/gravar', 'ON' if self.record_guided else 'OFF', retain=True)
        cli.publish(f'{b}/editar/juntar/video', self._video, retain=True)
        cli.publish(f'{b}/editar/restaurar/escolha', self.restore_choice, retain=True)
        cli.publish(f'{b}/editar/restaurar/status', self._last_restore or RESTORE_HINT, retain=True)
        cli.publish(f'{b}/editar/par/escolha', self.pair_choice, retain=True)
        cli.publish(f'{b}/editar/par/status', self._last_pair or PAIR_HINT, retain=True)
        cli.publish(f'{b}/cadastro/pessoa_nova', 'ON' if self._new_person else 'OFF', retain=True)
        cli.publish(self.availability, 'online', retain=True)
        self.enroll_status(self._last_enroll_status or READY, force=True)

    def _announce_suspended(self, cli) -> None:
        self._shared(cli, 'select', '_restaurar_escolha', {
            'name': 'Amostra suspensa para restaurar', 'command_topic': f'{self.base}/editar/restaurar/escolha/set',
            'state_topic': f'{self.base}/editar/restaurar/escolha', 'options': self.suspended_options or [NO_SUSPENDED],
            'icon': 'mdi:playlist-check',
        }, 'select.reconhecimento_facial_amostra_suspensa')

    def _announce_pairs(self, cli) -> None:
        self._shared(cli, 'select', '_par_escolha', {
            'name': 'Par parecido', 'command_topic': f'{self.base}/editar/par/escolha/set',
            'state_topic': f'{self.base}/editar/par/escolha', 'icon': 'mdi:account-multiple',
            'options': [CHOOSE_PAIR, *self.pair_options] if self.pair_options else [NO_PAIR],
        }, 'select.reconhecimento_facial_par_parecido')

    def _announce_people(self, cli) -> None:
        self._shared(cli, 'select', '_era_escolha', {
            'name': 'Pessoa certa', 'command_topic': f'{self.base}/editar/era/escolha/set',
            'state_topic': f'{self.base}/editar/era/escolha', 'options': [CHOOSE_PERSON, *self.person_options],
            'icon': 'mdi:account-question',
        }, 'select.reconhecimento_facial_pessoa_certa')

    def _announce_id_list(self, cli) -> None:
        self._shared(cli, 'select', '_editar_id', {
            'name': 'ID para editar', 'command_topic': f'{self.base}/editar/id/set',
            'state_topic': f'{self.base}/editar/id', 'options': self.id_options or ['Ninguém cadastrado'],
            'icon': 'mdi:card-account-details-outline',
        })

    # ---------------------------------------------------------- comandos ---
    def _on_message(self, cli, _userdata, msg):
        """Um erro aqui encerraria a thread do paho: o App seguiria rodando, mas mudo e surdo no HA."""
        try:
            self._handle_message(cli, msg)
        except Exception as e:  # noqa: BLE001
            if (text := error_text(f'comando {msg.topic}', e)) is not None:
                log(text)

    def _handle_message(self, cli, msg) -> None:
        text = msg.payload.decode(errors='ignore').strip()
        if msg.topic == 'homeassistant/status':
            if text == 'online':
                self._ha_restarted()
            return
        if any(room.on_message(cli, msg.topic, text) for room in self.rooms):
            return
        command = msg.topic.removeprefix(f'{self.base}/')
        if command in self.REQUESTS:
            setattr(self, self.REQUESTS[command], True)
        elif command in self.COMMANDS:
            self.COMMANDS[command](self, cli, text)

    def _ha_restarted(self) -> None:
        self.gallery_pending = True
        for room in self.rooms:
            room.photos_pending = True
            room._last_marks = None  # o sensor de rostos não é retido: a próxima detecção republica
        self.images_after = time.monotonic() + IMAGES_DELAY

    def _set_all(self, cli, text: str) -> None:
        self.turn_all(text.upper() == 'ON', cli)

    def turn_all(self, on: bool, cli=None) -> bool:
        """Interruptor geral, pelo HA ou pela página do App. False: não foi possível gravar."""
        saved = True
        if on != self.all_on:
            self.all_on = on
            log(f'Reconhecimento facial {"ligado" if on else "desligado"} em todas as câmeras')
            saved = self.save_switches()
        (cli or self.cli).publish(f'{self.base}/geral/estado', 'ON' if on else 'OFF', retain=True)
        return saved

    def _set_enroll_name(self, cli, text: str) -> None:
        self.enroll_name = text[:40]
        cli.publish(f'{self.base}/cadastro/nome', self.enroll_name, retain=True)

    def _choose_id(self, cli, text: str) -> None:
        self.edit_id = text
        cli.publish(f'{self.base}/editar/id', text, retain=True)
        current = text.rsplit(' (', 1)[0] if text.endswith(')') else ''
        self.edit_name = '' if current == 'Visitante' else current  # já vem com o nome atual
        cli.publish(f'{self.base}/editar/nome', self.edit_name, retain=True)
        self._set_delete_name(cli, '')  # a confirmação digitada valia só para o ID de antes

    def _set_delete_name(self, cli, text: str) -> None:
        self.delete_name = text[:40]
        cli.publish(f'{self.base}/editar/apagar/nome', self.delete_name, retain=True)

    def _choose_person(self, cli, text: str) -> None:
        if text in [CHOOSE_PERSON, *self.person_options]:
            self.person_choice = text
        cli.publish(f'{self.base}/editar/era/escolha', self.person_choice, retain=True)

    def _restore_id(self, _cli, text: str) -> None:
        """Escolha guardada (retida) de antes de o App reiniciar: o HA continua mostrando esse ID na lista,
        então o App volta a usá-lo (senão Juntar amostras e Renomear pediam um ID)."""
        if not self.edit_id and text and (not self.id_options or text in self.id_options):
            self.edit_id = text
            log(f'ID escolhido antes de reiniciar: {text}')

    def _set_edit_name(self, cli, text: str) -> None:
        self.edit_name = text[:40]
        cli.publish(f'{self.base}/editar/nome', self.edit_name, retain=True)

    def _choose_suspended(self, cli, text: str) -> None:
        if text in self.suspended_options:
            self.restore_choice = text
        cli.publish(f'{self.base}/editar/restaurar/escolha', self.restore_choice, retain=True)

    def _choose_pair(self, cli, text: str) -> None:
        if text in self.pair_options:
            self.pair_choice = text
        cli.publish(f'{self.base}/editar/par/escolha', self.pair_choice, retain=True)

    def _set_photo_room(self, cli, text: str) -> None:
        self._choose_room(cli, text, 'photo_room', 'photo_swap_room', 'Trocar foto', 'trocar_foto')

    def _set_guided_room(self, cli, text: str) -> None:
        self._choose_room(cli, text, 'guided_room', 'guided_room', 'Juntar amostras', 'juntar')

    def _set_record_guided(self, cli, text: str) -> None:
        on = text.upper() == 'ON'
        if on != self.record_guided:
            self.record_guided = on
            storage.save_prefs({**storage.load_prefs(), 'record_guided': on})
            log(f'Gravar vídeo do Juntar amostras: {"ligado" if on else "desligado"}')
        cli.publish(f'{self.base}/editar/juntar/gravar', 'ON' if on else 'OFF', retain=True)

    def _set_photo_seconds(self, cli, text: str) -> None:
        seconds = photo_seconds(text, self.photo_seconds)
        self._choose_seconds(cli, seconds, 'photo_seconds', 'photo_swap_seconds', 'Trocar foto', 'trocar_foto')

    def _set_guided_seconds(self, cli, text: str) -> None:
        seconds = guided_seconds(text, self.guided_seconds)
        self._choose_seconds(cli, seconds, 'guided_seconds', 'guided_seconds', 'Juntar amostras', 'juntar')

    def _choose_room(self, cli, room: str, attr: str, pref: str, label: str, topic: str) -> None:
        """Câmera do Trocar foto ou do Juntar amostras: guarda a escolha (só um ambiente que existe)."""
        if room in [r.camera.room for r in self.rooms] and room != getattr(self, attr):
            setattr(self, attr, room)
            storage.save_prefs({**storage.load_prefs(), pref: room})
            log(f'Câmera do {label}: {room}')
        cli.publish(f'{self.base}/editar/{topic}/camera', getattr(self, attr), retain=True)

    def _choose_seconds(self, cli, seconds: float, attr: str, pref: str, label: str, topic: str) -> None:
        """Tempo do Trocar foto ou do Juntar amostras: guarda a escolha."""
        if seconds != getattr(self, attr):
            setattr(self, attr, seconds)
            storage.save_prefs({**storage.load_prefs(), pref: seconds})
            log(f'Tempo do {label}: {seconds:g} s')
        cli.publish(f'{self.base}/editar/{topic}/tempo', f'{seconds:g}', retain=True)

    # botões: só marcam o pedido, que o laço principal atende
    REQUESTS = {
        'cadastro/iniciar': 'enroll_requested',
        'editar/renomear': 'rename_requested',
        'editar/apagar': 'delete_requested',
        'editar/era': 'was_person_requested',
        'editar/restaurar': 'restore_requested',
        'editar/par/diferentes': 'different_requested',
        'editar/par/desfazer': 'undo_different_requested',
        'editar/trocar_foto': 'photo_reset_requested',
        'editar/trocar_foto/parar': 'photo_stop_requested',
        'editar/trocar_foto/cancelar': 'photo_cancel_requested',
        'editar/juntar': 'guided_requested',
        'editar/juntar/parar': 'guided_stop_requested',
        'editar/juntar/cancelar': 'guided_cancel_requested',
        'editar/juntar/video/apagar': 'video_delete_requested',
    }
    COMMANDS = {
        'geral/set': _set_all,
        'cadastro/nome/set': _set_enroll_name,
        'editar/id/set': _choose_id,
        'editar/id': _restore_id,
        'editar/nome/set': _set_edit_name,
        'editar/apagar/nome/set': _set_delete_name,
        'editar/era/escolha/set': _choose_person,
        'editar/restaurar/escolha/set': _choose_suspended,
        'editar/par/escolha/set': _choose_pair,
        'editar/trocar_foto/camera/set': _set_photo_room,
        'editar/trocar_foto/tempo/set': _set_photo_seconds,
        'editar/juntar/camera/set': _set_guided_room,
        'editar/juntar/tempo/set': _set_guided_seconds,
        'editar/juntar/gravar/set': _set_record_guided,
    }

    def choose(self, topic: str, value: str) -> None:
        """Uma escolha feita na página do App: vale o mesmo que a do painel do HA, que passa a mostrá-la."""
        self.COMMANDS[topic](self, self.cli, value)

    def selected_id(self) -> str:
        """ID escolhido na lista "Nome (FACE-XXXXXXXX)"."""
        return self._id_in(self.edit_id)

    def chosen_person(self) -> str:
        """ID escolhido na lista "Pessoa certa"."""
        return self._id_in(self.person_choice)

    @staticmethod
    def _id_in(option: str) -> str:
        return option.rsplit('(', 1)[-1].rstrip(')') if option.endswith(')') else ''

    # ---------------------------------------------------------- publicar ---
    def enroll_status(self, msg: str, force: bool = False) -> None:
        msg = msg[:STATE_MAX]  # maior que isso, o HA mostraria "desconhecido"
        if msg != self._last_enroll_status or force:
            self._last_enroll_status = msg
            self.cli.publish(f'{self.base}/cadastro/status', msg, retain=True)

    def new_person(self, active: bool) -> None:
        if active != self._new_person:
            self._new_person = active
            self.cli.publish(f'{self.base}/cadastro/pessoa_nova', 'ON' if active else 'OFF', retain=True)

    def gallery(self, items: list[dict], jpeg: bytes) -> None:
        # lista de cadastrados (retida, só dados) e a imagem com as fotos (não retida, só para a tela)
        self.cli.publish(f'{self.base}/galeria/estado', str(len(items)), retain=True)
        self.cli.publish(f'{self.base}/galeria/atributos', json.dumps({'cadastrados': items}), retain=True)
        self.cli.publish(f'{self.base}/galeria/imagem', jpeg, retain=False)

    def chosen_samples(self, count: int, report: dict) -> None:
        """De onde veio cada amostra do ID escolhido."""
        # sem espaços: com o cadastro cheio, chega perto do limite de 16 KB do histórico do HA
        text = json.dumps(report, ensure_ascii=False, separators=(',', ':'))
        self.cli.publish(f'{self.base}/galeria/amostras_id/atributos', text, retain=True)
        self.cli.publish(f'{self.base}/galeria/amostras_id', str(count), retain=True)

    def suspects(self, count: int, report: dict) -> None:
        """Amostras que podem ser de outra pessoa, com a justificativa de cada alerta."""
        self.cli.publish(f'{self.base}/galeria/suspeitas/atributos', json.dumps(report, ensure_ascii=False), retain=True)
        self.cli.publish(f'{self.base}/galeria/suspeitas', str(count), retain=True)

    def suspended(self, options: list[str], report: dict) -> None:
        """Amostras suspensas: quantas, por quê, e a lista para restaurar."""
        self.cli.publish(f'{self.base}/galeria/suspensas/atributos', json.dumps(report, ensure_ascii=False), retain=True)
        self.cli.publish(f'{self.base}/galeria/suspensas', str(report['total']), retain=True)
        if options != self.suspended_options:
            self.suspended_options = options
            self._announce_suspended(self.cli)
        if self.restore_choice not in (options or [NO_SUSPENDED]):
            self.restore_choice = options[0] if options else NO_SUSPENDED
        self.cli.publish(f'{self.base}/editar/restaurar/escolha', self.restore_choice, retain=True)

    def restore_status(self, msg: str) -> None:
        self._last_restore = msg = msg[:STATE_MAX]
        self.cli.publish(f'{self.base}/editar/restaurar/status', msg, retain=True)

    def pairs(self, options: list[str], report: dict) -> None:
        """Pares parecidos. Nenhum vem escolhido: confirmar o par errado soltaria a trava dele."""
        self.cli.publish(f'{self.base}/galeria/pares/atributos', json.dumps(report, ensure_ascii=False), retain=True)
        self.cli.publish(f'{self.base}/galeria/pares', str(report['total']), retain=True)
        if options != self.pair_options:
            self.pair_options = options
            self._announce_pairs(self.cli)
        if self.pair_choice not in options:
            self.pair_choice = CHOOSE_PAIR if options else NO_PAIR
        self.cli.publish(f'{self.base}/editar/par/escolha', self.pair_choice, retain=True)

    def pair_status(self, msg: str) -> None:
        self._last_pair = msg = msg[:STATE_MAX]
        self.cli.publish(f'{self.base}/editar/par/status', msg, retain=True)

    def id_list(self, options: list[str]) -> None:
        """Atualiza as opções da lista "ID para editar" quando a galeria muda."""
        if options != self.id_options:
            self.id_options = options
            self._announce_id_list(self.cli)
            # só limpa um ID que saiu da galeria: sem escolha ainda (App acabou de ligar), publicar
            # vazio apagaria a escolha guardada no HA antes de o App conseguir lê-la
            if self.edit_id and self.edit_id not in options:
                self.edit_id = ''
                self.cli.publish(f'{self.base}/editar/id', '', retain=True)

    def people(self, options: list[str]) -> None:
        """Atualiza a lista "Pessoa certa". Ninguém vem escolhido."""
        if options != self.person_options:
            self.person_options = options
            self._announce_people(self.cli)
            if self.person_choice not in options:
                self._choose_person(self.cli, CHOOSE_PERSON)

    def delete_status(self, msg: str) -> None:
        """Resultado do Apagar ID e do É esta pessoa."""
        self._last_delete = msg = msg[:STATE_MAX]
        self.cli.publish(f'{self.base}/editar/apagar/status', msg, retain=True)

    def deleted(self) -> None:
        """Um ID saiu: a confirmação e a pessoa escolhidas para ele não valem para o próximo."""
        self._set_delete_name(self.cli, '')
        self._choose_person(self.cli, CHOOSE_PERSON)

    def edit_status(self, msg: str) -> None:
        """Resultado do Renomear."""
        self._last_edit = msg = msg[:STATE_MAX]
        self.cli.publish(f'{self.base}/editar/status', msg, retain=True)

    def guided_status(self, msg: str) -> None:
        """Andamento e resultado do Juntar amostras (cadastro guiado)."""
        self.guided_text = msg
        self.cli.publish(f'{self.base}/editar/juntar/status', guided_payload(msg), retain=True)

    def photo_status(self, msg: str) -> None:
        """Andamento e resultado do Trocar foto."""
        self.photo_text = msg
        self.cli.publish(f'{self.base}/editar/trocar_foto/status', msg[:STATE_MAX], retain=True)

    def photo_left(self, text: str) -> None:
        """Tempo que falta no Trocar foto ('43 s' ou '—'); só publica quando muda."""
        if text != self._photo_left:
            self._photo_left = text
            self.cli.publish(f'{self.base}/editar/trocar_foto/falta', text, retain=True)

    def guided_video(self, text: str) -> None:
        """Situação dos vídeos do Juntar amostras; só publica quando muda."""
        text = text[:STATE_MAX]
        if text != self._video:
            self._video = text
            self.cli.publish(f'{self.base}/editar/juntar/video', text, retain=True)

    def guided_left(self, text: str) -> None:
        """Tempo que falta no Juntar amostras ('43 s' ou '—'); só publica quando muda."""
        if text != self._guided_left:
            self._guided_left = text
            self.cli.publish(f'{self.base}/editar/juntar/falta', text, retain=True)

    def candidate_photo(self, jpeg: bytes) -> None:
        # rosto da pessoa nova só para a tela: não retido e não gravado
        self.send_image(f'{self.base}/cadastro/foto', jpeg)

    def send_image(self, topic: str, jpeg: bytes) -> None:
        """Imagem só para a tela (não retida), com a cópia que a faz aparecer no cartão ao vivo."""
        self.cli.publish(topic, jpeg, retain=False)
        self._flush[topic] = (time.monotonic() + FLUSH_DELAY, jpeg + bytes(1))

    def flush_images(self) -> None:
        """Envia as cópias que já deram o tempo (chamado a cada volta do laço)."""
        now = time.monotonic()
        for topic, (when, jpeg) in list(self._flush.items()):
            if now >= when:
                del self._flush[topic]
                self.cli.publish(topic, jpeg, retain=False)

    def set_enroll_name(self, name: str) -> None:
        self.enroll_name = name
        self.cli.publish(f'{self.base}/cadastro/nome', name, retain=True)
