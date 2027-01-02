"""Passagens: o que aconteceu com cada rosto acompanhado, do começo ao fim da trilha.

Quando a trilha termina (o rosto saiu de vista), vira um resumo em texto: quem era ou por que
não foi reconhecido, a semelhança com cada pessoa cadastrada, o tamanho do rosto e o que
houve com o aprendizado. Só números e textos: nenhuma imagem.
"""

from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass, field
from statistics import median

from .i18n import t
from .still_photo import PHOTO_SHIFT, moved

MAX_READINGS = 40  # leituras por passagem no log
MIN_FRAMES = 2  # trilha com um quadro só costuma ser detecção falsa (não vira passagem)

FRONT_YAW, SIDE_YAW = 25, 50  # graus para o lado: até 25 de frente, até 50 virado, acima disso perfil

# classificações de um quadro (o que o motor concluiu sobre o rosto)
RECOGNIZED = 'reconhecido'
BAD_FACE = t('rosto pequeno, borrado ou de lado')
UNCERTAIN = 'incerto'
LOOKALIKE = 'parecido'
GOOD_UNKNOWN = 'desconhecido com rosto bom'
NOT_LIVE = t('não passou na prova de vida (foto, tela ou rosto sem detalhe)')
TOO_CLOSE = t('rosto perto demais da câmera')


# por que a passagem ficou sem nome, sem o texto: o que as estatísticas contam
CAUSES = {BAD_FACE: 'rosto_ruim', NOT_LIVE: 'prova_de_vida', TOO_CLOSE: 'perto', LOOKALIKE: 'parecido', UNCERTAIN: 'incerto', GOOD_UNKNOWN: 'pouco_tempo'}
OTHER_CAUSE = 'outro'


def cause_of(reason: str | None) -> str | None:
    """A causa pelo texto do motivo, nos registros até a 1.6.0, que só tinham o texto."""
    if not reason:
        return None
    starts = {BAD_FACE: BAD_FACE, NOT_LIVE[:22]: NOT_LIVE, TOO_CLOSE: TOO_CLOSE, LOOKALIKE: LOOKALIKE, UNCERTAIN: UNCERTAIN, 'rosto bom': GOOD_UNKNOWN}
    return next((CAUSES[outcome] for start, outcome in starts.items() if reason.lower().startswith(start)), OTHER_CAUSE)


def short_name(name: str) -> str:
    """"Desconhecido (FACE-XXXX)" -> "Visitante FACE-XXXX"; nomes comuns ficam como estão."""
    if name.startswith('Desconhecido (') and name.endswith(')'):
        return t('Visitante {id}', id=name[len('Desconhecido (') : -1])
    return name


@dataclass
class Reading:
    """Uma leitura do rosto, em números (só registro): serve para saber se quem passa sai borrado."""

    at: float
    side: float  # px
    sharpness: float  # 0 a 1, medida no rosto a 112 px
    norm: float  # tamanho do vetor do reconhecimento: cai com o borrão
    speed: float | None  # larguras de rosto por segundo (None: primeira leitura)
    sim: float  # semelhança com a pessoa mais parecida


@dataclass
class PassageLog:
    """O que foi juntado de uma trilha, quadro a quadro."""

    frames: int = 0
    good_frames: int = 0  # rosto grande, nítido e de frente
    max_side: float = 0.0
    best: dict = field(default_factory=dict)  # nome -> maior semelhança vista
    outcomes: Counter = field(default_factory=Counter)  # classificação -> quadros
    recognized: Counter = field(default_factory=Counter)  # nome reconhecido -> quadros
    lookalike: Counter = field(default_factory=Counter)  # "parecido com" -> quadros
    uncertain: Counter = field(default_factory=Counter)  # "X ou Y" -> quadros
    learn: list = field(default_factory=list)  # resultado de cada tentativa de aprender
    new_person: str = ''  # chegou a ser a pessoa nova do cadastro: como ficou a oferta
    photo_score: float = 0.0  # melhor nota de foto de quem não foi reconhecido
    guided: str = ''  # nome do cadastro guiado que juntou amostras desta trilha
    # luz no rosto (só registro): somas para a média dos quadros analisados
    light_frames: int = 0
    frontal_frames: int = 0  # quadros com o rosto de frente (só neles a diferença entre os lados vale)
    face_bright: float = 0.0
    face_sides: float = 0.0
    face_contrast: float = 0.0
    by_face: str | None = None  # luz pelo rosto, comparando com a referência da pessoa (None: sem referência)
    qualities: list = field(default_factory=list)  # nota de qualidade (eDifFIQA), no máximo a cada 2 s
    angles: list = field(default_factory=list)  # (vertical, lateral) da cabeça em graus, no máximo 2 por segundo
    lights: Counter = field(default_factory=Counter)  # luz do ambiente nos quadros analisados
    started: str = ''  # por que o rosto não continuou uma trilha já aberta
    readings: list[Reading] = field(default_factory=list)  # no máximo MAX_READINGS, as primeiras
    first_box: tuple | None = None  # onde o rosto apareceu, na imagem analisada
    last_box: tuple | None = None
    farthest: float = 0.0  # o máximo que ele se afastou dali, em lados do rosto
    id_deleted: bool = False  # o ID com que o rosto se parecia foi apagado durante a passagem

    def add_light(self, bright: float, sides: float, contrast: float, room_light: str | None,
                  frontal: bool = True) -> None:
        self.light_frames += 1
        self.face_bright += bright
        self.face_contrast += contrast
        if frontal:  # de lado, um dos lados quase não aparece: a diferença mediria o ângulo, não a luz
            self.frontal_frames += 1
            self.face_sides += sides
        if room_light:
            self.lights[room_light] += 1

    def light_summary(self) -> dict | None:
        """Média da luz no rosto durante a passagem (None sem quadro analisado)."""
        n = self.light_frames
        if not n:
            return None
        q = self.qualities
        return {
            'brilho': round(self.face_bright / n),
            'lados': round(self.face_sides / self.frontal_frames, 2) if self.frontal_frames else None,
            'de_frente': f'{self.frontal_frames}/{n}',
            'contraste': round(self.face_contrast / n, 2),
            'qualidade': round(sum(q) / len(q), 2) if q else None,
            'luz': self.lights.most_common(1)[0][0] if self.lights else None,
            'pelo_rosto': self.by_face,
        }

    def angle_summary(self) -> dict | None:
        """Ângulo da cabeça durante a passagem, em graus em relação à câmera (None sem medida).

        O lateral é o ângulo típico com o sinal do lado em que o rosto ficou mais tempo: na mediana dos valores com
        sinal, quem vira para os dois lados daria perto de 0. Vertical negativo é olhando para baixo.
        """
        if not self.angles:
            return None
        sides, pitches = [yaw for _pitch, yaw in self.angles], [pitch for pitch, _yaw in self.angles]
        yaws = [abs(yaw) for yaw in sides]
        negative = sum(yaw < 0 for yaw in sides) > len(sides) / 2
        front = sum(y <= FRONT_YAW for y in yaws)
        profile = sum(y > SIDE_YAW for y in yaws)
        return {
            'lateral': round(median(yaws)) * (-1 if negative else 1),
            'lateral_min': round(min(sides)),
            'lateral_max': round(max(sides)),
            'vertical': round(median(pitches)),
            'vertical_min': round(min(pitches)),
            'vertical_max': round(max(pitches)),
            'ate_25': front,
            'de_25_a_50': len(yaws) - front - profile,
            'mais_de_50': profile,
        }

    def add_place(self, box: tuple) -> None:
        self.first_box, self.last_box = self.first_box or box, box
        self.farthest = max(self.farthest, moved(self.first_box, box))

    def place_summary(self) -> dict | None:
        """Onde o rosto esteve (centro, em px da imagem). Sempre no mesmo ponto e parado: foto, tela ou objeto."""
        if self.first_box is None or self.last_box is None:
            return None
        (ax1, ay1, ax2, ay2), (bx1, by1, bx2, by2) = self.first_box, self.last_box
        return {
            'x': round((ax1 + ax2) / 2),
            'y': round((ay1 + ay2) / 2),
            'x_final': round((bx1 + bx2) / 2),
            'y_final': round((by1 + by2) / 2),
            'andou_rostos': round(self.farthest, 2),
            'parado': self.farthest <= PHOTO_SHIFT,
        }

    def add_reading(self, reading: Reading) -> None:
        if len(self.readings) < MAX_READINGS:
            self.readings.append(reading)

    def forget(self, name: str, person: str | None) -> None:
        """O ID de `name` foi apagado; os quadros dele passam para `person`, se o usuário disse quem era."""
        self.best.pop(name, None)
        if self.guided == name:
            self.guided = ''
        for counter in (self.recognized, self.lookalike):
            frames = counter.pop(name, 0)
            if frames and person:
                counter[person] += frames
            self.id_deleted |= bool(frames) and not person
        for pair in [p for p in self.uncertain if name in p.split(' ou ')]:
            del self.uncertain[pair]
            self.id_deleted = True

    def add(self, side: float, good: bool, scores: dict) -> None:
        self.frames += 1
        self.good_frames += int(good)
        self.max_side = max(self.max_side, side)
        for name, sim in scores.items():
            if sim > self.best.get(name, -1.0):
                self.best[name] = sim


def summarize(log: PassageLog, room: str, start: float, end: float, min_samples: int) -> dict:
    """Resumo da passagem: `texto` (uma linha, para o estado do sensor) e os detalhes."""
    if log.recognized:
        result = ' e '.join(short_name(n) for n, _ in log.recognized.most_common())
        reason = cause = None
    elif log.new_person:
        result = 'Pessoa nova'
        reason, cause = log.new_person, OTHER_CAUSE
    else:
        result = 'Desconhecido'
        reason, cause = _why_unknown(log, min_samples), OTHER_CAUSE if log.id_deleted else CAUSES.get(log.outcomes.most_common(1)[0][0], OTHER_CAUSE)
    best = sorted(log.best.items(), key=lambda kv: kv[1], reverse=True)[:3]
    similarity = ', '.join(f'{short_name(n)} {s:.2f}' for n, s in best)
    when = time.strftime('%H:%M:%S', time.localtime(start))
    text = f'{when} {result}'
    if reason:
        text += f': {reason}'
    if log.guided:
        text += f' [cadastro guiado de {log.guided}]'
    if similarity:
        text += f' (semelhança: {similarity})'
    return {
        'texto': text[:255],
        'ambiente': room,
        'inicio': when,
        'fim': time.strftime('%H:%M:%S', time.localtime(end)),
        'duracao_s': round(end - start, 1),
        'resultado': result,
        'motivo': reason,
        'causa': cause,
        'semelhanca': {short_name(n): round(s, 3) for n, s in best},
        'quadros': log.frames,
        'quadros_bons': log.good_frames,
        'maior_rosto_px': round(log.max_side),
        'classificacao_dos_quadros': dict(log.outcomes.most_common()),
        'aprendizado': _learn_summary(log.learn),
        'melhor_nota_foto': round(log.photo_score) if log.photo_score else None,
        'cadastro_guiado': log.guided or None,
        'luz_rosto': log.light_summary(),
        'angulo_rosto': log.angle_summary(),
        'posicao': log.place_summary(),
    }


def light_text(passage: dict) -> str:
    """Luz no rosto da passagem, para o log (fica fora do texto do sensor no HA)."""
    light = passage.get('luz_rosto')
    if not light:
        return ''
    quality = f", qualidade {light['qualidade']:.2f}" if light['qualidade'] is not None else ''
    sides = f"{light['lados']:.2f}" if light['lados'] is not None else '-'
    by_face = f", pelo rosto: {light['pelo_rosto']}" if light['pelo_rosto'] else ''
    return (f" | rosto: brilho {light['brilho']}, lados {sides}, de frente {light['de_frente']}, "
            f"contraste {light['contraste']:.2f}{quality}, ambiente: {light['luz']}{by_face}")


def place_text(passage: dict) -> str:
    """Posição do rosto na imagem, para o log."""
    place = passage.get('posicao')
    if not place:
        return ''
    if place['parado']:
        return f" | posição: parado em {place['x']},{place['y']}"
    return (f" | posição: de {place['x']},{place['y']} a {place['x_final']},{place['y_final']}, "
            f"afastou-se {place['andou_rostos']:.1f} rostos")


def readings_text(log: PassageLog, start: float) -> str:
    """Leituras da passagem, para o log: hora desde o começo, tamanho, nitidez, vetor, velocidade e semelhança."""
    rows = []
    for r in log.readings:
        speed = '-' if r.speed is None else f'{r.speed:.1f}'
        rows.append(f'{r.at - start:.1f}s {r.side:.0f}px nit {r.sharpness:.2f} vet {r.norm:.1f} vel {speed} sem {r.sim:.2f}')
    return f'começou: {log.started or "-"} | ' + '; '.join(rows)


def reading_rows(log: PassageLog, start: float) -> list[dict]:
    """As mesmas leituras, em colunas."""
    return [{'second': round(r.at - start, 1), 'side': round(r.side), 'sharpness': round(r.sharpness, 2), 'norm': round(r.norm, 1),
             'speed': None if r.speed is None else round(r.speed, 1), 'similarity': round(r.sim, 2)} for r in log.readings]


def counted(numbers: dict | None) -> str | None:
    """"motivo 3, outro 1", ou None sem nada."""
    return ', '.join(f'{name} {value}' for name, value in sorted((numbers or {}).items(), key=lambda kv: -kv[1])) or None


def passage_row(passage: dict, ended: float) -> dict:
    """O resumo da passagem em colunas (ver records.py)."""
    light, angle, place = passage['luz_rosto'] or {}, passage['angulo_rosto'] or {}, passage['posicao'] or {}
    frontal, light_frames = (int(n) for n in light['de_frente'].split('/')) if light else (None, None)
    return {
        'ended': ended, 'result': passage['resultado'], 'reason': passage['motivo'], 'cause': passage['causa'], 'guided': passage['cadastro_guiado'],
        'frames': passage['quadros'], 'good_frames': passage['quadros_bons'], 'side': passage['maior_rosto_px'],
        'photo_score': passage['melhor_nota_foto'], 'outcomes': counted(passage['classificacao_dos_quadros']),
        'learning': str(passage['aprendizado']) if passage['aprendizado'] else None,
        'brightness': light.get('brilho'), 'sides': light.get('lados'), 'frontal': frontal, 'light_frames': light_frames,
        'contrast': light.get('contraste'), 'quality': light.get('qualidade'), 'light': light.get('luz'), 'by_face': light.get('pelo_rosto'),
        'yaw': angle.get('lateral'), 'yaw_min': angle.get('lateral_min'), 'yaw_max': angle.get('lateral_max'),
        'facing': angle_label(angle['lateral']) if angle else None,
        'pitch': angle.get('vertical'), 'pitch_min': angle.get('vertical_min'), 'pitch_max': angle.get('vertical_max'),
        'front': angle.get('ate_25'), 'turned': angle.get('de_25_a_50'), 'profile': angle.get('mais_de_50'),
        'x': place.get('x'), 'y': place.get('y'), 'x_end': place.get('x_final'), 'y_end': place.get('y_final'), 'moved': place.get('andou_rostos'),
    }


def signed(value: int) -> str:
    """O número com o sinal: +30, -30 ou 0."""
    return f'{value:+d}' if value else '0'


def angle_label(yaw: float) -> str:
    """Posição do rosto pelo ângulo lateral em graus."""
    yaw = abs(yaw)
    return t('de frente') if yaw <= FRONT_YAW else t('virado') if yaw <= SIDE_YAW else t('de perfil')


def angle_text(passage: dict) -> str:
    """Ângulo da cabeça na passagem, para o log (fica fora do texto do sensor no HA)."""
    angle = passage.get('angulo_rosto')
    if not angle:
        return ''
    return (f" | ângulo: lateral {signed(angle['lateral'])}°, vertical {signed(angle['vertical'])}° "
            f"(até {FRONT_YAW}°: {angle['ate_25']}, {FRONT_YAW} a {SIDE_YAW}°: {angle['de_25_a_50']}, mais de {SIDE_YAW}°: {angle['mais_de_50']})")


def _why_unknown(log: PassageLog, min_samples: int) -> str:
    """Motivo mais frequente entre os quadros (o que impediu o reconhecimento)."""
    if log.id_deleted:
        return t('o ID com que se parecia foi apagado')
    reason, _count = log.outcomes.most_common(1)[0]
    if reason in (BAD_FACE, NOT_LIVE, TOO_CLOSE):
        return t('{reason} em {n} de {total} quadros', reason=reason, n=log.outcomes[reason], total=log.frames)
    if reason == LOOKALIKE:
        name = short_name(log.lookalike.most_common(1)[0][0])
        return t('parecido com {name}, sem semelhança suficiente para dar o nome', name=name)
    if reason == UNCERTAIN:
        return t('incerto entre {names}', names=log.uncertain.most_common(1)[0][0])
    good = log.outcomes[GOOD_UNKNOWN]
    if good < min_samples:
        return t('rosto bom em {n} quadros, poucos para pessoa nova (mínimo {least})', n=good, least=min_samples)
    return t('rosto bom em {n} quadros, mas acompanhado por pouco tempo para ser considerado pessoa nova', n=good)


def _learn_summary(attempts: list) -> str | None:
    if not attempts:
        return None
    counts = Counter(attempts)
    return ', '.join(f'{text} ({n}x)' if n > 1 else text for text, n in counts.items())
