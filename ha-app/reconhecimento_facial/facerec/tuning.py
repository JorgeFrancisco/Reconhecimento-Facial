"""Os ajustes que a página do App mostra: nome, explicação, limites e valor de fábrica de cada um."""

from __future__ import annotations

import math
from dataclasses import dataclass

NUMBER, WHOLE, SWITCH, CHOICE = 'number', 'whole', 'switch', 'choice'


@dataclass(frozen=True)
class Option:
    key: str  # o mesmo nome do campo em Settings
    group: str
    label: str
    text: str
    kind: str
    factory: float | bool | str
    low: float = 0
    high: float = 0
    step: float = 0
    choices: tuple[tuple[str, str], ...] = ()
    live: bool = False  # vale na hora; os outros reiniciam o App

    def valid(self, value) -> float | bool | str:
        """O valor pronto para guardar. ValueError, com o motivo, se não servir."""
        if self.kind == SWITCH:
            if not isinstance(value, bool):
                raise ValueError(f'{self.label}: valor inválido')
            return value
        if self.kind == CHOICE:
            if value not in [key for key, _ in self.choices]:
                raise ValueError(f'{self.label}: escolha uma das opções')
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not self.low <= value <= self.high:
            raise ValueError(f'{self.label}: use um valor de {written(self.low)} a {written(self.high)}')
        if self.kind == WHOLE:
            if value != int(value):
                raise ValueError(f'{self.label}: use um número inteiro')
            return int(value)
        return round(float(value), 4)

    @property
    def factory_text(self) -> str:
        if self.kind == SWITCH:
            return 'Ligado' if self.factory else 'Desligado'
        return dict(self.choices)[str(self.factory)] if self.kind == CHOICE else written(float(self.factory))


def written(value: float) -> str:
    return f'{value:g}'.replace('.', ',')


NAMING, LEARNING, PRESENCE, WORK, KEEPING, FILMING = (
    'Reconhecimento', 'Aprendizado', 'Presença e ritmo', 'Processamento', 'Histórico', 'Vídeo do Juntar amostras')
OPTIONS = (
    Option('threshold', NAMING, 'Limiar de reconhecimento', 'Semelhança mínima para dar o nome. Maior: mais rigoroso.', NUMBER, 0.5, 0.2, 0.9, 0.01, live=True),
    Option('margin', NAMING, 'Margem entre pessoas', 'Quanto a pessoa mais parecida precisa superar a segunda. Na dúvida, o App mostra "Incerto".',
           NUMBER, 0.06, 0, 0.5, 0.01, live=True),
    Option('confirm_people', NAMING, 'Pessoa confirmada', 'Regras mais rigorosas, com prova de vida, para o sensor Pessoa confirmada. Usa mais '
           'processamento enquanto confirma.', SWITCH, True, live=True),
    Option('second_model', NAMING, 'Segundo modelo na dúvida', 'Um modelo maior confere os rostos em dúvida, cerca de 1 segundo depois. Usa mais processador e '
           'memória. Só ajuda quem tiver pelo menos 10 amostras novas.', SWITCH, False),
    Option('learn_threshold', LEARNING, 'Limiar para aprender', 'Semelhança mínima para guardar uma amostra nova da pessoa.', NUMBER, 0.6, 0.3, 0.95, 0.01, live=True),
    Option('learn_min_quality', LEARNING, 'Qualidade mínima para aprender', 'Nota mínima do rosto, de 0 a 1. Rosto longe da câmera tem nota baixa.',
           NUMBER, 0.35, 0, 1, 0.01),
    Option('min_enroll_face_size', LEARNING, 'Tamanho mínimo da pessoa nova (px)', 'Rostos menores ainda são reconhecidos, mas não contam para um cadastro novo.',
           WHOLE, 30, 20, 300, 1, live=True),
    Option('suspend_samples', LEARNING, 'Suspender amostras de outra pessoa', 'Com evidências fortes, a amostra que é de outra pessoa sai do reconhecimento. Ela não é '
           'apagada e pode ser restaurada. Desligado, o App só avisa.', SWITCH, True, live=True),
    Option('presence_timeout', PRESENCE, 'Tempo de presença (s)', 'Por quanto tempo a pessoa continua no ambiente depois da última vez que foi vista.', WHOLE, 40, 5, 3600, 1),
    Option('fps', PRESENCE, 'Quadros por segundo', 'Quantas imagens o App analisa por segundo com alguém no ambiente.', NUMBER, 4, 0.5, 15, 0.5),
    Option('motion_sensitivity', PRESENCE, 'Sensibilidade a movimento', 'Parte da imagem que precisa mudar para o App procurar rostos na hora. Menor: mais sensível.',
           NUMBER, 0.04, 0, 1, 0.01),
    Option('idle_interval', PRESENCE, 'Intervalo com o ambiente vazio (s)', 'Com ninguém no ambiente, o App procura rostos uma vez a cada intervalo.', NUMBER, 1, 0.2, 10, 0.1),
    Option('quiet_interval', PRESENCE, 'Intervalo com a câmera parada (s)', 'O mesmo, com o sensor de movimento da câmera desligado. Com a imagem parada há 10 s, mesmo sem sensor, espera o dobro; se algo mudar, procura na hora.',
           NUMBER, 2.5, 0.2, 30, 0.1),
    Option('detector', WORK, 'Modelo que procura rostos', 'SCRFD acha mais rostos de perfil e usa menos processador.', CHOICE, 'scrfd',
           choices=(('scrfd', 'SCRFD'), ('retinaface', 'RetinaFace'))),
    Option('video_card', WORK, 'Usar a placa de vídeo', 'Os modelos que procuram e reconhecem rostos rodam na placa de vídeo Intel, com menos uso do processador. '
           'Se a placa falhar, o App volta a ele.', SWITCH, False),
    Option('video_card_check', WORK, 'Conferir as respostas da placa', 'Compara uma resposta da placa de vídeo com a do processador na partida e a cada 500. Se diferir demais, '
           'o App volta ao processador. Desligado, o App confia na placa.', SWITCH, False),
    Option('video_card_spare', WORK, 'Manter modelos de reserva na memória', 'Se a placa de vídeo falhar, o processador assume na hora. Usa cerca de 400 MB a mais com o segundo modelo ligado. '
           'Desligado, os modelos só são carregados se forem necessários, em alguns segundos.', SWITCH, False),
    Option('threads', WORK, 'Núcleos de CPU', 'Quantos núcleos cada modelo pode usar.', WHOLE, 2, 1, 4, 1),
    Option('parallel_cameras', WORK, 'Analisar câmeras ao mesmo tempo', 'Mantém melhor o ritmo quando há movimento em mais de uma câmera.', SWITCH, True),
    Option('history_days', KEEPING, 'Dias guardados', 'O que passa do prazo é apagado automaticamente.', WHOLE, 30, 1, 365, 1, live=True),
    Option('video_folder', FILMING, 'Pasta do vídeo', 'Vale para os próximos vídeos. Todos são apagados depois de 1 hora. Em Mídia e em share, quem tem acesso a essas pastas no Home Assistant '
           'também vê o vídeo.', CHOICE, 'app', choices=(('app', 'Só no App'), ('media', 'Mídia'), ('share', 'Pasta share')), live=True),
)
BY_KEY = {option.key: option for option in OPTIONS}
