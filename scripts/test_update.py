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


class PensionerDr(unittest.TestCase):
    """Must reproduce the IBA DR orders exactly."""
    cpi = DaFormula.cpi

    def test_aug_2026_order(self):  # IBA CIR/HR&IR/77/D/2026-27/3436 dated 03.08.2026
        r = {c['part']: c['percent'] for c in u.dr_rates(dt.date(2026, 8, 1), self.cpi)}
        self.assertEqual(r, {'Part I': 1560.43, 'Part II': 767.2, 'Part III': 493.92, 'Part IV': 343.26,
                             'Part V': 265.5, 'Part VI': 136.9, 'Part VII': 62.37, 'Part VIII': 27.83})

    def test_feb_2026_order(self):  # IBA CIR/HR&IR/76/D/2025-26/2911 dated 06.02.2026
        r = {c['part']: c['percent'] for c in u.dr_rates(dt.date(2026, 2, 1), self.cpi)}
        self.assertEqual(r, {'Part I': 1528.94, 'Part II': 750.75, 'Part III': 482.64, 'Part IV': 334.8,
                             'Part V': 258.45, 'Part VI': 132.2, 'Part VII': 59.08, 'Part VIII': 25.0})

    def test_periods(self):
        self.assertEqual(u.dr_period_start(dt.date(2027, 1, 31)), dt.date(2026, 8, 1))
        self.assertEqual(u.dr_period_start(dt.date(2027, 7, 31)), dt.date(2027, 2, 1))
        self.assertEqual(u.dr_label(dt.date(2026, 8, 1)), 'Aug 2026 – Jan 2027')


class Manual(unittest.TestCase):
    def test_merge_patch(self):
        t = {'a': {'b': 1, 'c': [1, 2]}, 'd': 4}
        self.assertEqual(u.merge_patch(t, {'_help': 'x', 'a': {'b': 2, 'c': [9]}, 'd': None}),
                         {'a': {'b': 2, 'c': [9]}})

    def test_validation_rejects_text_for_number(self):
        b = u.load(u.BUNDLE, None)
        u.validate_bundle(b)  # live bundle is valid
        b['rates']['salary']['daPercent'] = '31.33'
        with self.assertRaises(ValueError):
            u.validate_bundle(b)


class Watcher(unittest.TestCase):
    def test_feed_parse(self):
        items = u.parse_feed((FX / 'rbi_notifications.xml').read_text())
        self.assertTrue(items)
        self.assertTrue(items[0]['title'] and items[0]['link'].startswith('https://'))
        self.assertNotIn('CDATA', items[0]['title'])


class Holidays(unittest.TestCase):
    def test_matrix(self):
        label, offices, names = u.parse_holiday_month((FX / 'rbi_holidays_dec2026.html').read_text())
        self.assertEqual(label, 'December 2026')
        self.assertEqual(offices['Panaji'], [3, 19, 25])
        self.assertIn('Goa Liberation Day', names[19])
        self.assertGreaterEqual(len(offices), 30)
