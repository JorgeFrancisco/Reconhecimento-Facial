"""Aviso da primeira partida: modelos de terceiros, consentimento e limites. Nada é baixado antes do aceite.

Só aparece em uma instalação nova: quem já usava o App segue direto. Enquanto espera, este módulo atende a página no lugar
do App, com as mesmas regras de acesso (administrador do HA ou login próprio).
"""

from __future__ import annotations

import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

from facerec.i18n import nearest, t
from facerec.log import log, speak

from . import mode, storage
from .access import Access
from .language import Languages
from .panel import LOGIN_PAGE, SUPERVISOR_IP, _Handler
from .people import Refused
from .supervisor import ha_language

VERSION = 1  # muda se o aviso mudar a ponto de precisar de um aceite novo
PAGE = Path(__file__).with_name('terms.html')
REPOSITORY = 'https://github.com/JorgeFrancisco/Reconhecimento-Facial/blob/main/'
TERMS = {
    'title': t('Antes de começar'),
    'text': t('Leia os pontos abaixo. O App só baixa os modelos e inicia o reconhecimento depois do aceite.'),
    'items': [
        {'title': t('Uso não comercial'), 'text': t('O App é gratuito para uso não comercial. Os modelos que procuram e reconhecem rostos são de terceiros, e os '
                                                    'principais são liberados pelos '
                                                  'autores somente para pesquisa não comercial. O App os baixa da internet.')},
        {'title': t('Consentimento'), 'text': t('O rosto usado para identificar alguém é dado pessoal sensível (LGPD). Avise e peça o consentimento de quem mora, '
                                                'trabalha ou é recebido no '
                                             'local. A responsabilidade pelo uso é de quem instala.')},
        {'title': t('Não serve para segurança'), 'text': t('Não use para abrir portas ou portões nem para desarmar alarmes. Uma foto ou um vídeo pode enganar o '
                                                           'reconhecimento, e ele também pode '
                                                          'confundir pessoas.')},
        {'title': t('Versão beta'), 'text': t('O App ainda pode apresentar falhas e é oferecido sem garantia.')},
    ],
    'links': [{'text': t('Licença do App'), 'url': t('{repository}LICENSE.pt-BR.md', repository=REPOSITORY)},
              {'text': t('Modelos de terceiros e termos'), 'url': t('{repository}TERCEIROS.md', repository=REPOSITORY)}],
    'accept': t('Li e concordo'),
    'button': t('Continuar'),
    'starting': t('Baixando os modelos e iniciando. Isso pode levar alguns minutos, e esta página abre sozinha ao terminar. Se demorar mais de 10 minutos, '
                  'consulte o log do App.'),
}


def log_language() -> str:
    """O idioma do log: o das entidades. Antes do aceite, o do HA; sem o HA, o inglês."""
    return nearest(None if mode.STANDALONE else ha_language()) if needed() else storage.entity_language()


def needed() -> bool:
    """Instalação nova, ainda sem o aceite. O App já em uso dispensa o aviso."""
    return not storage.in_use()


class _TermsHandler(_Handler):
    accepted: threading.Event

    def _open(self, path: str, query: dict) -> None:
        if path == '':
            self._page(self.page)
        elif path == 'api/terms':
            self._json(200, TERMS)
        else:
            self._json(404, {'error': t('O App ainda não iniciou')})

    def _command(self, path: str, request) -> None:
        if path != 'api/terms':
            self._json(404, {'error': t('O App ainda não iniciou')})
            return
        self._reply(lambda: self._accept(request))

    def _accept(self, request) -> None:
        if not isinstance(request, dict) or request.get('accept') is not True:
            raise Refused(t('Marque a opção para continuar'))
        if not storage.save_terms({'version': VERSION, 'accepted_at': round(time.time())}, self._language()):
            raise Refused(t('Não foi possível gravar o aceite. Verifique o espaço em disco'))
        self._json(200, {'message': ''})
        self.accepted.set()


def serve(accepted: threading.Event, address: tuple[str, int], allowed: str = SUPERVISOR_IP) -> ThreadingHTTPServer:
    access = Access(storage.database()) if mode.STANDALONE else None
    handler = type('Terms', (_TermsHandler,), {'panel': SimpleNamespace(access=access, languages=Languages()), 'allowed': allowed, 'accepted': accepted,
                                               'page': PAGE.read_text(encoding='utf-8'), 'login_page': LOGIN_PAGE.read_text(encoding='utf-8')})
    server = ThreadingHTTPServer(address, handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, name='aviso', daemon=True).start()
    return server


def wait() -> None:
    """Segura a partida até o aceite, só em uma instalação nova."""
    if not needed():
        return
    accepted = threading.Event()
    server = serve(accepted, mode.listen())
    log(t('Instalação nova: abra a página do App e aceite o aviso inicial. Nenhum modelo é baixado antes disso'))
    accepted.wait()
    server.shutdown()
    server.server_close()  # a página do App usa a mesma porta
    speak(storage.entity_language())
    log(t('Aviso inicial aceito: baixando os modelos e iniciando'))
