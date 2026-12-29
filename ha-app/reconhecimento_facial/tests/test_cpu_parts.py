"""CPU de cada parte do App no resumo de minuto."""

import threading
import unittest
from unittest import mock

from adapters.homeassistant.__main__ import cpu_part
from facerec import cpu_parts as c
from facerec import room as room_module


class CpuPartsTest(unittest.TestCase):
    def setUp(self):
        self.clock, self.threads, self.total = 0.0, {}, 0.0
        for name, value in (('thread_cpu_seconds', lambda: dict(self.threads)), ('process_cpu_seconds', lambda: self.total)):
            patch = mock.patch.object(c, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch.object(c.time, 'thread_time', lambda: self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.parts = c.CpuParts()
        self.me = threading.get_native_id()
        self.threads = {self.me: 0.0, -1: 5.0}
        self.assertIsNone(self.parts.take())  # a primeira só marca o começo

    def spend(self, seconds):
        self.clock += seconds

    def test_inner_part_is_not_counted_twice(self):
        with self.parts.part('análise'):
            self.spend(1)
            with self.parts.part('reconhecer'):
                self.spend(2)
            self.spend(3)
        self.threads[self.me], self.total = 7.0, 7.0
        self.assertEqual(self.parts.take(), {'análise': 4, 'reconhecer': 2, c.LOOP: 1, c.OTHERS: 0})

    def test_model_threads_are_shared_by_what_each_model_spent(self):
        detector = mock.Mock(detect=lambda seconds: self.spend(seconds) or 'rostos')
        recognizer = mock.Mock(get_embedding=self.spend)
        self.parts.model(detector, 'procurar', 'detect')
        self.parts.model(recognizer, 'reconhecer', 'get_embedding')
        self.assertEqual(detector.detect(3), 'rostos')
        recognizer.get_embedding(1)
        self.threads, self.total = {self.me: 4.0, -1: 9.0}, 10.0  # -1: thread do onnxruntime, sem nome no Python
        self.assertEqual(self.parts.take(), {'procurar': 6, 'reconhecer': 2, c.LOOP: 0, c.OTHERS: 2})

    def test_named_threads_have_their_own_part(self):
        stop = threading.Event()
        reader = threading.Thread(target=stop.wait, name='receber imagens', daemon=True)
        reader.start()
        self.addCleanup(stop.set)
        self.threads[reader.native_id], self.total = 2.0, 3.0
        self.assertEqual(self.parts.take(), {'receber imagens': 2, c.LOOP: 0, c.OTHERS: 1})

    def test_a_failing_part_is_closed_and_other_threads_do_not_interfere(self):
        with self.assertRaises(ValueError), self.parts.part('a'):
            self.spend(1)
            raise ValueError
        def other():
            with self.parts.part('b'):
                self.spend(5)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        steps, = self.parts._steps.values()
        self.assertEqual(steps.open, [])
        self.assertNotIn('b', steps.spent)

    def test_an_analysis_thread_that_joined_is_measured(self):
        tid = []

        def analysis():
            self.parts.join()
            tid.append(threading.get_native_id())
            with self.parts.part('reconhecer'):
                self.spend(4)
        thread = threading.Thread(target=analysis)
        thread.start()
        thread.join()
        with self.parts.part('reconhecer'):
            self.spend(1)
        self.threads = {self.me: 2.0, tid[0]: 4.5}
        self.total = 6.5
        self.assertEqual(self.parts.take(), {'reconhecer': 5, c.LOOP: 1.5, c.OTHERS: 0})

    def test_nothing_outside_linux(self):
        self.threads = {}
        self.assertIsNone(self.parts.take())
        self.assertIsNone(self.parts.take())

    def test_line_in_the_log(self):
        logged, parts = [], mock.Mock(take=mock.Mock(side_effect=[None, {'reconhecer': 3.0, 'laço': 6.0, 'gravar': 0.0}]))
        report = room_module.MinuteReport(parts)
        with mock.patch.object(room_module, 'process_cpu_seconds', side_effect=[0.0, 9.0]), \
                mock.patch.object(room_module, 'log', logged.append), \
                mock.patch.object(room_module.time, 'time', side_effect=[0, 60]):
            report.log_cpu([])
            report.log_cpu([])
        self.assertEqual(logged, ['[CPU 1 min, % de um núcleo] App 15%', '[CPU do App por parte] laço 10.0%, reconhecer 5.0%'])

    def test_steps_of_the_loop(self):
        self.assertEqual([cpu_part(w) for w in ('análise da Sala', 'gravar a galeria', 'lista da Sala')],
                         ['análise sem modelo', 'gravar', 'painel e comandos'])


if __name__ == '__main__':
    unittest.main()
