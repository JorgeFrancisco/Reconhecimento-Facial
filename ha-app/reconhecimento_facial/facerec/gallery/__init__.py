"""Galeria de rostos: pessoas, amostras, fotos e gravação em disco."""

from .gallery import (
    MIN_PHOTO_SCORE,
    NEAR_DUPLICATE,
    PHOTO_IMPROVEMENT,
    Gallery,
    Identity,
    Match,
    normalize,
    unknown_label,
)
from .photos import PhotoStore
from .store import GalleryStore, NewerGalleryError

__all__ = [
    'MIN_PHOTO_SCORE',
    'NEAR_DUPLICATE',
    'PHOTO_IMPROVEMENT',
    'Gallery',
    'GalleryStore',
    'Identity',
    'Match',
    'NewerGalleryError',
    'PhotoStore',
    'normalize',
    'unknown_label',
]
