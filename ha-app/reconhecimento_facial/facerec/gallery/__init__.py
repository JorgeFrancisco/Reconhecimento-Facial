"""Galeria de rostos: pessoas, amostras, fotos e gravação em disco."""

from .gallery import (
    MAX_PROTOTYPES,
    MIN_PHOTO_SCORE,
    NEAR_DUPLICATE,
    PHOTO_IMPROVEMENT,
    VARIED_PER_CAPTURE,
    Gallery,
    Identity,
    Match,
    normalize,
    unknown_label,
)
from .people_store import PeopleStore
from .photos import PhotoStore
from .store import EmbeddingModel, GalleryRefused, GalleryStore, NewerGalleryError, OtherModelError

__all__ = [
    'MAX_PROTOTYPES',
    'MIN_PHOTO_SCORE',
    'NEAR_DUPLICATE',
    'PHOTO_IMPROVEMENT',
    'VARIED_PER_CAPTURE',
    'EmbeddingModel',
    'Gallery',
    'GalleryRefused',
    'GalleryStore',
    'Identity',
    'Match',
    'NewerGalleryError',
    'OtherModelError',
    'PeopleStore',
    'PhotoStore',
    'normalize',
    'unknown_label',
]
