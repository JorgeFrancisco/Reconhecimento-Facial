"""Cada linha do log traz a data: o HA guarda mais de um dia, e só com a hora os dias se confundiam."""

import contextlib
import io
import time
import unittest

from facerec.log import log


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


if __name__ == '__main__':
    unittest.main()
