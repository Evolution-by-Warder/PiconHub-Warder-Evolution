import gettext
import hashlib
import importlib.util
import io
import json
import pathlib
import sys
import tarfile
import tempfile
import unittest

PLUGIN=pathlib.Path(__file__).parents[1]
spec=importlib.util.spec_from_file_location("warder_package_builder",PLUGIN/"tools/build_ipk.py")
builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)


class PlannedMembers:
    """Expose the install plan to regression checks without producing an archive."""
    def __init__(self, rows):
        self.rows={'./'+path:(data,mode) for path,data,mode in rows}

    def getnames(self):
        return list(self.rows)

    def getmember(self, path):
        return type('Mode', (), {'mode': self.rows[path][1]})()

    def extractfile(self, path):
        return io.BytesIO(self.rows[path][0])

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class PackageTests(unittest.TestCase):
    def test_upgrade_manifest_keeps_the_version_read_by_the_running_old_gui(self):
        # Model opkg obsolete-file removal before unpack/postinst, where 0.1.7
        # crashed. Only paths absent from the new manifest can be removed.
        with tempfile.TemporaryDirectory() as folder:
            folder=pathlib.Path(folder)
            plan=builder.package_plan(source_revision='transition-test')
            with PlannedMembers(plan['entries']) as payload:
                new_names={n.removeprefix('./') for n in payload.getnames()}
                legacy='usr/lib/enigma2/python/Plugins/Extensions/ChocholousekPicons/'
                old_names=[legacy+'plugin.py',legacy+'version.txt']
                for name in old_names:
                    target=folder/name;target.parent.mkdir(parents=True,exist_ok=True)
                    target.write_text('0.1.6' if name.endswith('version.txt') else '# old')
                for name in old_names:
                    if name not in new_names:(folder/name).unlink()
                    self.assertEqual((folder/(legacy+'version.txt')).read_text(),'0.1.6')
                self.assertFalse((folder/(legacy+'plugin.py')).exists())

    def test_package_plan_is_repeatable_and_contains_complete_runtime(self):
        plan=builder.package_plan(source_revision="test-source")
        self.assertEqual(plan,builder.package_plan(source_revision="test-source"))
        with PlannedMembers(plan['controls']) as control:
            text=control.extractfile("./control").read().decode()
            self.assertIn("Package: "+builder.PACKAGE,text)
            self.assertIn("Version: "+(builder.RUNTIME/"version.txt").read_text().strip(),text)
            self.assertIn("Conflicts: enigma2-plugin-extensions-chocholousek-picons",text)
            # OpenEmbedded ships gettext.py in core, not python3-gettext.
            dependencies = next(line for line in text.splitlines() if line.startswith("Depends: ")).removeprefix("Depends: ").split(", ")
            self.assertIn("python3-core", dependencies)
            self.assertNotIn("python3-gettext", dependencies)
            self.assertEqual(control.getmember("./postinst").mode,0o755)
            self.assertEqual(control.getmember("./preinst").mode,0o755)
            self.assertIn(b"legacy-transition-needed",control.extractfile("./preinst").read())
            self.assertIn(b"WarderPiconHub/warder_migrate.py",control.extractfile("./postinst").read())
            self.assertNotIn(b"reboot",control.extractfile("./postinst").read())
        with PlannedMembers(plan['entries']) as payload:
            names=payload.getnames()
            self.assertEqual(builder.INSTALL_ROOT,"usr/lib/enigma2/python/Plugins/Extensions/WarderPiconHub")
            legacy="./usr/lib/enigma2/python/Plugins/Extensions/ChocholousekPicons/version.txt"
            self.assertEqual([n for n in names if "/Extensions/ChocholousekPicons/" in n],[legacy])
            self.assertEqual(payload.extractfile(legacy).read(),(builder.RUNTIME/"version.txt").read_bytes())
            for name in ("plugin.py","warder_gui.py","warder_engine.py","warder_update.py","warder_recent.py","warder_brand.py","warder_i18n.py","warder_migrate.py","data/translations.json","images/recent/sources.json","images/warder-emblem.png","images/selectors/sources.json","images/selectors/CANALPLUS_CZ.png","images/warder-background.png","images/preview-white.png","data/skin-menu.json","data/channel-manifest.json"):
                self.assertIn("./"+builder.INSTALL_ROOT+"/"+name,names)
            recent=[name for name in names if "/images/recent/" in name and name.endswith(".png")]
            self.assertEqual(len(recent),6)
            self.assertEqual(len([n for n in names if "/images/selectors/" in n and n.endswith(".png")]),57)
            provenance=json.loads(payload.extractfile("./"+builder.INSTALL_ROOT+"/images/selectors/sources.json").read())
            for selector in ("345W","500E","DTT_ITALIA"):
                icon=payload.extractfile("./"+builder.INSTALL_ROOT+"/images/selectors/"+selector+".png").read()
                self.assertEqual(hashlib.sha256(icon).hexdigest(),provenance["selectors"][selector]["sha256"])
            self.assertFalse(any("__pycache__" in name or name.endswith(".pyc") for name in names))
            self.assertFalse(any(name.startswith("./etc/") for name in names))
            prefix="./"+builder.INSTALL_ROOT+"/"
            source=json.loads(payload.extractfile(prefix+"build.json").read())
            self.assertEqual(source["source_revision"],"test-source")
            notes=json.loads(payload.extractfile(prefix+"data/release-notes.json").read())
            self.assertEqual(notes['version'],source['version'])
            self.assertEqual(set(notes['notes']),{'al','cs','de','el','en','es','et','fa','fr','hu','it','lt','nl','pl','pt','ro','ru','sk','tr','uk','zh'})
            self.assertTrue(all(isinstance(text,str) and text.strip() for text in notes['notes'].values()))
            catalog=json.loads(payload.extractfile(prefix+"data/channel-manifest.json").read())
            self.assertEqual(len(catalog["packages"]),507)
            translations=[name for name in names if name.endswith(".mo")]
            self.assertEqual(len(translations),9)
            for name in translations:gettext.GNUTranslations(io.BytesIO(payload.extractfile(name).read()))


if __name__=="__main__":unittest.main()
