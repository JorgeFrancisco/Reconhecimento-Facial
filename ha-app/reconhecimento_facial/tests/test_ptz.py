"""Girar a câmera por ONVIF, contra uma câmera de mentira que confere a senha e o horário como as de verdade."""

import base64
import hashlib
import re
import threading
import unittest
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from facerec import ptz
from facerec.ptz import DIRECTIONS, STEPS, Motor, NoAnswer

T = 'xmlns:t="http://www.onvif.org/ver10/schema"'


class CameraServer(BaseHTTPRequestHandler):
    """A câmera: relógio adiantado, e anda só com a senha certa."""

    def log_message(self, *_args):
        pass

    def do_POST(self):  # noqa: N802
        text, camera = self.rfile.read(int(self.headers['Content-Length'])).decode(), self.server
        now = datetime.now(timezone.utc) + camera.ahead
        if 'GetSystemDateAndTime' in text:
            body = (f'<x {T}><t:UTCDateTime><t:Time><t:Hour>{now.hour}</t:Hour><t:Minute>{now.minute}</t:Minute><t:Second>{now.second}</t:Second></t:Time>'
                    f'<t:Date><t:Year>{now.year}</t:Year><t:Month>{now.month}</t:Month><t:Day>{now.day}</t:Day></t:Date></t:UTCDateTime></x>')
        elif not self.signed(text, now):
            self.send_error(400)
            return
        elif 'GetCapabilities' in text:
            body = f'<x {T}><t:Media><t:XAddr>http://10.9.9.9/media</t:XAddr></t:Media>'
            body += '<t:PTZ><t:XAddr>http://10.9.9.9/ptz</t:XAddr></t:PTZ></x>' if camera.turns else '</x>'
        elif 'GetProfiles' in text:
            body = f'<x {T} xmlns:m="{ptz.MEDIA}"><m:Profiles token="sem"/><m:Profiles token="P&amp;1"><t:PTZConfiguration/></m:Profiles></x>'
        else:
            camera.commands.append((self.path, text))
            if camera.refuse in text:
                self.send_error(500)
                return
            body = '<ok/>'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(camera.spoil or body.encode())

    @staticmethod
    def signed(text, now):
        nonce, created, digest = (re.search(f'<{tag}[^>]*>([^<]*)<', text).group(1) for tag in ('Nonce', 'Created', 'Password'))
        late = abs(now - datetime.strptime(created, '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc))
        right = hashlib.sha1(base64.b64decode(nonce) + created.encode() + 'se@nha'.encode()).digest()
        return late < timedelta(seconds=5) and digest == base64.b64encode(right).decode() and '<Username>ana</Username>' in text


class MotorTest(unittest.TestCase):
    def setUp(self):
        self.camera = ThreadingHTTPServer(('127.0.0.1', 0), CameraServer)
        self.camera.ahead, self.camera.turns, self.camera.commands = timedelta(hours=3), True, []
        self.camera.refuse, self.camera.spoil = 'nada', b''
        threading.Thread(target=self.camera.serve_forever, daemon=True).start()
        self.addCleanup(self.camera.server_close)
        self.addCleanup(self.camera.shutdown)
        self.logged = []
        for name, value in (('PORTS', (1, self.camera.server_address[1])), ('ANSWER', 3), ('log', self.logged.append)):
            patch = mock.patch.object(ptz, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.motor = Motor('rtsp://ana:se%40nha@127.0.0.1:554/x', 'Sala')

    def test_moves_and_always_stops(self):
        self.motor.find()
        self.assertTrue(self.motor.ready)
        for direction, sides in (('left', ('x="-0.15"', 'y="0.0"')), ('up', ('x="0.0"', 'y="0.15"'))):
            self.camera.commands.clear()
            self.motor.move(direction, 'Ajuste fino')
            (path, move), (_, stop) = self.camera.commands
            self.assertEqual(path, '/ptz')  # o caminho da câmera, no endereço que a pessoa configurou
            self.assertTrue('<ContinuousMove' in move and 'P&amp;1' in move and all(s in move for s in sides), move)
            self.assertIn('<Stop', stop)
            self.assertNotIn('se@nha', move)
        self.camera.commands.clear()
        self.camera.refuse = 'ContinuousMove'
        with self.assertRaises(NoAnswer):
            self.motor.move('up', 'Mínimo')
        self.assertIn('<Stop', self.camera.commands[-1][1])

    def test_a_camera_that_does_not_turn_has_no_buttons(self):
        self.camera.turns = False
        self.motor._search()
        self.assertFalse(self.motor.ready)
        self.assertIn('sem movimento', self.logged[-1])

    def test_searches_again_until_the_camera_answers(self):
        self.camera.spoil = b'<quebrado'
        waits = []

        def sleep(seconds):
            waits.append(seconds)
            if len(waits) == 2:
                self.camera.spoil = b''

        with mock.patch.object(ptz.time, 'sleep', sleep):
            self.motor._search()
        self.assertTrue(self.motor.ready)
        self.assertEqual((len(waits), len(self.logged)), (2, 2))  # avisa uma vez só, e quando achou

    def test_wrong_password_and_huge_answers_are_refused(self):
        self.motor.password = 'errada'
        with self.assertRaisesRegex(NoAnswer, 'recusou'):
            self.motor.find()
        self.camera.spoil = b' ' * (ptz.MAX_ANSWER + 1)
        with self.assertRaisesRegex(NoAnswer, 'grande'):
            self.motor.find()
        self.camera.spoil = b'<x/>'  # sem a hora: vale a do App
        self.assertTrue(self.motor._base())

    def test_only_a_camera_with_a_user_is_searched(self):
        with mock.patch.object(ptz.threading, 'Thread') as thread:
            for source in ('0', 'video.mp4', 'rtsp://172.30.32.1:8554/sala'):
                Motor(source).start()
            thread.assert_not_called()
            self.motor.start()
            thread.assert_called_once()

    def test_the_steps_are_the_approved_ones(self):
        self.assertEqual(len(STEPS), 6)
        self.assertTrue(all(0.15 <= speed <= 1 and 0 < seconds <= 1 for speed, seconds in STEPS.values()))
        self.assertEqual(set(DIRECTIONS), {'up', 'down', 'left', 'right'})


if __name__ == '__main__':
    unittest.main()
