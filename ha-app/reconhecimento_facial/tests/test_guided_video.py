"""Vídeo do Juntar amostras: só com o interruptor ligado, um por pessoa, apagado em 1 hora."""

import http.client
import json
import os
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from adapters.homeassistant import config_page, guided_video, storage
from adapters.homeassistant.byte_range import asked
from adapters.homeassistant.guided_video import KEEP, GuidedVideo, record_command

from tests import test_robustness as base


class FakeFfmpeg:
    """Escreve o arquivo na hora e fica rodando até alguém parar (ou `code` deixar de ser None)."""

    opened: list = []
    content, says, stuck = b'video', b'', False

    def __init__(self, cmd, stdin, stdout, stderr):
        self.cmd, self.code, self.killed = cmd, None, False
        if self.content is not None:
            Path(cmd[-1]).write_bytes(self.content)
        stderr.write(self.says)
        FakeFfmpeg.opened.append(self)

    def poll(self):
        return self.code

    def terminate(self):
        self.code = None if self.stuck else 0

    def kill(self):
        self.code, self.killed = -9, True

    def wait(self, timeout=None):
        if self.code is None:
            raise subprocess.TimeoutExpired('ffmpeg', timeout)


class Videos:
    def prepare(self):
        self.videos = self.dir / 'media' / 'reconhecimento_facial'
        FakeFfmpeg.opened = []
        for target, name, value in ((guided_video, 'FOLDERS', {'app': (self.dir / 'videos', 'só no App'), 'media': (self.videos, 'em Mídia')}), (guided_video.subprocess, 'Popen', FakeFfmpeg),
                                    (guided_video, 'log', self.logged.append)):
            mock.patch.object(target, name, value).start()
        self.disk = mock.patch.object(guided_video.shutil, 'disk_usage').start()
        self.disk.return_value.free = 10 * guided_video.MIN_FREE

    def files(self) -> set[str]:
        return {p.name for p in self.videos.iterdir()} if self.videos.is_dir() else set()

    def age(self, name: str, seconds: float) -> None:
        when = time.time() - seconds
        os.utime(self.videos / name, (when, when))

    def said(self, text: str) -> bool:
        return any(text in line for line in self.logged)


class GuidedVideoTest(Videos, base.TempDataTest):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.video = GuidedVideo('media')

    def film(self, ident='FACE-A', seconds=180.0):
        self.video.start(ident, 'rtsp://camera', 'Sala', seconds)
        return FakeFfmpeg.opened[-1]

    def clean_now(self):
        self.video._checked_at = None
        self.video.tick()

    def test_command_copies_the_original_video_without_sound(self):
        cmd = ' '.join(record_command('rtsp://camera', Path('x.part'), 180.0))
        for piece in ('-rtsp_transport tcp', '-i rtsp://camera -t 180 ', '-map 0:v:0 -c copy'):
            self.assertIn(piece, cmd)
        self.assertNotIn('rtsp_transport', ' '.join(record_command('video.mp4', Path('x.part'), 10)))

    def test_one_video_per_person_and_the_new_one_replaces_the_old(self):
        self.film().code = 0
        self.video.tick()  # o ffmpeg terminou sozinho (ex.: a câmera caiu): fica o que gravou
        self.assertEqual((self.files(), self.video.recording), ({'FACE-A.mp4'}, False))
        with mock.patch.object(FakeFfmpeg, 'content', b'novo'):
            self.film()
        self.assertEqual((self.videos / 'FACE-A.mp4').read_bytes(), b'video')  # o de antes fica até o novo terminar
        self.film('FACE-B')  # outro Juntar amostras encerra o vídeo em andamento
        self.video.stop()
        self.assertEqual(self.files(), {'FACE-A.mp4', 'FACE-B.mp4'})
        self.assertEqual((self.videos / 'FACE-A.mp4').read_bytes(), b'novo')

    def test_deleted_after_one_hour_even_if_the_app_restarted(self):
        self.film()
        self.video.stop()
        self.age('FACE-A.mp4', KEEP - 60)
        self.clean_now()
        self.assertEqual(self.files(), {'FACE-A.mp4'})
        self.assertAlmostEqual(self.video.kept('FACE-A')[1], time.time() + 60, delta=5)
        self.age('FACE-A.mp4', KEEP + 1)
        for name in ('FACE-B.part', 'ferias.mp4'):  # gravação interrompida por uma queda; arquivo que não é do App
            (self.videos / name).write_bytes(b'x')
            self.age(name, KEEP + 1)
        GuidedVideo()
        self.assertEqual(self.files(), {'ferias.mp4'})

    def test_file_from_the_future_does_not_stay_forever(self):
        self.film()
        self.video.stop()
        self.age('FACE-A.mp4', -5 * KEEP)
        self.clean_now()
        self.assertLessEqual(self.video.kept('FACE-A')[1], time.time() + KEEP + 1)

    def test_the_video_being_recorded_is_never_deleted(self):
        self.film()
        self.age('FACE-A.part', KEEP + 1)
        self.clean_now()
        self.assertEqual(self.files(), {'FACE-A.part'})

    def test_error_when_deleting_is_tried_again(self):
        self.film()
        self.video.stop()
        self.age('FACE-A.mp4', KEEP + 1)
        with mock.patch.object(Path, 'unlink', side_effect=PermissionError('em uso')):
            self.clean_now()
        self.assertTrue(self.said('em uso'))
        self.clean_now()
        self.assertEqual(self.files(), set())

    def test_discard_and_forget(self):
        self.film()
        self.video.stop(discard=True)
        self.assertEqual(self.files(), set())
        self.film()
        self.video.stop()
        self.film()
        self.video.forget('FACE-A')
        self.assertEqual((self.files(), self.video.recording), (set(), False))

    def test_camera_without_video_leaves_nothing_and_hides_the_password(self):
        for content in (None, b''):
            with mock.patch.multiple(FakeFfmpeg, content=content, says=b'rtsp://admin:segredo@1.2.3.4/x: Connection refused'):
                self.film().code = 1
                self.video.tick()
            self.assertEqual(self.files(), set())
        self.assertTrue(self.said('Connection refused'))
        self.assertFalse(self.said('segredo'))

    def test_stuck_ffmpeg_is_closed(self):
        with mock.patch.object(FakeFfmpeg, 'stuck', True):
            proc = self.film(seconds=-guided_video.OVERTIME)
            self.video.tick()
        self.assertTrue(proc.killed)
        self.assertEqual(self.files(), {'FACE-A.mp4'})

    def test_does_not_record_with_little_free_space_or_without_ffmpeg(self):
        with mock.patch.object(guided_video.subprocess, 'Popen', side_effect=FileNotFoundError('ffmpeg')):
            self.assertRaises(FileNotFoundError, self.film)
        self.disk.return_value.free = 1
        self.video.start('FACE-A', 'rtsp://camera', 'Sala', 10)
        self.assertFalse(self.video.recording)
        self.assertTrue(self.said('menos de 2 GB'))


    def test_another_folder_counts_for_the_next_video_and_leaves_nothing_behind(self):
        self.film()
        self.video.folder = 'app'  # trocada no meio: este vídeo termina onde começou
        self.video.stop()
        self.assertEqual(self.files(), {'FACE-A.mp4'})
        self.film()
        self.video.stop()
        ours = self.dir / 'videos' / 'FACE-A.mp4'
        self.assertEqual((self.files(), ours.exists(), self.video.kept('FACE-A')[0]), (set(), True, ours))
        os.utime(ours, (time.time() - KEEP - 1,) * 2)
        self.video.folder = 'media'
        self.clean_now()  # vencido na pasta que não está mais escolhida
        self.assertFalse(ours.exists())
        self.video.folder = 'outra'  # valor desconhecido: a de fábrica
        self.assertEqual(self.video.place, 'só no App')


class RangeTest(unittest.TestCase):
    def test_what_the_player_asks(self):
        for header, part in ((None, None), ('', None), ('bytes=0-', (0, 99)), ('bytes=10-19', (10, 19)), ('bytes=90-500', (90, 99)),
                             ('bytes=-10', (90, 99)), ('bytes=-500', (0, 99)), ('bytes=5-2', None), ('bytes=-', None), ('bytes=0-1,5-6', None)):
            self.assertEqual(asked(header, 100), part, header)
        for header in ('bytes=100-', 'bytes=-0'):
            self.assertRaises(ValueError, asked, header, 100)


class PanelTest(Videos, base.AppTest):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.app.guarded('vídeo', self.app.sync_room, self.app.rooms[0])
        self.ana = self.app.gallery.by_name('Ana')
        self.assertEqual(self.app.video.folder, 'app')  # de fábrica, fora das pastas do HA
        self.app.video.folder = 'media'

    def switch(self, on: bool) -> None:
        self.app.tasks.choose_guided(self.app.tasks.guided_seconds, on)

    def start(self) -> None:
        self.app.start_guided(self.ana.id)

    def get(self, path: str, **headers) -> tuple[int, dict, bytes]:
        link = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        try:
            link.request('GET', path, headers={'X-Remote-User-Groups': 'system-admin', **headers})
            answer = link.getresponse()
            return answer.status, dict(answer.headers), answer.read()
        finally:
            link.close()

    def serve(self) -> None:
        server = self.app.panel.start(('127.0.0.1', 0), '127.0.0.1')
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port = server.server_address[1]
        mock.patch.object(self.app.panel, 'ask', lambda job: job()).start()  # sem o laço principal

    def test_the_page_plays_the_video_while_it_is_kept(self):
        self.serve()
        task = lambda: self.app.panel.gallery.person(self.ana.id)['tasks'][0]  # noqa: E731
        path = f'/api/guided-video?id={self.ana.id}'
        self.assertIsNone(task()['video'])
        self.assertEqual(self.get(path)[0], 409)
        self.switch(True)
        self.start()
        self.assertIsNone(task()['video'])  # ainda gravando
        self.app.hub.stop_guided()
        self.app.follow_video()
        self.assertEqual((task()['video']['label'], task()['video']['name']), ('Ver vídeo', f'{self.ana.id}.mp4'))
        status, headers, body = self.get(path)
        self.assertEqual((status, headers['Content-Type'], headers['Cache-Control'], body), (200, 'video/mp4', 'no-store', b'video'))
        status, headers, body = self.get(path, Range='bytes=1-3')
        self.assertEqual((status, headers['Content-Range'], body), (206, 'bytes 1-3/5', b'ide'))
        status, headers, _ = self.get(path, Range='bytes=9-')
        self.assertEqual((status, headers['Content-Range']), (416, 'bytes */5'))
        self.app.video.start('FACE-OUTRO', 'x', 'Sala', 10)
        self.app.video.stop()
        for other in ('FACE-OUTRO', '../gallery', ''):  # só de quem está no cadastro, e nunca um caminho
            self.assertEqual(self.get(f'/api/guided-video?id={other}')[0], 409, other)
        self.app.delete_video(self.ana.id)
        self.assertEqual((task()['video'], self.get(path)[0]), (None, 409))

    def test_the_folder_is_chosen_in_the_settings(self):
        note = lambda: self.app.panel.gallery.person(self.ana.id)['tasks'][0]['record']['note']  # noqa: E731
        self.assertEqual(note(), 'Fica guardado por 1 hora em Mídia')
        for folder, text in (('media', 'em Mídia'), ('app', 'só no App')):
            self.app.settings.video_folder = ''
            self.app.panel.config.tune({'values': {'video_folder': folder}})
            self.assertEqual(note(), f'Fica guardado por 1 hora {text}')
        with mock.patch.object(config_page.mode, 'STANDALONE', True):
            shown = [i['key'] for g in self.app.panel.config.tuning()['groups'] for i in g['items']]
        self.assertNotIn('video_folder', shown)

    def test_off_by_default_and_the_choice_is_kept(self):
        self.assertFalse(self.app.tasks.record_guided)
        self.start()
        self.assertTrue(self.app.hub.guided.active)
        self.assertEqual(FakeFfmpeg.opened, [])
        self.switch(True)
        self.assertTrue(json.loads(storage.PREFS.read_text())['record_guided'])
        self.start()  # já há um em andamento: o botão não começa outro nem grava
        self.assertEqual(FakeFfmpeg.opened, [])

    def test_records_the_chosen_camera_while_the_samples_are_collected(self):
        self.switch(True)
        self.start()
        self.assertIn('-i a ', ' '.join(FakeFfmpeg.opened[-1].cmd))
        self.app.tasks.room = 'Quarto'  # vale para o próximo
        self.app.follow_video()
        self.assertTrue(self.app.video.recording)
        guided = self.app.hub.guided
        with mock.patch.object(guided, 'capture', None):  # terminou, no tempo ou antes: o vídeo termina junto
            self.app.follow_video()
        self.assertFalse(self.app.video.recording)
        self.assertEqual(self.app.video.kept(self.ana.id)[0].name, f'{self.ana.id}.mp4')

    def test_stop_keeps_cancel_and_delete_throw_away(self):
        self.switch(True)
        self.start()
        self.app.hub.stop_guided()
        self.app.follow_video()
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})
        self.start()
        self.app.cancel_guided()
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})  # o anterior, que já estava pronto
        self.app.delete_person(self.app.hub.delete, 'Ana', self.ana.id)
        self.assertEqual(self.files(), set())

    def test_button_deletes_the_video_of_the_chosen_person_and_keeps_the_samples(self):
        self.app.video.start('FACE-OUTRO', 'x', 'Sala', 10)
        self.switch(True)
        self.start()
        self.app.hub.stop_guided()
        self.app.follow_video()
        self.assertEqual(self.files(), {'FACE-OUTRO.mp4', f'{self.ana.id}.mp4'})
        samples = len(self.ana.prototypes)
        for shown in ('Vídeo de Ana apagado', 'Ana não tem vídeo guardado'):
            self.assertEqual(self.app.delete_video(self.ana.id), shown)
            self.assertEqual(self.files(), {'FACE-OUTRO.mp4'})
        self.assertEqual(len(self.ana.prototypes), samples)

    def test_button_during_the_recording_discards_it_and_the_samples_go_on(self):
        self.switch(True)
        self.start()
        self.app.delete_video(self.ana.id)
        self.app.follow_video()
        self.assertEqual((self.files(), self.app.video.recording), (set(), False))
        self.assertTrue(self.app.hub.guided.active)

    def test_turning_off_the_switch_or_the_room_stops_the_recording(self):
        for off in (lambda: self.switch(False), lambda: setattr(self.app.rooms[0], 'on', False)):
            self.switch(True)
            self.start()
            self.assertTrue(self.app.video.recording)
            off()
            self.app.follow_video()
            self.assertFalse(self.app.video.recording)
            self.app.hub.guided.cancel()
        self.switch(True)
        self.start()  # ambiente desligado: a câmera dele não é aberta
        self.assertFalse(self.app.video.recording)

    def test_a_video_error_does_not_stop_the_samples(self):
        self.switch(True)
        with mock.patch.object(guided_video.subprocess, 'Popen', side_effect=OSError('sem memória')):
            self.start()
        self.assertTrue(self.app.hub.guided.active)
        self.assertTrue(self.said('sem memória'))

    def test_stopping_the_app_closes_the_video(self):
        self.switch(True)
        self.start()
        self.turns(1)
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})
