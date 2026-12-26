"""Bibliotecas com versão exata e iguais no App (Dockerfile) e no computador e na CI (requirements.txt)."""

import re
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
DOCKERFILE, REQUIREMENTS = APP / 'Dockerfile', APP.parents[1] / 'requirements.txt'


@unittest.skipUnless(DOCKERFILE.exists() and REQUIREMENTS.exists(), 'fora do repo')
class DependenciesTest(unittest.TestCase):
    def setUp(self):
        self.computer = REQUIREMENTS.read_text(encoding='utf-8').split()
        install = re.search(r'^RUN pip install (.+)$', DOCKERFILE.read_text(encoding='utf-8'), re.M).group(1)
        self.app = install.replace('"', '').split()

    def test_every_version_is_exact(self):
        # com versão solta, montar o App de novo no HA poderia trazer uma biblioteca nunca testada
        self.assertEqual([p for p in self.computer + self.app if not re.fullmatch(r'[\w\[\]-]+==[\d.]+', p)], [])

    def test_app_and_computer_use_the_same(self):
        self.assertEqual(sorted(self.app), sorted(self.computer))

    def test_only_one_opencv(self):
        # o uniface já instala o opencv-python: outro pacote (headless, contrib) escreveria na mesma pasta cv2
        for packages in (self.app, self.computer):
            names = [re.split(r'[\[=<>]', p)[0] for p in packages]
            self.assertEqual([n for n in names if n.startswith('opencv')], ['opencv-python'])


if __name__ == '__main__':
    unittest.main()
