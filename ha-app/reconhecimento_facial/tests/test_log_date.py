"""Cada linha do log traz a data: o HA guarda mais de um dia, e só com a hora os dias se confundiam."""

import contextlib
import io
import time
import unittest

from facerec.i18n import EN, PT, t
from facerec.log import error_text, log, speak


class LogDateTest(unittest.TestCase):
    def test_each_line_starts_with_the_date_and_the_time(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            before = int(time.time())
            log('Sala: Ninguém')
            after = time.time()
        day, hour, message = out.getvalue().rstrip('\n').split(' ', 2)
        written = time.mktime(time.strptime(f'{day} {hour}', '%d/%m/%Y %H:%M:%S'))
        self.assertEqual(message, 'Sala: Ninguém')
        self.assertTrue(before <= written <= after)

    def test_in_english(self):
        self.addCleanup(speak, PT)
        speak(EN)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            log(t('MQTT conectado'))
            log(error_text(t('gravar {what}', what=t('as preferências')), OSError(t('o banco não gravou'))) or '')
        self.assertRegex(out.getvalue(), r'^20\d\d-\d\d-\d\d \d\d:\d\d:\d\d MQTT connected\n')
        self.assertIn(' ERROR in save the preferences: OSError: the database did not save. The App continues\n', out.getvalue())


if __name__ == '__main__':
    unittest.main()
