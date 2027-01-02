"""Login da página no modo avulso. Dentro do Home Assistant não é usado: lá o login é o do próprio HA.

- Na primeira vez, a página pede para criar a senha e o código que o App põe no log: sem ele, quem abrisse a página
  antes do dono ficaria com o App.
- A senha nunca é guardada, só o resultado do scrypt com um sal sorteado. Das sessões, só o hash.
- Senha errada várias vezes no mesmo endereço: espera cada vez maior.
- Senha esquecida:  python -m adapters.homeassistant.access  apaga a senha e as sessões; depois é só reiniciar o App. Nada mais é afetado.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time

from facerec.i18n import LANGUAGES, t, translated
from facerec.database import Database
from facerec.log import log

from .people import Refused

COOKIE = 'facerec_session'
SESSION = 30 * 24 * 3600  # s até pedir a senha de novo
MIN_PASSWORD, MAX_PASSWORD = 10, 200
FREE_TRIES = 5  # senhas erradas antes da primeira espera
FIRST_WAIT, LONGEST_WAIT = 30.0, 900.0  # s; dobra a cada novo erro
MAX_ADDRESSES = 1000  # endereços lembrados: não deixa a memória crescer sem fim
MAX_SESSIONS = 50
COST = {'n': 2**15, 'r': 8, 'p': 1, 'maxmem': 64 * 1024 * 1024}


def _hashed(password: str, salt: bytes) -> str:
    return hashlib.scrypt(password.encode(), salt=salt, **COST).hex()


def _mark(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Access:
    def __init__(self, database: Database) -> None:
        self.database = database
        self._lock = threading.Lock()  # também limita a um cálculo de senha por vez
        self._errors: dict[str, tuple[int, float]] = {}  # endereço -> (erros seguidos, esperar até)
        self._salt, self._hash, self._sessions = b'', '', {}  # type: bytes, str, dict[str, float]
        self._load()
        self.code = '' if self._hash else secrets.token_hex(4)
        if self.code:
            first = t('Página do App sem senha. Abra a página e crie uma com este código: {code}', code=self.code)
            for language in LANGUAGES:  # ainda não se sabe o idioma de quem instalou
                log(str(translated(first, language)))

    def _load(self) -> None:
        kept = self.database.get('access') or {}
        try:
            self._salt, self._hash = bytes.fromhex(kept.get('salt', '')), str(kept.get('hash', ''))
        except (ValueError, TypeError):  # sem senha para conferir, só entra quem lê o log
            log(t('Senha da página ilegível: será preciso criá-la de novo'))
        if self._hash:
            self._sessions = dict(self.database.rows('SELECT mark, until FROM sessions'))

    def _save(self) -> None:
        """A senha nova, sem nenhuma sessão de antes."""
        try:
            with self.database.change() as db:
                db.execute('DELETE FROM sessions')
                self.database.set(access={'salt': self._salt.hex(), 'hash': self._hash})
        except OSError as e:
            self._refuse(e)

    def _save_sessions(self) -> None:
        try:
            with self.database.change() as db:
                db.execute('DELETE FROM sessions')
                db.executemany('INSERT INTO sessions VALUES (?, ?)', list(self._sessions.items()))
        except OSError as e:
            self._refuse(e)

    @staticmethod
    def _refuse(e: OSError) -> None:
        log(t('Não foi possível gravar a senha ou a sessão da página: {error}', error=type(e).__name__))
        raise Refused(t('Não foi possível gravar. Verifique o espaço em disco')) from None

    # ------------------------------------------------------------- página ---
    def form(self) -> dict:
        """O formulário de entrada, pronto: a página só exibe."""
        if self._hash:
            return {'title': t('Entrar'), 'text': '', 'button': t('Entrar'),
                    'fields': [{'key': 'password', 'label': t('Senha'), 'type': 'password', 'fill': 'current-password'}]}
        return {'title': t('Criar senha'), 'text': t('Primeiro acesso. O código está no log do App. A senha deve ter pelo menos {least} caracteres.',
                                                     least=MIN_PASSWORD),
                'button': t('Criar senha e entrar'), 'fields': [
                    {'key': 'code', 'label': t('Código do log'), 'type': 'text', 'fill': 'one-time-code'},
                    {'key': 'password', 'label': t('Senha'), 'type': 'password', 'fill': 'new-password'},
                    {'key': 'again', 'label': t('Repita a senha'), 'type': 'password', 'fill': 'new-password'}]}

    def enter(self, request, address: str) -> str:
        """Entra, ou cria a senha no primeiro acesso. Devolve a sessão nova."""
        with self._lock:
            self._wait(address)
            if self._hash:
                self._check(self._text(request, 'password'), address)
            else:
                if not hmac.compare_digest(self._text(request, 'code').strip().lower().encode(), self.code.encode()):
                    self._wrong(address, t('Código incorreto'))
                self._choose(request)
                self.code = ''
                log(t('Senha da página do App criada'))
            self._errors.pop(address, None)
            return self._open()

    def change(self, request, address: str) -> str:
        """Troca a senha e encerra todas as sessões, menos a de quem trocou."""
        with self._lock:
            self._wait(address)
            self._check(self._text(request, 'current'), address)
            self._choose(request)
            self._errors.pop(address, None)
            log(t('Senha da página do App alterada. As outras sessões foram encerradas'))
            return self._open()

    def valid(self, token: str) -> bool:
        return bool(token) and self._sessions.get(_mark(token), 0.0) > time.time()

    def leave(self, token: str) -> None:
        with self._lock:
            if self._sessions.pop(_mark(token), None) is not None:
                self._save_sessions()

    # -------------------------------------------------------------- regras ---
    @staticmethod
    def _text(request, key: str) -> str:
        value = request.get(key) if isinstance(request, dict) else None
        if not isinstance(value, str) or len(value) > MAX_PASSWORD:
            raise Refused(t('Pedido inválido'))
        return value

    def _choose(self, request) -> None:
        password = self._text(request, 'password')
        if len(password) < MIN_PASSWORD:
            raise Refused(t('A senha deve ter pelo menos {least} caracteres', least=MIN_PASSWORD))
        if password != self._text(request, 'again'):
            raise Refused(t('As duas senhas não são iguais'))
        old = self._salt, self._hash, self._sessions
        self._salt = secrets.token_bytes(16)
        self._hash, self._sessions = _hashed(password, self._salt), {}
        try:
            self._save()
        except Refused:
            self._salt, self._hash, self._sessions = old
            raise

    def _open(self) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        kept = sorted(((k, v) for k, v in self._sessions.items() if v > now), key=lambda kv: kv[1])[-(MAX_SESSIONS - 1):]
        self._sessions = {**dict(kept), _mark(token): now + SESSION}
        self._save_sessions()
        return token

    def _check(self, password: str, address: str) -> None:
        if not hmac.compare_digest(_hashed(password, self._salt), self._hash):
            self._wrong(address, t('Senha incorreta'))

    def _wait(self, address: str) -> None:
        left = self._errors.get(address, (0, 0.0))[1] - time.monotonic()
        if left > 0:
            raise Refused(t('Muitas tentativas. Aguarde {left:.0f} s', left=left))

    def _wrong(self, address: str, text: str) -> None:
        count = self._errors.pop(address, (0, 0.0))[0] + 1
        wait = min(FIRST_WAIT * 2 ** min(count - FREE_TRIES, 10), LONGEST_WAIT) if count >= FREE_TRIES else 0.0
        while len(self._errors) >= MAX_ADDRESSES:
            del self._errors[next(iter(self._errors))]
        self._errors[address] = count, time.monotonic() + wait
        if wait:
            log(t('Página do App: {count} tentativas de entrar recusadas de {address}', count=count, address=address))
        raise Refused(text)


def forget_password(database: Database) -> None:
    with database.change() as db:
        db.execute('DELETE FROM sessions')
        database.set(access=None)
    database.tick(now=True)


if __name__ == '__main__':
    from . import storage
    forget_password(storage.database())
    print('Senha apagada. Reinicie o App: o código para criar outra aparece no log')
    print('Password deleted. Restart the App: the code to create another one appears in the log')
