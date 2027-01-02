"""Uma foto por ID (a melhor já vista), guardada como <ID>.jpg."""

from __future__ import annotations

import os
from pathlib import Path

JPEG_START, JPEG_END = b'\xff\xd8', b'\xff\xd9'


class PhotoStore:
    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def path(self, identity_id: str) -> Path:
        return self.directory / f'{identity_id}.jpg'

    def exists(self, identity_id: str) -> bool:
        return self.path(identity_id).exists()

    def read(self, identity_id: str) -> bytes | None:
        path = self.path(identity_id)
        return path.read_bytes() if path.exists() else None

    def whole(self, identity_id: str) -> bool:
        """A foto existe e vai do começo ao fim de um JPEG: vazia ou pela metade, não serve."""
        try:
            with open(self.path(identity_id), 'rb') as file:
                start = file.read(len(JPEG_START))
                file.seek(-len(JPEG_END), os.SEEK_END)
                return start == JPEG_START and file.read() == JPEG_END
        except OSError:  # não existe, ou está vazia
            return False

    def write(self, identity_id: str, jpeg: bytes) -> None:
        path = self.path(identity_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + '.tmp')
        tmp.write_bytes(jpeg)
        os.replace(tmp, path)  # de uma vez: se a energia cair no meio, fica a foto anterior

    def copy(self, source_id: str, target_id: str) -> None:
        jpeg = self.read(source_id)
        if jpeg is not None:
            self.write(target_id, jpeg)

    def delete(self, identity_id: str) -> None:
        self.path(identity_id).unlink(missing_ok=True)
