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



class ReleaseProjection(unittest.TestCase):
    def test_exact_immutable_assets_and_legacy_view(self):
        import hashlib
        import tempfile
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            data = b"existing materialized zip"
            digest = hashlib.sha256(data).hexdigest()
            base = {"packages": [], "selector_catalog": {"schema": 2, "selectors": [], "packages": [], "parts": []}}
            repo = "Evolution-by-Warder/PiconHub-Warder-Evolution"
            ref = "a"*40
            tag = "picon-data-" + ref
            expected_url = "https://github.com/" + repo + "/releases/download/" + tag + "/" + digest + ".zip"
            rows, packages = [], []
            for n in (1, 2):
                name = str(n) + ".zip"
                (folder/name).write_bytes(data)
                rows.append(dict(id="DTT_" + str(n), label="Region " + str(n), kind="dvb-t", position="dtt"))
                packages.append(dict(selector_id=rows[-1]["id"], family="channel-transparent",
                                     resolution="220x132", sha256=digest, bytes=len(data), filename=name,
                                     parts=["local-staging-part"], url="unused-staging-location"))
            envelope = dict(generated_from=dict(repository=repo, ref=ref),
                            selector_catalog=dict(selectors=rows, packages=packages))
            plan = exporter.release_asset_plan(envelope, base, folder)
            self.assertEqual(len(plan["assets"]), 1)
            self.assertEqual(plan["make_latest"], "false")
            release = dict(immutable=False, draft=False, tag_name=tag, assets=[
                dict(name=digest+".zip", id=17, state="uploaded", size=len(data),
                     digest="sha256:"+digest, browser_download_url=expected_url)])
            def api(path):
                if path.endswith("/releases/latest"):
                    return {"tag_name": "v0.1.62"}
                return release if "/releases/" in path else {"object": {"type":"commit", "sha":ref}}
            verified = []
            with self.assertRaisesRegex(ValueError, "not public and immutable"):
                exporter.verified_release_urls(plan,api,lambda *a: verified.append(a))
            self.assertEqual(verified, [])
            release["immutable"] = True
            with self.assertRaisesRegex(ValueError, "Latest"):
                exporter.verified_release_urls(plan,lambda _:{"tag_name":tag},lambda *a: verified.append(a))
            urls = exporter.verified_release_urls(plan,api,lambda *a: verified.append(a))
            self.assertEqual(verified, [(17,len(data),digest)])
            output = exporter.release_projection(envelope,base,plan,urls)
            self.assertEqual({k:v for k,v in output.items() if k != "release_assets"},base)
            self.assertEqual({p["url"] for p in output["release_assets"]["packages"]},{expected_url})
            self.assertTrue(all("parts" not in p for p in output["release_assets"]["packages"]))
            self.assertFalse(exporter.release_asset_plan(envelope,output,folder)["assets"])
            release["assets"][0]["digest"] = "sha256:" + "f"*64
            with self.assertRaisesRegex(ValueError, "metadata mismatch"):
                exporter.verified_release_urls(plan,api,lambda *a: verified.append(a))

if __name__ == '__main__':
    unittest.main()
