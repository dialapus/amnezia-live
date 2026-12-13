from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
import sites
from updates import release_info, RELEASES


class StatusTests(unittest.TestCase):
    def test_interface_choice(self):
        state = SimpleNamespace(physical=5, vpn=14)
        mapping = {'one.test': ['192.0.2.1'], 'two.test': ['192.0.2.1', '192.0.2.2'],
                   '192.0.2.2': '', '192.0.2.3': [], 'none.test': [], '192.0.2.0/24': '',
                   'bad.test': ['192.0.2.4']}

        def best(ip):
            if ip == '192.0.2.4':
                raise OSError('device unavailable')
            return {'192.0.2.1': 5, '192.0.2.2': 14, '192.0.2.3': 55}[ip]

        with patch.object(sites.routes, 'best', side_effect=best) as query:
            result = sites.route_status(mapping, sites.Link(state, '192.0.2.254'))
        self.assertEqual(query.call_count, 4)
        self.assertEqual(result['one.test'][:2], ('ok', 'Напрямую'))
        self.assertEqual(result['two.test'][:2], ('error', 'Разные маршруты'))
        self.assertIn('192.0.2.2 — Через VPN', result['two.test'][2])
        self.assertEqual(result['192.0.2.2'][1], 'Через VPN')
        self.assertEqual(result['192.0.2.3'][0], 'error')
        self.assertEqual(result['none.test'][0], 'unknown')
        self.assertEqual(result['192.0.2.0/24'][0], 'unknown')
        self.assertEqual(result['bad.test'][1], 'Ошибка проверки')

    def test_changed_registry_invalidates_status(self):
        with patch.object(sites, 'link'), patch.object(sites, 'read_sites', return_value=({}, b'')), \
                patch.object(sites.routes, 'best') as query:
            result = sites.SiteBackend().route_status({'a.test': []})
        query.assert_not_called()
        self.assertEqual(result['a.test'][0], 'unknown')

    def test_update_comparison_is_numeric_and_strict(self):
        self.assertEqual(release_info(RELEASES + '/tag/v1.10.0'), ('1.10.0', True))
        self.assertEqual(release_info(RELEASES + '/tag/v1.4.0'), ('1.4.0', False))
        self.assertEqual(release_info(RELEASES + '/tag/v1.3.0'), ('1.3.0', False))
        for url in ('https://example.com/tag/v99.0.0', RELEASES + '/tag/v4.0.0-beta',
                    RELEASES + '/tag/v2.0.0/a', RELEASES + '/tag/v2.0.0?download=1'):
            with self.assertRaises(ValueError):
                release_info(url)
