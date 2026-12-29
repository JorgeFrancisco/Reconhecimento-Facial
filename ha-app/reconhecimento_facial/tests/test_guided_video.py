"""Vídeo do Juntar amostras: só com o interruptor ligado, um por pessoa, apagado em 1 hora."""

import json
import os
import subprocess
import time
from pathlib import Path
from unittest import mock

from adapters.homeassistant import guided_video, storage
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
        for target, name, value in ((guided_video, 'VIDEOS', self.videos), (guided_video.subprocess, 'Popen', FakeFfmpeg),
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
        self.video = GuidedVideo()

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
        self.assertAlmostEqual(self.video.kept()[0][1], time.time() + 60, delta=5)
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
        self.assertLessEqual(self.video.kept()[0][1], time.time() + KEEP + 1)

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


class PanelTest(Videos, base.AppTest):
    def setUp(self):
        super().setUp()
        self.prepare()
        self.app.guarded('vídeo', self.app.sync_room, self.app.rooms[0])
        self.ana = self.app.gallery.by_name('Ana')
        self.app.pub.edit_id = f'Ana ({self.ana.id})'

    def switch(self, text: str) -> None:
        self.app.pub.COMMANDS['editar/juntar/gravar/set'](self.app.pub, self.client, text)

    def press(self, flag: str) -> None:
        setattr(self.app.pub, flag, True)
        self.app.handle_commands()

    def published(self, topic: str) -> str:
        return [c.args[1] for c in self.client.publish.call_args_list if c.args[0].endswith(topic)][-1]

    def test_off_by_default_and_the_choice_is_kept(self):
        self.assertFalse(self.app.pub.record_guided)
        self.press('guided_requested')
        self.assertTrue(self.app.hub.guided.active)
        self.assertEqual(FakeFfmpeg.opened, [])
        self.switch('ON')
        self.assertTrue(json.loads(storage.PREFS.read_text())['record_guided'])
        self.assertEqual(self.published('juntar/gravar'), 'ON')
        self.press('guided_requested')  # já há um em andamento: o botão não começa outro nem grava
        self.assertEqual(FakeFfmpeg.opened, [])

    def test_records_the_chosen_camera_while_the_samples_are_collected(self):
        self.switch('ON')
        self.press('guided_requested')
        self.assertIn('-i a ', ' '.join(FakeFfmpeg.opened[-1].cmd))
        self.app.pub.guided_room = 'Quarto'  # vale para o próximo
        self.app.follow_video()
        self.assertEqual(self.published('juntar/video'), 'Gravando')
        guided = self.app.hub.guided
        with mock.patch.object(guided, 'capture', None):  # terminou, no tempo ou antes: o vídeo termina junto
            self.app.follow_video()
        self.assertFalse(self.app.video.recording)
        self.assertRegex(self.published('juntar/video'), r'^Ana, até \d\d:\d\d$')

    def test_stop_keeps_cancel_and_delete_throw_away(self):
        self.switch('ON')
        self.press('guided_requested')
        self.press('guided_stop_requested')
        self.app.follow_video()
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})
        self.press('guided_requested')
        self.press('guided_cancel_requested')
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})  # o anterior, que já estava pronto
        self.app.pub.delete_name = 'Ana'
        self.press('delete_requested')
        self.assertEqual(self.files(), set())

    def test_button_deletes_the_video_of_the_chosen_person_and_keeps_the_samples(self):
        self.app.video.start('FACE-OUTRO', 'x', 'Sala', 10)
        self.switch('ON')
        self.press('guided_requested')
        self.press('guided_stop_requested')
        self.app.follow_video()
        self.assertEqual(self.files(), {'FACE-OUTRO.mp4', f'{self.ana.id}.mp4'})
        samples = len(self.ana.prototypes)
        for shown in ('Vídeo de Ana apagado', 'Ana não tem vídeo guardado'):
            self.press('video_delete_requested')
            self.app.follow_video()
            self.assertEqual(self.published('juntar/video'), shown)
            self.assertEqual(self.files(), {'FACE-OUTRO.mp4'})
        self.assertEqual(len(self.ana.prototypes), samples)
        self.app.video_note = ('', 0.0)  # o aviso sai sozinho
        self.app.follow_video()
        self.assertEqual(self.published('juntar/video'), 'Nenhum vídeo guardado')
        self.app.pub.edit_id = ''
        self.press('video_delete_requested')
        self.app.follow_video()
        self.assertEqual(self.published('juntar/video'), 'Escolha o ID para apagar o vídeo')

    def test_button_during_the_recording_discards_it_and_the_samples_go_on(self):
        self.switch('ON')
        self.press('guided_requested')
        self.press('video_delete_requested')
        self.app.follow_video()
        self.assertEqual((self.files(), self.app.video.recording), (set(), False))
        self.assertTrue(self.app.hub.guided.active)

    def test_turning_off_the_switch_or_the_room_stops_the_recording(self):
        for off in (lambda: self.switch('OFF'), lambda: setattr(self.app.rooms[0], 'on', False)):
            self.switch('ON')
            self.press('guided_requested')
            self.assertTrue(self.app.video.recording)
            off()
            self.app.follow_video()
            self.assertFalse(self.app.video.recording)
            self.app.hub.guided.cancel()
        self.switch('ON')
        self.press('guided_requested')  # ambiente desligado: a câmera dele não é aberta
        self.assertFalse(self.app.video.recording)

    def test_a_video_error_does_not_stop_the_samples(self):
        self.switch('ON')
        with mock.patch.object(guided_video.subprocess, 'Popen', side_effect=OSError('sem memória')):
            self.press('guided_requested')
        self.assertTrue(self.app.hub.guided.active)
        self.assertTrue(self.said('sem memória'))

    def test_stopping_the_app_closes_the_video(self):
        self.switch('ON')
        self.press('guided_requested')
        self.turns(1)
        self.assertEqual(self.files(), {f'{self.ana.id}.mp4'})
