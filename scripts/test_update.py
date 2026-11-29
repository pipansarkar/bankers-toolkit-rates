"""Parser and formula tests on saved copies of the real source pages.
Run: python3 -m unittest discover scripts"""
import datetime as dt
import pathlib
import sys
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).parent))
import update as u  # noqa: E402

FX = pathlib.Path(__file__).parent / 'fixtures'


class Parsers(unittest.TestCase):
    def test_cpi(self):
        cpi = u.parse_cpi((FX / 'labourbureau.html').read_text())
        self.assertEqual(cpi, {'2026-08': 154.4, '2026-09': 155.5})

    def test_gold(self):
        g = u.parse_gold_pm((FX / 'ibja.html').read_text())
        self.assertEqual(g['2026-11-27'], 115690)
        self.assertEqual(g['2026-11-23'], 114450)

    def test_nsi_single_rate(self):
        end, rates = u.parse_nsi((FX / 'nsi178.html').read_text())
        self.assertEqual((end, rates), (dt.date(2026, 12, 31), [7.1]))

    def test_nsi_time_deposit(self):
        end, rates = u.parse_nsi((FX / 'nsi185.html').read_text())
        self.assertEqual((end, rates), (dt.date(2026, 12, 31), [6.9, 7.0, 7.1, 7.5]))


class DaFormula(unittest.TestCase):
    cpi = {'2025-10': 147.7, '2025-11': 148.2, '2025-12': 148.2, '2026-01': 148.6, '2026-02': 148.5,
           '2026-03': 149.1, '2026-04': 149.9, '2026-05': 150.8, '2026-06': 151.9, '2026-07': 153.2,
           '2026-08': 154.4, '2026-09': 155.5}

    def test_matches_published_circulars(self):
        expected = {dt.date(2026, 2, 1): 25.00, dt.date(2026, 5, 1): 25.70,
                    dt.date(2026, 8, 1): 27.83, dt.date(2026, 11, 1): 31.33}
        for q, da in expected.items():
            self.assertEqual(u.da_for(q, self.cpi)[1], da, q)

    def test_quarter_logic(self):
        self.assertEqual(u.quarter_start(dt.date(2027, 1, 15)), dt.date(2026, 11, 1))
        self.assertEqual(u.quarter_start(dt.date(2026, 4, 30)), dt.date(2026, 2, 1))
        self.assertEqual(u.cpi_months_for(dt.date(2027, 2, 1)), ['2026-10', '2026-11', '2026-12'])
        self.assertEqual(u.period_label(dt.date(2026, 11, 1)), 'Nov 2026 – Jan 2027')

    def test_incomplete_quarter(self):
        self.assertIsNone(u.da_for(dt.date(2027, 2, 1), self.cpi))


if __name__ == '__main__':
    unittest.main()
