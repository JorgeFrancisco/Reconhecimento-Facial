"""Leitura da câmera pelo ffmpeg (placa de vídeo), sem câmera nem ffmpeg de verdade."""

import io
import time
import unittest
from unittest import mock

import numpy as np

from facerec.vision import camera as c
from facerec.vision.compact import CompactImage

OUTPUT_LINE = ('  Stream #0:0: Video: rawvideo (BGR[24] / 0x18524742), bgr24(pc, gbr/unknown/unknown, '
               'progressive), 4x2 [SAR 1:1 DAR 2:1], q=2-31, 5 fps, 5 tbn')


class FakeProcess:
    """ffmpeg falso: escreve as mensagens no stderr e as imagens no stdout, depois termina."""

    def __init__(self, stderr_lines: list[str], frames: list[bytes]) -> None:
        self.stderr = io.BytesIO(''.join(f'{line}\n' for line in stderr_lines).encode())
        self.stdout = io.BufferedReader(io.BytesIO(b''.join(frames)))
        self.killed = False

    def poll(self):
        return 0 if self.killed else None

    def kill(self):
        self.killed = True

    def wait(self):
        return 0


def camera_without_thread(**kwargs) -> c.Camera:
    with mock.patch.object(c.threading.Thread, 'start'):
        return c.Camera('rtsp://admin:segredo@cam/x', **kwargs)


class CommandTest(unittest.TestCase):
    def test_hardware_keeps_frames_on_the_video_card_until_the_end(self):
        cmd = c.ffmpeg_command('rtsp://cam/x', 5)
        self.assertNotIn('nobuffer', cmd)  # joga fora a primeira imagem-chave
        self.assertEqual(cmd[cmd.index('-fpsprobesize') + 1], '0')  # não espera para estimar o ritmo do vídeo
        self.assertLess(cmd.index('-fpsprobesize'), cmd.index('-i'))  # opção de entrada: depois do -i não vale
        self.assertIn('vaapi', cmd[cmd.index('-hwaccel') + 1])
        video = cmd[cmd.index('-vf') + 1]
        self.assertTrue(video.startswith(c.pick_frames(5) + ',hwdownload,'))  # descarta quadros antes de tirar da placa
        self.assertNotIn('scale_vaapi', video)  # sem driver que reduza (o iHD do J4125 recusa)
        gpu = c.ffmpeg_command('rtsp://cam/x', 5, gpu_scale=True)
        video = gpu[gpu.index('-vf') + 1]
        self.assertTrue(video.startswith(c.pick_frames(5) + ',scale_vaapi='))  # reduz na placa antes de tirar de lá
        self.assertIn('hwdownload', video)
        self.assertIn('min(iw\\,1920)', video)  # nunca aumenta a imagem
        self.assertEqual(cmd[-5:], ['-pix_fmt', 'bgr24', '-f', 'rawvideo', 'pipe:1'])  # imagens cruas, sem recodificar

    def test_processor_fallback_uses_the_plain_scaler(self):
        cmd = c.ffmpeg_command('rtsp://cam/x', 5, hardware=False)
        self.assertNotIn('-hwaccel', cmd)
        self.assertEqual(cmd[cmd.index('-vf') + 1], c.pick_frames(5) + ',scale=w=min(iw\\,1920):h=-2,' + c.times_filter())
        self.assertEqual(cmd[cmd.index('-fps_mode') + 1], 'passthrough')  # sem segurar nem repetir quadros

    def test_frames_are_picked_without_holding_them(self):
        # o filtro fps segurava as imagens (~3 s de atraso no principal da iM4); select não segura
        self.assertNotIn('fps=', c.pick_frames(5))
        self.assertIn('0.190', c.pick_frames(5))  # 95% do intervalo de 0,2 s

    def test_video_card_images_keep_gray_gray(self):
        # nv12 direto para BGR tingia a imagem do infravermelho (cor 2,0 em vez de 0)
        for gpu_scale in (False, True):
            cmd = c.ffmpeg_command('rtsp://cam/x', 5, gpu_scale=gpu_scale)
            self.assertTrue(cmd[cmd.index('-vf') + 1].endswith(',format=yuv420p,' + c.times_filter()))

    def test_compact_image_leaves_the_video_card_without_conversion(self):
        cmd = c.ffmpeg_command('rtsp://cam/x', 5, gpu_scale=True, compact=True)
        self.assertTrue(cmd[cmd.index('-vf') + 1].endswith(',hwdownload,format=nv12,' + c.times_filter()))
        self.assertEqual(cmd[cmd.index('-pix_fmt') + 1], 'nv12')
        for options in ({'gpu_scale': False}, {'hardware': False}):  # sem a placa reduzindo, continua BGR
            cmd = c.ffmpeg_command('rtsp://cam/x', 5, compact=True, **options)
            self.assertEqual(cmd[cmd.index('-pix_fmt') + 1], 'bgr24')

    def test_checksum_is_only_turned_off_when_ffmpeg_has_the_option(self):
        has = '  checksum          <boolean>    ..FV....... calculate checksums (default true)\n'
        for text, expected in ((has, 'showinfo=checksum=0'), ('Filter showinfo\n', 'showinfo'), (OSError(), 'showinfo')):
            c.times_filter.cache_clear()
            answer = {'side_effect': text} if isinstance(text, OSError) else {'return_value': mock.Mock(stdout=text)}
            with self.subTest(expected=expected), mock.patch.object(c.subprocess, 'run', **answer):
                self.assertEqual(c.times_filter(), expected)
                cmd = c.ffmpeg_command('rtsp://cam/x', 5)
                self.assertTrue(cmd[cmd.index('-vf') + 1].endswith(',' + expected))
        c.times_filter.cache_clear()
        c.times_filter()  # de volta à resposta de verdade

    def test_rtsp_goes_over_tcp(self):
        cmd = c.ffmpeg_command('rtsp://cam/x', 5)
        self.assertEqual(cmd[cmd.index('-rtsp_transport') + 1], 'tcp')

    def test_output_size_ignores_the_codec_tag(self):
        self.assertEqual(c.output_size(OUTPUT_LINE), (4, 2))
        self.assertIsNone(c.output_size('Stream #0:0: Video: hevc (Main), yuv420p'))

    def test_hardware_failure_is_told_apart_from_a_camera_off_line(self):
        self.assertTrue(c.hardware_failed(['Device creation failed: -22.', 'Failed to set value vaapi']))
        self.assertFalse(c.hardware_failed(['rtsp://***@cam: Connection refused']))

    def test_password_never_goes_to_the_log(self):
        self.assertEqual(c.hide_password('rtsp://admin:p%40ss@cam:554/x: Connection timed out'),
                         'rtsp://***@cam:554/x: Connection timed out')
        self.assertEqual(c.hide_password('rtsp://172.30.32.1:8554/sala_ia'), 'rtsp://172.30.32.1:8554/sala_ia')
        # senha com @ e # sem codificar: some tudo até o último @ antes do endereço
        self.assertEqual(c.hide_password('rtsp://admin:a@b#c@cam:554/x'), 'rtsp://***@cam:554/x')


class ReadTest(unittest.TestCase):
    def test_frames_arrive_with_the_size_ffmpeg_reports(self):
        cam = camera_without_thread()
        first, second = bytes(range(0, 240, 10)), bytes(24 * [7])
        info = '[Parsed_showinfo_4 @ 0x55] n:   {} pts:      {} pts_time:{} duration: 1 fmt:bgr24'
        proc = FakeProcess(['Input #0, rtsp', 'Output #0, rawvideo, to \'pipe:1\':', OUTPUT_LINE,
                            info.format(0, 0, 0), info.format(1, 1, 0.2)], [first, second])
        with mock.patch.object(c.subprocess, 'Popen', return_value=proc), mock.patch.object(c, 'log'):
            frames, messages = cam._run_ffmpeg()
        self.assertEqual(frames, 2)
        self.assertFalse(any('showinfo' in m for m in messages))  # não esconde as mensagens de erro
        delay = cam.take_delay()
        self.assertIsNotNone(delay)
        self.assertGreaterEqual(delay[0], 0.0)
        self.assertIsNone(cam.take_delay())  # zera a cada medida
        frame, seq = cam.read()
        self.assertEqual(seq, 2)
        self.assertEqual(frame.shape, (2, 4, 3))
        self.assertTrue(np.all(frame == 7))
        frame[0, 0, 0] = 1  # o motor pode desenhar no quadro
        self.assertTrue(proc.killed)

    def run_compact(self, lines, images):
        cam = camera_without_thread(compact=True)
        cam.hardware, cam.scale_driver = True, 'i965'
        proc = FakeProcess(["Output #0, rawvideo, to 'pipe:1':", OUTPUT_LINE, *lines], images)
        with mock.patch.object(c.subprocess, 'Popen', return_value=proc), mock.patch.object(c, 'log') as log, mock.patch.object(c, 'note', log):
            count, _ = cam._run_ffmpeg()
        return cam, count, ' '.join(str(call) for call in log.call_args_list)

    def test_compact_images_follow_the_color_ffmpeg_reports(self):
        color = '[Parsed_showinfo_4 @ 0x55]   color_range:pc color_space:bt709 color_primaries:bt709 color_trc:bt709'
        scene = bytes([0, 60, 120, 180, 240, 30, 90, 150]) + bytes([100, 150, 128, 128])  # 4x2 em nv12
        cam, count, text = self.run_compact([color], [scene, scene])
        self.assertEqual(count, 2)
        frame, seq = cam.read()
        self.assertEqual((seq, frame.shape), (2, (2, 4, 3)))
        self.assertIsInstance(frame, CompactImage)
        np.testing.assert_array_equal(frame.full(), CompactImage(scene, 4, 2, True, 'bt709').full())
        self.assertIn('cor bt709 0-255', text)

    def test_missing_color_is_waited_for_only_once(self):
        scene = bytes([0, 60, 120, 180, 240, 30, 90, 150]) + bytes([128] * 4)
        with mock.patch.object(c.threading.Event, 'wait', autospec=True, side_effect=c.threading.Event.wait) as wait:
            _, count, text = self.run_compact([], [scene] * 5)
        self.assertEqual(count, 5)
        self.assertEqual(sum(call.args[1:] == (c.COLOR_TIMEOUT,) for call in wait.call_args_list), 1)
        self.assertIn('cor não informada', text)

    def test_empty_compact_image_is_dropped(self):
        scene = bytes([0, 60, 120, 180, 240, 30, 90, 150]) + bytes([128] * 4)
        cam, count, _ = self.run_compact([], [bytes(12), scene])  # Y, U e V zerados: verde
        self.assertEqual((count, cam.read()[1]), (2, 1))
        self.assertTrue(c.green(CompactImage(bytes(1920 * 1080 * 3 // 2), 1920, 1080)))

    def test_first_frames_of_a_connection_are_dropped(self):
        # antes da primeira imagem completa o decodificador entrega imagens verdes: davam "Luminosidade baixa"
        cam = camera_without_thread()
        lisa, cena = bytes(24 * [9]), bytes(range(0, 240, 10))  # 2x4 pixels: lisa e com variação
        verde = bytes([0, 135, 0] * 8)  # imagem vazia do decodificador (Y, U e V zerados)
        frames = [verde, lisa, verde, cena, lisa]
        proc = FakeProcess(["Output #0, rawvideo, to 'pipe:1':", OUTPUT_LINE], frames)
        with mock.patch.object(c.subprocess, 'Popen', return_value=proc), mock.patch.object(c, 'log') as log, mock.patch.object(c, 'note', log):
            count, _ = cam._run_ffmpeg()
        self.assertEqual(count, 5)
        frame, seq = cam.read()
        self.assertEqual(seq, 2)  # só a cena e a lisa depois dela (uma cena lisa de verdade passa)
        self.assertTrue(np.all(frame == 9))
        self.assertEqual(sum('Câmera conectada' in str(call) for call in log.call_args_list), 1)

    def test_empty_decoder_image_is_blank(self):
        green = np.zeros((1080, 1920, 3), np.uint8)
        green[..., 1] = 135
        self.assertTrue(c.blank(green))
        green[:200, :300] = (80, 120, 160)  # um pedaço da cena já decodificado: ainda vazia
        self.assertTrue(c.blank(green))
        scene = np.random.default_rng(1).integers(0, 255, (1080, 1920, 3), dtype=np.uint8)
        self.assertFalse(c.blank(scene))

    def test_no_output_size_means_no_frames(self):
        cam = camera_without_thread()
        proc = FakeProcess(['rtsp://admin:segredo@cam/x: Connection refused'], [])
        with mock.patch.object(c.subprocess, 'Popen', return_value=proc), mock.patch.object(c, 'log'):
            start = time.time()
            frames, messages = cam._run_ffmpeg()
        self.assertEqual(frames, 0)
        self.assertLess(time.time() - start, 2)  # o ffmpeg terminou: não espera o limite todo
        self.assertIn('Connection refused', messages[-1])

    def test_the_driver_that_scales_is_chosen(self):
        drivers = (('', 'padrão: iHD; redimensiona não', False), ('iHD', 'iHD', False), ('i965', 'i965', True))
        with mock.patch.object(c, 'video_card_drivers', return_value=drivers):
            self.assertEqual(c.scaling_driver(), 'i965')
        with mock.patch.object(c, 'video_card_drivers', return_value=drivers[:2]):
            self.assertIsNone(c.scaling_driver())

    def test_without_ffmpeg_or_for_a_webcam_opencv_is_used(self):
        with mock.patch.object(c.shutil, 'which', return_value=None):
            self.assertFalse(camera_without_thread().use_ffmpeg)
        with mock.patch.object(c.shutil, 'which', return_value='/usr/bin/ffmpeg'), \
                mock.patch.object(c.threading.Thread, 'start'):
            self.assertTrue(c.Camera('rtsp://cam/x').use_ffmpeg)
            self.assertFalse(c.Camera('0').use_ffmpeg)


if __name__ == '__main__':
    unittest.main()
