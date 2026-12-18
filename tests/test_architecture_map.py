import unittest
from tools.update_architecture import START, END, update


class ArchitectureMapTest(unittest.TestCase):
    def test_local_import_add_remove_and_preserve_surrounding_text(self):
        doc = 'introdução\n' + START + 'gerado antigo\n' + END + 'conclusão\n'
        sources = {'server': 'import json\nfrom telemetry import Item\nimport extra as e',
                   'monitoring': '', 'telemetry': '', 'extra': ''}
        result = update(doc, sources)
        self.assertIn('A -->|"importa"| B', result)
        self.assertIn('A -->|"importa"| MOD_0', result)
        self.assertIn('extra.py', result)
        self.assertNotIn('json', result)
        self.assertEqual(update(result, sources), result)
        sources['server'] = 'import json'
        self.assertEqual(update(result, sources),
                         'introdução\n' + START + END + 'conclusão\n')

    def test_rejects_invalid_markers_and_invalid_source(self):
        with self.assertRaises(ValueError):
            update(END + START, {})
        with self.assertRaises(ValueError):
            update(START + START + END, {})
        with self.assertRaises(SyntaxError):
            update(START + END, {'server': 'import ('})
