"""Configurações do reconhecimento. Os valores padrão são os mesmos do App do HA."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field, fields

from .i18n import t

# nomes antigos das opções do App (até a versão 0.6) -> nomes atuais
LEGACY_OPTION_KEYS = {
    'fonte': 'source',
    'comodo': 'room',
    'nomes': 'names',
    'limiar': 'threshold',
    'margem': 'margin',
    'limiar_aprender': 'learn_threshold',
    'tempo_presenca': 'presence_timeout',
    'quadros_por_segundo': 'fps',
    'tamanho_minimo_cadastro': 'min_enroll_face_size',
    'sensibilidade_movimento': 'motion_sensitivity',
    'intervalo_ocioso': 'idle_interval',
    'exportar_galeria': 'export_gallery',
    'apagar_ids': 'delete_ids',
}


DEFAULT_SOURCE = 'rtsp://172.30.32.1:8554/sala_ia'
# opções de câmera única (versão 0.7), trocadas pela lista "cameras"
SINGLE_CAMERA_KEYS = ('source', 'room')
OPTION_KEYS = {
    'cameras', 'names', 'threshold', 'margin', 'learn_threshold', 'learn_min_quality', 'presence_timeout', 'fps',
    'detector', 'threads', 'parallel_cameras',
    'min_enroll_face_size', 'motion_sensitivity', 'idle_interval', 'quiet_interval', 'export_gallery', 'delete_ids',
    'confirm_people', 'suspend_samples', 'second_model', 'video_card', 'video_card_check', 'video_card_spare',
}


def has_legacy_options(raw: dict) -> bool:
    return any(k in raw for k in LEGACY_OPTION_KEYS) or any(k in raw for k in SINGLE_CAMERA_KEYS)


def migrate_option_keys(raw: dict) -> dict:
    """Troca as chaves antigas das opções pelas atuais.

    Se as duas existirem, vale a antiga: ela é o valor que a pessoa configurou, enquanto a
    nova, na primeira vez que a versão nova sobe, ainda é só o valor padrão.
    """
    result = {k: v for k, v in raw.items() if k not in LEGACY_OPTION_KEYS}
    for old, new in LEGACY_OPTION_KEYS.items():
        if old in raw:
            result[new] = raw[old]
    if any(k in result for k in SINGLE_CAMERA_KEYS):
        # uma câmera só (até a versão 0.7) -> lista de câmeras
        result['cameras'] = [{'room': result.pop('room', 'Sala'), 'source': result.pop('source', DEFAULT_SOURCE)}]
    return result


@dataclass
class CameraConfig:
    room: str  # nome do ambiente ("Sala", "Escritório")
    source: str  # rtsp://..., índice da webcam ou arquivo de vídeo
    # sensor de movimento da própria câmera no HA (ex.: binary_sensor.<câmera>_motion_alarm), se ela
    # tiver: acelera a busca por rostos quando ele liga e a deixa mais espaçada com tudo parado
    motion_entity: str = ''
    # stream secundário da mesma câmera (ex.: subtype=1, 640x480), se houver: nele o App acha e
    # acompanha os rostos (sem atraso, barato); o principal (`source`) fica só para reconhecer
    detect_source: str = ''
    # identificador fixo: o nome do ambiente pode mudar sem trocar as entidades do HA ('': sai do nome)
    key: str = ''

    @property
    def slug(self) -> str:
        """Nome do ambiente sem acentos, para tópicos MQTT e IDs de entidade."""
        if self.key:
            return self.key
        plain = unicodedata.normalize('NFKD', self.room).encode('ascii', 'ignore').decode()
        return ''.join(c if c.isalnum() else '_' for c in plain.lower())

    @property
    def in_room(self) -> str:
        return t('no ambiente {room}', room=self.room)

    @property
    def of_room(self) -> str:
        return t('do ambiente {room}', room=self.room)


def clean_name(text: str | None) -> str:
    """Nome em uma linha só: quebras de linha, tabulações e outros caracteres de controle viram
    espaço, e espaços repetidos viram um. Evita nome que quebra o painel, o log e o eventos.csv."""
    if not text:
        return ''
    return ' '.join(''.join(' ' if unicodedata.category(c).startswith('C') else c for c in text).split())


def reserved_name(name: str) -> bool:
    """Nome que o App usa para quem não tem cadastro: como nome de pessoa, ela contaria como desconhecida."""
    return name.startswith('Desconhecido') or name == 'Visitante'


def parse_fixed_names(lines: list[str]) -> dict[str, str]:
    """Linhas "FACE-XXXXXXXX=Nome" -> {ID: nome}."""
    names = {}
    for line in lines or []:
        if '=' in line:
            face_id, name = line.split('=', 1)
            names[face_id.strip().upper()] = clean_name(name)
    return names


@dataclass
class Settings:
    cameras: list[CameraConfig] = field(default_factory=lambda: [CameraConfig('Sala', DEFAULT_SOURCE)])
    fixed_names: dict[str, str] = field(default_factory=dict)  # opção "Renomear IDs"
    threshold: float = 0.5  # semelhança mínima para dar o nome
    margin: float = 0.06  # quanto a melhor pessoa precisa superar a segunda
    learn_threshold: float = 0.6  # semelhança mínima para guardar amostra nova
    # qualidade mínima (eDifFIQA) do rosto para aprender; rosto pequeno (longe da câmera) tem nota baixa
    learn_min_quality: float = 0.35
    presence_timeout: float = 40  # s que a pessoa continua "no ambiente" depois de vista
    fps: float = 4  # quadros analisados por segundo
    threads: int = 2  # núcleos de CPU por modelo
    # várias câmeras analisadas ao mesmo tempo (ver together.py), que dividem os núcleos; False: em fila
    parallel_cameras: bool = True
    min_enroll_face_size: int = 30  # px mínimos do rosto para amostra de pessoa nova
    motion_sensitivity: float = 0.04  # fração da imagem que precisa mudar para detectar na hora
    idle_interval: float = 1.0  # s entre detecções com o ambiente vazio
    # s entre detecções com o ambiente vazio e o sensor de movimento da câmera desligado (economia)
    quiet_interval: float = 2.5
    # pessoa já reconhecida com certeza: o reconhecimento só confere de novo depois desse tempo
    # (entre uma conferência e outra a trilha só acompanha a posição do rosto); 0 = em todo quadro
    recheck_interval: float = 2.0
    # todos na imagem já reconhecidos e nada se mexendo: s entre detecções; 0 = sem ritmo calmo
    steady_interval: float = 1.0
    # pessoa confirmada (ver confirm.py); no App do HA, a opção vem ligada
    confirm_people: bool = False
    confirm_age: bool = False  # diz se parece criança (modelo de 83 MB, só no programa do computador)
    confirm_threshold: float = 0.6  # semelhança mínima em cada quadro; a da presença é `threshold`
    # suspender sozinho a amostra que é, com evidências fortes, de outra pessoa (sai do reconhecimento, sem apagar)
    suspend_samples: bool = True
    # segundo modelo, maior e lento, só para os rostos em dúvida (ver second_opinion.py)
    second_model: bool = False
    video_card: bool = False  # modelos de rosto na placa de vídeo Intel (ver device.py)
    video_card_check: bool = False  # conferir as respostas da placa com as do processador
    video_card_spare: bool = False  # manter prontos na memória os modelos do processador, para assumir na hora
    history_days: float = 30  # dias que o histórico do App guarda
    language: str = 'auto'  # idioma da página do App: 'auto' (o do HA; no avulso, o do navegador), 'pt' ou 'en'
    video_folder: str = 'app'  # pasta do vídeo do Juntar amostras: 'app', 'media' ou 'share' (no avulso, sempre a do App)
    shared: str = ''  # identificador das entidades comuns do HA ('': o da primeira câmera)
    export_gallery: bool = False
    delete_ids: list[str] = field(default_factory=list)
    detector: str = 'scrfd'  # modelo que procura rostos (models.DETECTORS): 'scrfd' ou 'retinaface'
    detector_size: int = 640  # entrada dele em px

    @classmethod
    def from_options(cls, raw: dict) -> Settings:
        options = migrate_option_keys(raw)
        settings = cls()
        for f in fields(cls):
            if f.name in options and f.name not in ('fixed_names', 'cameras'):
                setattr(settings, f.name, options[f.name])
        settings.fixed_names = parse_fixed_names(options.get('names', []))
        cameras = [
            CameraConfig(str(c['room']).strip(), str(c['source']).strip(),
                         str(c.get('motion_entity') or '').strip(), str(c.get('detect_source') or '').strip(),
                         str(c.get('key') or ''))
            for c in options.get('cameras') or []
            if str(c.get('room', '')).strip() and str(c.get('source', '')).strip()
        ]
        if cameras:
            settings.cameras = cameras
        return settings
