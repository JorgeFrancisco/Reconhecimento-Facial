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
from .photos import PhotoStore
from .store import GalleryStore, NewerGalleryError

__all__ = [
    'MAX_PROTOTYPES',
    'MIN_PHOTO_SCORE',
    'NEAR_DUPLICATE',
    'PHOTO_IMPROVEMENT',
    'VARIED_PER_CAPTURE',
    'Gallery',
    'GalleryStore',
    'Identity',
    'Match',
    'NewerGalleryError',
    'PhotoStore',
    'normalize',
    'unknown_label',
]
