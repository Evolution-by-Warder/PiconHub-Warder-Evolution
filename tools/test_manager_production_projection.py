"""Small contract checks; these inputs are not production data."""
import copy
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('exporter', Path(__file__).with_name('extend-manager-catalogue.py'))
exporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(exporter)


class PublicationGuard(unittest.TestCase):
    def setUp(self):
        src = dict(repository='Evolution-by-Warder/PiconHub-Warder-Evolution', ref='a'*40)
        baseline = dict(schema=1, generated_from=src,
                        packages=[dict(selector_id='192E', sha256='b'*64)])
        self.baseline = baseline
        self.manager = dict(baseline, selector_catalog=dict(schema=1, selectors=[
            dict(id='DTT_EU', label='New territory', kind='dvb-t', position='dtt')]),
            packages=baseline['packages']+[dict(selector_id='DTT_EU', sha256='c'*64)])

    def test_preserves_legacy_package_bytes_and_moves_metadata_only(self):
        out = exporter.production_projection(self.manager, self.baseline)
        self.assertEqual(out['packages'], self.baseline['packages'])
        self.assertEqual(out['selector_catalog']['packages'], self.manager['packages'][1:])

    def test_rejects_live_drift_and_acceptance_selector(self):
        bad = copy.deepcopy(self.manager)
        bad['packages'][0]['sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError, 'legacy delivery'):
            exporter.production_projection(bad, self.baseline)
        bad = copy.deepcopy(self.manager)
        bad['selector_catalog']['selectors'][0]['id'] = 'DTT_ACCEPT'
        bad['packages'][1]['selector_id'] = 'DTT_ACCEPT'
        with self.assertRaisesRegex(ValueError, 'fixture selectors'):
            exporter.production_projection(bad, self.baseline)

    def test_refuses_to_rebind_published_selector(self):
        prior = exporter.production_projection(self.manager, self.baseline)
        bad = copy.deepcopy(self.manager)
        bad['selector_catalog']['selectors'][0]['kind'] = 'dab'
        with self.assertRaisesRegex(ValueError, 'deleted or rebound'):
            exporter.production_projection(bad, prior)


if __name__ == '__main__':
    unittest.main()
