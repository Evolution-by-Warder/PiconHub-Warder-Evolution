"""Regression suite uses only small text fixtures and never composes a package."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

here=Path(__file__).resolve()
for arc in ('plugin/tools','tools','scripts/warder-simple'):
    sys.path.insert(0,str(here.parents[2]/arc))
import warder_ipk_policy as policy


class Gate(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.call('init','-q')
        self.call('config','user.email','fixture@example.test')
        self.call('config','user.name','Policy test only')
        self.write('README.md','base')
        self.base=self.commit()
        self.repo='Evolution-by-Warder/PiconHub-Warder-Evolution'
        self.runtime='plugin/src/Plugins/Extensions/WarderPiconHub/plugin.py'

    def call(self,*args):
        return subprocess.check_output(['git', '-C',str(self.root),*args],stderr=subprocess.DEVNULL).decode().strip()

    def write(self,path,text):
        p=self.root/path
        p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(text)

    def commit(self):
        self.call('add','.')
        self.call('commit','-qm','Fixture')
        return self.call('rev-parse','HEAD')

    def request(self,head,paths,product="PiconHub",central=False):
        approval=dict(base=self.base,head=head,software_sha256=policy.classify(paths,product,central)['software_sha256'])
        event=dict(sender={'id':policy.OWNER},repository={'full_name':self.repo},inputs={
            'warder_software_approval':json.dumps({product:approval} if central else approval)})
        env=dict(GITHUB_SHA=head,GITHUB_ACTIONS='true',GITHUB_REPOSITORY=self.repo,
                 GITHUB_EVENT_NAME='workflow_dispatch',GITHUB_ACTOR_ID=str(policy.OWNER))
        return event,env

    def test_every_requested_data_category_is_ineligible(self):
        paths=['.github/workflows/package.yml','AGENTS.md','docs/integration.md',
            'picons/130e/test.png','plugin/artwork/template.png','picons/image.zip',
            'reports/sat-manager/latest.json','plugin/tools/sat_source_watch.py',
            'plugin/tools/linuxsat_source_watch.py','tools/master_v9.py','tools/publish_data.py',
            'assets/picons/channels/manifest.json','plugin/src/Plugins/Extensions/WarderPiconHub/recent_black.json',
            'plugin/src/Plugins/Extensions/WarderPiconHub/images/new.png',
            'plugin/src/Plugins/Extensions/WarderPiconHub/scan_engine.py',
            'plugin/src/Plugins/Extensions/WarderPiconHub/source_watch.py',
            'plugin/src/Plugins/Extensions/WarderPiconHub/version.py']
        self.assertEqual(policy.classify(paths, 'PiconHub')['software'],[])

    def test_pure_data_refuses_even_exact_owner_input(self):
        self.write('reports/sat-manager/state.json','{}')
        head=self.commit()
        e,v=self.request(head,[])
        with self.assertRaisesRegex(ValueError,'No changed installed software'):
            policy.check_approval(e,v,self.root)

    def test_mixed_change_only_can_pass_with_exact_runtime_scope(self):
        self.write(self.runtime,'NEW = True')
        self.write('AGENTS.md','No build for data')
        head=self.commit()
        e,v=self.request(head,[self.runtime,'AGENTS.md'])
        r=policy.check_approval(e,v,self.root)
        self.assertEqual(r['software'],[self.runtime])
        self.assertEqual(r['other'],['AGENTS.md'])
        e,v=self.request(head,[])
        with self.assertRaisesRegex(ValueError,'since the scope'):
            policy.check_approval(e,v,self.root)

    def test_push_pull_requests_and_scheduled_runs_never_authorize(self):
        self.write(self.runtime,'NEW = True')
        e,v=self.request(self.commit(),[self.runtime])
        for kind in ('push','pull_request','issue_comment','schedule','workflow_run'):
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError,'owner workflow dispatch'):
                policy.check_approval(e,dict(v,GITHUB_EVENT_NAME=kind),self.root)

    def test_other_sender_or_wrong_repo_refused(self):
        self.write(self.runtime,'NEW = True')
        e,v=self.request(self.commit(),[self.runtime])
        with self.assertRaisesRegex(ValueError,'owner workflow dispatch'):
            policy.check_approval(dict(e,sender={'id':123}),v,self.root)
        with self.assertRaisesRegex(ValueError,'owner workflow dispatch'):
            policy.check_approval(dict(e,repository={'full_name':'example/test'}),v,self.root)

    def test_dirty_source_or_changed_commit_are_rejected(self):
        self.write(self.runtime,'NEW = True')
        head=self.commit()
        e,v=self.request(head,[self.runtime])
        self.write(self.runtime,'NEW = False')
        with self.assertRaisesRegex(ValueError,'Tracked source'):
            policy.check_approval(e,v,self.root)
        self.commit()
        with self.assertRaisesRegex(ValueError,'approved revision'):
            policy.check_approval(e,v,self.root)

    def test_central_scope_requires_matching_individual_product(self):
        p='products/GSU/plugin/src/GlassSysUtil/plugin.py'
        self.repo='Evolution-by-Warder/Trezor'
        self.write(p,'NEW = True')
        e,v=self.request(self.commit(),[p],product='GSU',central=True)
        self.assertEqual(policy.check_approval(e,v,self.root,'GSU')['software'],[p])
        with self.assertRaisesRegex(ValueError,'Expected exact'):
            policy.check_approval(e,v,self.root,'PiconHub')

    def test_installer_logic_is_software_not_package_version_metadata(self):
        self.assertTrue(policy.software_path('source/control/postinst','FullHDGlass'))
        self.assertFalse(policy.software_path('source/control/control','FullHDGlass'))
        self.assertTrue(policy.software_path('plugin/src/GlassSysUtil/plugin.py','GSU'))
        self.assertTrue(policy.software_path('plugin/native/speedtest.c','GSU'))

    def test_invalid_repo_has_no_fallback_to_packaging(self):
        self.repo='example/Unknown'
        e,v=self.request(self.base,[])
        with self.assertRaisesRegex(ValueError,'Not a configured'):
            policy.check_approval(e,v,self.root)


if __name__=='__main__':
    unittest.main()
