"""Entidades do HA por MQTT discovery e os comandos que chegam delas.

O HA recebe só o que serve às automações; o resto é pela página do App.
- Um dispositivo por ambiente ("Reconhecimento Facial - Sala"...), que pode ser posto na área do ambiente: quem está lá,
  pessoa confirmada, região de exclusão inválida e os interruptores de reconhecer e de confirmar.
- Um dispositivo comum ("Reconhecimento Facial - Cadastro e galeria"): o interruptor geral e o aviso de pessoa nova.

Os tópicos e os `unique_id` são os mesmos desde as primeiras versões: as entidades comuns usam o nome do primeiro
ambiente, como quando havia uma câmera só. Trocá-los recriaria as entidades no HA e quebraria automações e painéis.

Nomes, estados e atributos saem no idioma em que o App foi instalado (ver storage.entity_language). Ele não muda depois, nem com o
idioma da página: as automações dependem deles. Aqui dentro tudo continua em português; a tradução é só ao publicar.
"""

from __future__ import annotations

import json
from typing import Any, NamedTuple

import paho.mqtt.client as mqtt

from facerec.config import CameraConfig
from facerec.i18n import t, translated
from facerec.log import error_text, log, note
from facerec.presence import shown_name, situation

from . import mode, storage
from .supervisor import mqtt_service

PREFIX = 'reconhecimento_facial'
MODEL = {'manufacturer': 'uniface', 'model': t('Reconhecimento facial')}
SHARED_DEVICE = {'identifiers': [PREFIX], 'name': t('Reconhecimento Facial - Cadastro e galeria'), **MODEL}
# Sufixos dos unique_ids (reconhecimento_facial_<slug><sufixo>): os de cada ambiente e os das entidades
# comuns, que usam o slug do primeiro ambiente. Dois ambientes não podem gerar o mesmo unique_id (ex.:
# "Sala 1" e "Sala-1" dão o mesmo slug; "Sala Luz" + "" = "Sala" + "_luz"). `_malha_imagem` é de uma
# entidade antiga que o App apaga ao conectar: também não pode coincidir com a de outro ambiente. Os de entidades que
# já saíram continuam aqui pelo mesmo motivo.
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
# Entidades até a 1.3.85, hoje só na página do App: o App as apaga do HA ao conectar, com os valores que o broker guardava.
OLD_ROOM_ENTITIES = {
    'camera': ('_malha_imagem', '_fotos'), 'sensor': ('_contagem', '_passagens', '_luz', '_confianca', '_angulo_agora', '_rostos'),
    'switch': ('_foto', '_malha', '_angulo', '_marcar', '_movimento'),
}
OLD_ROOM_TOPICS = ('contagem', 'passagem', 'luz', 'angulo/agora', 'foto/estado', 'malha/estado', 'angulo/estado', 'marcar/estado',
                   'movimento/estado')
OLD_SHARED_ENTITIES = {
    'camera': ('_foto_nova', '_galeria'), 'text': ('_nome_cadastro', '_editar_nome', '_apagar_nome'), 'switch': ('_juntar_gravar',),
    'number': ('_juntar_tempo', '_trocar_foto_tempo'),
    'select': ('_restaurar_escolha', '_par_escolha', '_era_escolha', '_editar_id', '_juntar_camera', '_trocar_foto_camera'),
    'button': ('_cadastrar', '_restaurar', '_par_diferentes', '_par_desfazer', '_renomear', '_apagar', '_era', '_trocar_foto', '_trocar_foto_parar',
               '_trocar_foto_cancelar', '_juntar_amostras', '_juntar_cancelar', '_juntar_parar', '_juntar_video_apagar'),
    'sensor': ('_cadastro', '_cadastrados', '_amostras_id', '_amostras_suspeitas', '_amostras_suspensas', '_restaurar_resultado', '_pares',
               '_par_resultado', '_apagar_resultado', '_trocar_foto_falta', '_trocar_foto_resultado', '_edicao', '_juntar_resultado',
               '_juntar_falta', '_juntar_video'),
}
OLD_SHARED_TOPICS = (
    'cadastro/nome', 'cadastro/status', 'galeria/estado', 'galeria/atributos', 'galeria/amostras_id', 'galeria/amostras_id/atributos',
    'galeria/suspeitas', 'galeria/suspeitas/atributos', 'galeria/suspensas', 'galeria/suspensas/atributos', 'galeria/pares',
    'galeria/pares/atributos', 'editar/id', 'editar/nome', 'editar/status', 'editar/apagar/nome', 'editar/apagar/status', 'editar/era/escolha',
    'editar/juntar/status', 'editar/juntar/tempo', 'editar/juntar/falta', 'editar/juntar/camera', 'editar/juntar/gravar', 'editar/juntar/video',
    'editar/trocar_foto/tempo', 'editar/trocar_foto/falta', 'editar/trocar_foto/camera', 'editar/trocar_foto/status', 'editar/restaurar/escolha',
    'editar/restaurar/status', 'editar/par/escolha', 'editar/par/status',
)


def forget_old(cli, slug: str, entities: dict[str, tuple[str, ...]], topics: tuple[str, ...]) -> None:
    """Uma mensagem vazia e retida apaga a entidade do HA e o valor guardado no broker."""
    for kind, suffixes in entities.items():
        for suffix in suffixes:
            cli.publish(f'homeassistant/{kind}/{PREFIX}_{slug}{suffix}/config', '', retain=True)
    for topic in topics:
        cli.publish(f'{PREFIX}/{slug}/{topic}', '', retain=True)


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
            log(t('Ambiente "{room}" ignorado: o nome precisa ter letras ou números sem acento (eles formam o identificador das entidades no HA)', room=camera.room))
            continue
        uids = {f'{slug}{suffix}': f'"{camera.room}"' for suffix in ROOM_SUFFIXES}
        if not accepted and not shared:
            uids |= {f'{slug}{suffix}': 'as entidades comuns' for suffix in SHARED_SUFFIXES}
        clash = next((uid for uid in uids if uid in owner), None)
        if clash is not None:
            log(t('Ambiente "{room}" ignorado: as entidades dele no HA teriam o mesmo identificador (reconhecimento_facial_{clash}) que as de {owner}. Use um nome '
                  'mais diferente', room=camera.room, clash=clash, owner=owner[clash]))
            continue
        owner |= uids
        accepted.append(camera)
    return accepted


class Listed(NamedTuple):
    """A lista de quem está no ambiente, como a página a mostra. Trocada inteira: a página lê fora do laço principal."""
    version: str
    cards: list[dict]
    live: list[tuple | None]  # (rosto, malha) ao vivo de cada linha, se houver


class Switch(NamedTuple):
    """Interruptor de cada câmera. A página do App mostra os desta lista, e o HA, os marcados: um novo entra só aqui (e no Room)."""
    command: str  # como a página o chama; no HA, tópico <ambiente>/<command>/set
    attr: str  # atributo do Room
    name: str  # nome no HA e no log ("Reconhecimento" da Sala)
    label: str  # nome na página do App
    kept: str = ''  # chave no arquivo dos ambientes fora do padrão (vazio: não é guardado)
    needs_sensor: bool = False  # só para câmera com sensor de movimento
    drawing: str = ''  # desenho do atalho ao lado da imagem, na aba Agora (vazio: sem atalho)
    # só os que o HA também mostra:
    suffix: str = ''  # do unique_id: não pode mudar
    entity: str = ''  # começo do entity_id sugerido
    icon: str = ''

    def fits(self, camera: CameraConfig) -> bool:
        return bool(camera.motion_entity) or not self.needs_sensor


SWITCHES = (
    # com o geral desligado, o Reconhecimento guarda o estado: ao religar o geral, o ambiente volta como estava
    Switch('ligado', 'enabled', t('Reconhecimento'), t('Reconhecer rostos'), 'rooms_off',
           suffix='_ligado', entity=t('reconhecimento'), icon='mdi:cctv'),
    Switch('confirmar', 'confirm_on', t('Confirmar pessoas'), t('Confirmar pessoas'), 'confirm_off',
           suffix='_confirmar', entity=t('confirmar_pessoas'), icon='mdi:account-check'),
    # desligado, a lista mostra só nome e ID (a malha continua com o próprio interruptor)
    Switch('foto', 'photo_on', 'Foto do cadastro', t('Foto do cadastro na lista'), 'photos_off'),
    Switch('malha', 'mesh_on', 'Malha facial', t('Malha facial na lista')),
    # só registro (log e Passagens); desligado, o modelo do ângulo não roda
    Switch('angulo', 'angle_on', 'Medir ângulo do rosto', t('Medir ângulo do rosto'), 'angle_on'),
    Switch('marcar', 'marks_on', 'Marcar rostos no vídeo', t('Marcar rostos no vídeo'), drawing='face'),
    # desligado, o App usa só a detecção de movimento dele, como numa câmera sem sensor
    Switch('movimento', 'motion_on', 'Usar o sensor de movimento', t('Usar o sensor de movimento da câmera'), 'motion_off', needs_sensor=True),
)


class Room:
    """O que se sabe de um ambiente agora, para a página do App, e as entidades dele no HA."""

    def __init__(self, link: Publisher, camera: CameraConfig) -> None:
        self.link, self.camera = link, camera
        self.slug = camera.slug
        self.base = f'{PREFIX}/{self.slug}'
        self.device = {
            'identifiers': [f'{PREFIX}_{self.slug}'], 'name': t('Reconhecimento Facial - {room}', room=camera.room),
            'via_device': PREFIX, **MODEL,
        }
        # um atributo por interruptor de SWITCHES (o Publisher carrega os salvos)
        self.enabled = self.photo_on = self.confirm_on = self.motion_on = True
        self.mesh_on = self.angle_on = self.marks_on = False
        self.boxes: list[list[float]] = []  # os quadrados de agora (em %)
        self.listed: Listed | None = None  # a lista de quem está no ambiente, para a página (None: só os nomes)
        self.countdown = '—'  # tempo (mm:ss) até o ambiente ficar vazio, ou "agora"
        self.light = ''  # luz do ambiente
        self.angle_now = ''  # ângulo de quem está na imagem
        self.who = ''  # quem está, como no HA
        self._last_state: tuple | None = None
        self._last_confirmed: str | None = None
        self.unconfirmed: list[tuple[str, str]] = []  # (nome, motivo) de quem está no ambiente sem confirmação, também para a página
        self.confirmed_names: list[str] = []  # quem está confirmado agora, para a página do App
        self._last_region: bool | None = None

    def announce(self, cli) -> None:
        c, b, s = self.camera, self.base, self.slug
        announce = self.link.announce
        announce(cli, 'sensor', s, '', self.device, t('sensor.quem_esta_no_ambiente_{slug}', slug=s), {
            'name': t('Quem está no ambiente {room}', room=c.room), 'state_topic': f'{b}/estado',
            'json_attributes_topic': f'{b}/atributos', 'icon': 'mdi:face-recognition',
        })
        forget_old(cli, s, OLD_ROOM_ENTITIES, OLD_ROOM_TOPICS)
        # uma mensagem só (JSON): o nome e a confiança (nos atributos) mudam juntos
        announce(cli, 'sensor', s, '_confirmada', self.device, t('sensor.pessoa_confirmada_no_ambiente_{slug}', slug=s), {
            'name': t('Pessoa confirmada no ambiente {room}', room=c.room), 'state_topic': f'{b}/confirmada',
            'value_template': t('{{{{ value_json.texto }}}}'), 'json_attributes_topic': f'{b}/confirmada',
            # sem o texto, que já é o estado
            'json_attributes_template': t("{{{{ {{'confianca': value_json.confianca, 'pessoas': value_json.pessoas, 'ultima': value_json.ultima}} | tojson }}}}"),
            'icon': 'mdi:account-check',
        })
        announce(cli, 'binary_sensor', s, '_regiao_invalida', self.device, t('binary_sensor.regiao_de_exclusao_invalida_{slug}', slug=s), {
            'name': t('Região de exclusão inválida no ambiente {room}', room=c.room), 'state_topic': f'{b}/regiao_invalida',
            'device_class': 'problem', 'icon': 'mdi:selection-off',
        })
        for switch in SWITCHES:
            if not switch.entity:
                continue
            announce(cli, 'switch', s, switch.suffix, self.device, t('switch.{entity}_{slug}', entity=switch.entity, slug=s), {
                'name': t('{switch} no ambiente {room}', switch=switch.name, room=c.room), 'command_topic': f'{b}/{switch.command}/set',
                'state_topic': f'{b}/{switch.command}/estado', 'icon': switch.icon,
            })
            cli.subscribe(f'{b}/{switch.command}/set')
            cli.publish(f'{b}/{switch.command}/estado', 'ON' if self.is_on(switch) else 'OFF', retain=True)
        self._last_state = self._last_confirmed = self._last_region = None  # republica depois de reconectar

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
            note(f'{switch.name} {self.camera.of_room}: {"ligado" if on else "desligado"}')
            if switch.kept:
                saved = self.link.save_switches()
        if switch.attr == 'marks_on' and not on:
            self.boxes = []  # tira os quadrados do vídeo
        if switch.entity:
            cli.publish(f'{self.base}/{switch.command}/estado', 'ON' if on else 'OFF', retain=True)
        return saved

    def on_message(self, cli, topic: str, text: str) -> bool:
        for switch in SWITCHES:
            if switch.entity and topic == f'{self.base}/{switch.command}/set':
                self.turn(switch, text.upper() == 'ON', cli)
                return True
        return False

    @property
    def shown(self) -> tuple[str, str]:
        """(quem está, luz) agora, para a página do App."""
        return self.who, self.light

    @property
    def in_view(self) -> str:
        """Para o rosto sem nome: se está à vista agora ou em quanto tempo o ambiente fica vazio, por extenso ('': ninguém)."""
        return situation(self.countdown)

    @property
    def region_warning(self) -> bool:
        return self._last_region is True

    def state(self, text: str, attributes: dict) -> None:
        self.who = text
        key = (text, json.dumps(attributes, sort_keys=True, default=str))
        if key == self._last_state:
            return
        self._last_state = key
        self.link.cli.publish(f'{self.base}/estado', self.link.said(text), retain=True)
        self.link.cli.publish(f'{self.base}/atributos', json.dumps(
            self.link.said({**attributes, t('pessoas'): [shown_name(name) for name in attributes['pessoas']]}), sort_keys=True, default=str), retain=True)
        note(f'{self.camera.room}: {text}')

    def region_invalid(self, invalid: bool) -> None:
        """A região de exclusão deixou de ser válida e espera a revalidação; só publica quando muda."""
        if invalid != self._last_region:
            self._last_region = invalid
            self.link.cli.publish(f'{self.base}/regiao_invalida', 'ON' if invalid else 'OFF', retain=True)

    def confirmed(self, text: str, people: list[dict], last: dict | None) -> None:
        """Pessoa confirmada no ambiente e a confiança (a menor, se houver mais de uma); só publica quando muda."""
        self.confirmed_names = [p['nome'] for p in people]
        payload = json.dumps(self.link.said({
            t('texto'): text, t('confianca'): min((p['confianca'] for p in people), default=None), t('pessoas'): people,
            t('ultima'): last,
        }), ensure_ascii=False)
        if payload != self._last_confirmed:
            self._last_confirmed = payload
            self.link.cli.publish(f'{self.base}/confirmada', payload, retain=True)


class NoBroker:
    """Modo avulso sem MQTT: ninguém para avisar, e o resto do App não precisa saber."""

    def publish(self, *_args, **_kwargs) -> None:
        pass

    def disconnect(self) -> None:
        pass


class Publisher:
    def __init__(self, cameras: list[CameraConfig], shared: str = '') -> None:
        service = mode.own_broker() if mode.STANDALONE else mqtt_service()
        self.rooms = [Room(self, c) for c in cameras]
        # interruptor geral (desligado, nenhuma câmera é processada) e os de cada ambiente, salvos em /data
        self.all_on, kept = storage.load_switches()
        for room in self.rooms:
            for switch in SWITCHES:
                if room.slug in kept.get(switch.kept, ()):  # fora do padrão do interruptor
                    setattr(room, switch.attr, not getattr(room, switch.attr))
        self.shared_slug = shared or self.rooms[0].slug  # entidades comuns: IDs do primeiro ambiente (compatibilidade)
        self.language = storage.entity_language()
        self._announced: dict[str, set[str]] = {}  # ambiente -> tópicos em que as entidades dele foram anunciadas
        self.base = f'{PREFIX}/{self.shared_slug}'
        self.availability = f'{self.base}/status'
        self._new_person = False
        self.cli: Any = NoBroker()
        if service is None:
            log(t('Sem MQTT: o App só aparece na própria página'))
            return
        self.cli = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f'{PREFIX}_{self.shared_slug}')
        if service.get('username'):
            self.cli.username_pw_set(service['username'], service.get('password'))
        self.cli.will_set(self.availability, 'offline', retain=True)
        self.cli.on_connect = self._on_connect
        self.cli.on_message = self._on_message
        # sem esperar: com o broker fora do ar, a thread do paho tenta até ele voltar
        self.cli.connect_async(service['host'], int(service['port']))
        self.cli.loop_start()

    def said(self, content: Any) -> Any:
        """O que vai para o HA, no idioma das entidades."""
        return translated(content, self.language)

    # --------------------------------------------------------- discovery ---
    def announce(self, cli, kind: str, slug: str, suffix: str, device: dict, entity_id: str | None, config: dict) -> None:
        uid = f'{PREFIX}_{slug}{suffix}'
        config = {'unique_id': uid, 'availability_topic': self.availability, 'device': device, **config}
        if entity_id:
            config['default_entity_id'] = entity_id  # só vale para entidade nova (as que já existem não mudam)
        topic = f'homeassistant/{kind}/{uid}/config'
        if device is not SHARED_DEVICE:
            self._announced.setdefault(slug, set()).add(topic)
        cli.publish(topic, json.dumps(self.said(config)), retain=True)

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
            log(t('O broker MQTT recusou a conexão: {reason}', reason=reason))  # o paho tenta de novo sozinho
            return
        log(t('MQTT conectado'))
        b = self.base
        forget_old(cli, self.shared_slug, OLD_SHARED_ENTITIES, OLD_SHARED_TOPICS)
        for room in self.rooms:
            room.announce(cli)
        # sufixo diferente do interruptor do ambiente: as entidades comuns usam o slug do primeiro ambiente
        self._shared(cli, 'switch', '_geral_ligado', {
            'name': t('Reconhecimento facial (todas as câmeras)'), 'command_topic': f'{b}/geral/set',
            'state_topic': f'{b}/geral/estado', 'icon': 'mdi:face-recognition',
        }, t('switch.reconhecimento_facial_geral'))  # switch.reconhecimento_facial é o do Supervisor (liga o App)
        self._shared(cli, 'binary_sensor', '_pessoa_nova', {
            'name': t('Pessoa nova para cadastrar'), 'state_topic': f'{b}/cadastro/pessoa_nova',
            'icon': 'mdi:account-question',
        })
        cli.subscribe(f'{b}/geral/set')
        cli.publish(f'{b}/geral/estado', 'ON' if self.all_on else 'OFF', retain=True)
        cli.publish(f'{b}/cadastro/pessoa_nova', 'ON' if self._new_person else 'OFF', retain=True)
        cli.publish(self.availability, 'online', retain=True)

    # ---------------------------------------------------------- comandos ---
    def _on_message(self, cli, _userdata, msg):
        """Um erro aqui encerraria a thread do paho: o App seguiria rodando, mas mudo e surdo no HA."""
        try:
            self._handle_message(cli, msg)
        except Exception as e:  # noqa: BLE001
            if (text := error_text(t('comando {topic}', topic=msg.topic), e)) is not None:
                log(text)

    def _handle_message(self, cli, msg) -> None:
        text = msg.payload.decode(errors='ignore').strip()
        if msg.topic == f'{self.base}/geral/set':
            self.turn_all(text.upper() == 'ON', cli)
        else:
            for room in self.rooms:
                if room.on_message(cli, msg.topic, text):
                    return

    def turn_all(self, on: bool, cli=None) -> bool:
        """Interruptor geral, pelo HA ou pela página do App. False: não foi possível gravar."""
        saved = True
        if on != self.all_on:
            self.all_on = on
            note(f'Reconhecimento facial {"ligado" if on else "desligado"} em todas as câmeras')
            saved = self.save_switches()
        (cli or self.cli).publish(f'{self.base}/geral/estado', 'ON' if on else 'OFF', retain=True)
        return saved

    # ---------------------------------------------------------- publicar ---
    def new_person(self, active: bool) -> None:
        if active != self._new_person:
            self._new_person = active
            self.cli.publish(f'{self.base}/cadastro/pessoa_nova', 'ON' if active else 'OFF', retain=True)
