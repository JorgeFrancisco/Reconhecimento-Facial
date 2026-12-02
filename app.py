"""Atalho para o programa do computador (adapters/desktop), rodando a partir da raiz do repositório.

Exemplos:
    .venv\Scripts\python app.py                                  # webcam
    .venv\Scripts\python app.py --source rtsp://IP:8554/sala_h264  # câmera de rede
    .venv\Scripts\python app.py --help                           # todas as opções
"""

import runpy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / 'ha-app' / 'reconhecimento_facial'))
runpy.run_module('adapters.desktop', run_name='__main__', alter_sys=True)
