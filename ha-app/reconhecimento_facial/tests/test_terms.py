"""Aviso da primeira partida: quem o vê, o que responde antes do aceite e a partida depois dele."""

import http.client
import json
import threading
import unittest
from unittest import mock

from adapters.homeassistant import access as access_module
from adapters.homeassistant import mode, storage, terms
from adapters.homeassistant.panel import ADMINS, GROUPS
from tests.test_robustness import TempDataTest

ADMIN = {GROUPS: ADMINS}


class TermsTest(TempDataTest):
    def setUp(self):
        super().setUp()
        for module in (terms, access_module):
            mock.patch.object(module, 'log', self.logged.append).start()

    def serve(self):
        self.accepted = threading.Event()
        server = terms.serve(self.accepted, ('127.0.0.1', 0), '127.0.0.1')
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]

    def request(self, method, path, body=None, headers=ADMIN):
        link = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            link.request(method, path, None if body is None else json.dumps(body), {**headers, 'Content-Type': 'application/json'})
            answer = link.getresponse()
            return answer.status, answer.read().decode()
        finally:
            link.close()

    def test_only_a_new_installation_sees_it(self):
        self.assertTrue(terms.needed())
        for name in ('gallery.json', 'galeria.json', 'history.db', 'people', 'settings.json', 'switches.json', 'terms.json'):
            with self.subTest(name=name):
                path = self.dir / name
                if name == 'people':
                    path.mkdir()
                else:
                    path.write_text('{"cameras": [], "shared": "x", "version": 1}', encoding='utf-8')
                storage._open.clear()
                self.assertFalse(terms.needed())
                with mock.patch.object(terms, 'serve') as serve:
                    terms.wait()  # segue direto
                serve.assert_not_called()
                path.rmdir() if path.is_dir() else path.unlink(missing_ok=True)
                (self.dir / 'app.db').unlink()

    def test_before_accepting_only_the_notice_answers(self):
        self.serve()
        status, page = self.request('GET', '/')
        self.assertEqual(status, 200)
        self.assertIn('id="aviso"', page)
        self.assertEqual(json.loads(self.request('GET', '/api/terms')[1])['title'], terms.TERMS['title'])
        for method, path, body in (('GET', '/api/status', None), ('GET', '/api/people', None), ('POST', '/api/camera', {}), ('POST', '/api/person', {})):
            with self.subTest(path=path):
                self.assertEqual(self.request(method, path, body)[0], 404)
        for wrong in ({}, {'accept': False}, {'accept': 'sim'}, []):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.request('POST', '/api/terms', wrong)[0], 409)
        self.assertFalse(self.accepted.is_set() or storage.database().get('terms'))

    def test_only_an_administrator_accepts(self):
        self.serve()
        self.assertEqual(self.request('POST', '/api/terms', {'accept': True}, {GROUPS: 'system-users'})[0], 403)
        self.assertFalse(self.accepted.is_set())

    def test_accepting_is_kept_and_a_full_disk_does_not_start(self):
        self.serve()
        with mock.patch.object(storage, 'save_terms', return_value=False):
            self.assertEqual(self.request('POST', '/api/terms', {'accept': True})[0], 409)
        self.assertFalse(self.accepted.is_set())
        self.assertEqual(self.request('POST', '/api/terms', {'accept': True})[0], 200)
        self.assertTrue(self.accepted.wait(5))
        self.assertEqual(storage.database().get('terms')['version'], terms.VERSION)
        self.assertFalse(terms.needed())

    def test_standalone_asks_for_the_password_first(self):
        mock.patch.object(mode, 'STANDALONE', True).start()
        self.serve()
        self.assertIn('id="entrada"', self.request('GET', '/', headers={})[1])
        self.assertEqual(self.request('GET', '/api/terms', headers={})[0], 401)
        self.assertEqual(self.request('POST', '/api/terms', {'accept': True}, {})[0], 401)
        self.assertFalse(self.accepted.is_set())

    def test_the_start_waits_and_frees_the_port(self):
        servers = []
        real = terms.serve

        def serve(accepted, address):
            servers.append(real(accepted, ('127.0.0.1', 0), '127.0.0.1'))
            return servers[0]

        with mock.patch.object(terms, 'serve', serve):
            starting = threading.Thread(target=terms.wait, daemon=True)
            starting.start()
            while not servers:
                starting.join(0.01)
            self.port = servers[0].server_address[1]
            self.assertTrue(starting.is_alive())
            self.request('POST', '/api/terms', {'accept': True})
            starting.join(10)
        self.assertFalse(starting.is_alive())
        with self.assertRaises(OSError):
            self.request('GET', '/')


if __name__ == '__main__':
    unittest.main()
