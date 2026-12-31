"""Login da página no modo avulso. Dentro do Home Assistant não é usado: lá o login é o do próprio HA.

- Na primeira vez, a página pede para criar a senha e o código que o App põe no log: sem ele, quem abrisse a página
  antes do dono ficaria com o App.
- A senha nunca é guardada, só o resultado do scrypt com um sal sorteado. Das sessões, só o hash.
- Senha errada várias vezes no mesmo endereço: espera cada vez maior.
- Senha esquecida: apagar o access.json da pasta de dados e reiniciar. A galeria não é afetada.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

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
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()  # também limita a um cálculo de senha por vez
        self._errors: dict[str, tuple[int, float]] = {}  # endereço -> (erros seguidos, esperar até)
        self._salt, self._hash, self._sessions = b'', '', {}  # type: bytes, str, dict[str, float]
        self._load()
        self.code = '' if self._hash else secrets.token_hex(4)
        if self.code:
            log(f'Página do App sem senha. Abra a página e crie uma com este código: {self.code}')

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding='utf-8'))
            self._salt, self._hash = bytes.fromhex(raw['salt']), str(raw['hash'])
            self._sessions = {str(k): float(v) for k, v in raw['sessions'].items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            # sem senha para conferir, só entra quem lê o log
            self._salt, self._hash, self._sessions = b'', '', {}
            log(f'{self.path.name} ilegível ({type(e).__name__}): será preciso criar a senha de novo')

    def _save(self) -> None:
        tmp = self.path.with_name(self.path.name + '.tmp')
        try:
            with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as file:
                json.dump({'salt': self._salt.hex(), 'hash': self._hash, 'sessions': self._sessions}, file)
            os.replace(tmp, self.path)
        except OSError as e:
            log(f'Não foi possível gravar {self.path.name}: {type(e).__name__}')
            raise Refused('Não foi possível gravar. Verifique o espaço em disco') from None

    # ------------------------------------------------------------- página ---
    def form(self) -> dict:
        """O formulário de entrada, pronto: a página só exibe."""
        if self._hash:
            return {'title': 'Entrar', 'text': '', 'button': 'Entrar',
                    'fields': [{'key': 'password', 'label': 'Senha', 'type': 'password', 'fill': 'current-password'}]}
        return {'title': 'Criar senha', 'text': f'Primeiro acesso. O código está no log do App. A senha deve ter pelo menos {MIN_PASSWORD} caracteres.',
                'button': 'Criar senha e entrar', 'fields': [
                    {'key': 'code', 'label': 'Código do log', 'type': 'text', 'fill': 'one-time-code'},
                    {'key': 'password', 'label': 'Senha', 'type': 'password', 'fill': 'new-password'},
                    {'key': 'again', 'label': 'Repita a senha', 'type': 'password', 'fill': 'new-password'}]}

    def enter(self, request, address: str) -> str:
        """Entra, ou cria a senha no primeiro acesso. Devolve a sessão nova."""
        with self._lock:
            self._wait(address)
            if self._hash:
                self._check(self._text(request, 'password'), address)
            else:
                if not hmac.compare_digest(self._text(request, 'code').strip().lower().encode(), self.code.encode()):
                    self._wrong(address, 'Código incorreto')
                self._choose(request)
                self.code = ''
                log('Senha da página do App criada')
            self._errors.pop(address, None)
            return self._open()

    def change(self, request, address: str) -> str:
        """Troca a senha e encerra todas as sessões, menos a de quem trocou."""
        with self._lock:
            self._wait(address)
            self._check(self._text(request, 'current'), address)
            self._choose(request)
            self._errors.pop(address, None)
            log('Senha da página do App alterada. As outras sessões foram encerradas')
            return self._open()

    def valid(self, token: str) -> bool:
        return bool(token) and self._sessions.get(_mark(token), 0.0) > time.time()

    def leave(self, token: str) -> None:
        with self._lock:
            if self._sessions.pop(_mark(token), None) is not None:
                self._save()

    # -------------------------------------------------------------- regras ---
    @staticmethod
    def _text(request, key: str) -> str:
        value = request.get(key) if isinstance(request, dict) else None
        if not isinstance(value, str) or len(value) > MAX_PASSWORD:
            raise Refused('Pedido inválido')
        return value

    def _choose(self, request) -> None:
        password = self._text(request, 'password')
        if len(password) < MIN_PASSWORD:
            raise Refused(f'A senha deve ter pelo menos {MIN_PASSWORD} caracteres')
        if password != self._text(request, 'again'):
            raise Refused('As duas senhas não são iguais')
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
        self._save()
        return token

    def _check(self, password: str, address: str) -> None:
        if not hmac.compare_digest(_hashed(password, self._salt), self._hash):
            self._wrong(address, 'Senha incorreta')

    def _wait(self, address: str) -> None:
        left = self._errors.get(address, (0, 0.0))[1] - time.monotonic()
        if left > 0:
            raise Refused(f'Muitas tentativas. Aguarde {left:.0f} s')

    def _wrong(self, address: str, text: str) -> None:
        count = self._errors.pop(address, (0, 0.0))[0] + 1
        wait = min(FIRST_WAIT * 2 ** min(count - FREE_TRIES, 10), LONGEST_WAIT) if count >= FREE_TRIES else 0.0
        while len(self._errors) >= MAX_ADDRESSES:
            del self._errors[next(iter(self._errors))]
        self._errors[address] = count, time.monotonic() + wait
        if wait:
            log(f'Página do App: {count} tentativas de entrar recusadas de {address}')
        raise Refused(text)
