"""Prévia de juntar um visitante a alguém já cadastrado: o que entraria, o que sairia e o que o App recomenda.

Usa as mesmas regras da junção em uma cópia do cadastro. Nada é gravado nem muda na galeria.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from .gallery import Gallery, Identity, normalize
from .gallery.sample import quality_of

SIM_LIKELY = 0.3  # a partir disso o visitante pode ser essa pessoa (abaixo, é preciso conferir a foto)


@dataclass
class JoinPreview:
    before: Identity  # cópia: como o cadastro está
    after: Identity  # cópia: como o cadastro ficaria
    similarity: float
    entering: int
    leaving: int  # do cadastro atual, dão lugar às novas
    unused: int  # não entrariam: repetidas e piores que as que ficam
    held: int  # ficariam suspensas, por parecerem de outra pessoa
    resembles: list[str]  # quem as suspensas parecem
    photo: bool  # a foto do visitante passaria a ser a da pessoa

    @property
    def advised(self) -> bool:
        """O App recomenda juntar: há o que aproveitar, o rosto combina e a maioria das amostras é dela."""
        return self.entering > self.held and self.similarity >= SIM_LIKELY

    @property
    def quality(self) -> tuple[float, float]:
        """Qualidade média das amostras, hoje e depois."""
        return _quality(self.before), _quality(self.after)


def _quality(identity: Identity) -> float:
    return float(np.mean([quality_of(e) for e in identity.all_prototypes])) if identity.all_prototypes else 0.0


def similarity(gallery: Gallery, visitor: Identity, person: Identity) -> float:
    """Semelhança do rosto do visitante (média das amostras) com a amostra mais parecida da pessoa."""
    if not visitor.all_prototypes or not person.all_prototypes:
        return 0.0
    return gallery.similarity(person, normalize(np.mean(visitor.all_prototypes, axis=0)))


def likeness(gallery: Gallery, visitor: Identity) -> list[tuple[Identity, float]]:
    """Todas as pessoas com amostras, da mais parecida com o visitante para a menos."""
    if not visitor.all_prototypes:
        return [(i, 0.0) for i in gallery.index.compared]
    people, sims = gallery.similarities(normalize(np.mean(visitor.all_prototypes, axis=0)))
    return [(people[n], float(sims[n])) for n in np.argsort(-sims, kind='stable')]


def preview(gallery: Gallery, visitor: Identity, person: Identity, samples: list[np.ndarray], night: bool) -> JoinPreview:
    """`samples`: as que a oferta de cadastro juntou e ainda não estão guardadas no visitante."""
    before, after = (replace(person, prototypes=list(person.prototypes), night_prototypes=list(person.night_prototypes)) for _ in range(2))
    arriving, held = gallery.try_join(visitor, after, samples, night)
    stay = {id(e) for e in after.all_prototypes}
    entering = sum(id(e) in stay for e in arriving)
    return JoinPreview(
        before, after, similarity(gallery, visitor, person), entering, sum(id(e) not in stay for e in person.all_prototypes),
        len(arriving) - entering, len(held), sorted({v.resembles for v in held if v.resembles}),
        bool(arriving) and gallery.has_photo(visitor) and visitor.photo_score > person.photo_score)
