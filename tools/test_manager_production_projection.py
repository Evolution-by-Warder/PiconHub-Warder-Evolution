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

class SatUpdate(unittest.TestCase):
    def setUp(self):
        import hashlib
        import struct
        import tempfile
        import zipfile
        import zlib
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.name = "1_0_19_1_2_3_19A0000_0_0_0.png"
        self.other = self.name.replace("19_1_", "19_2_")
        self.added = self.name.replace("19_1_", "19_3_")
        self.sid = "410E"
        self.row = dict(id=self.sid, kind="sat-tv", position="41.0e", label="41 E")
        self.before = {}
        self.approved = {self.name:{}, self.added:{}}
        self.base = dict(packages=[], release_assets=dict(schema=1, selectors=[self.row], packages=[]))
        def png(size, colour):
            width, height = map(int,size.split("x"))
            def chunk(kind,data):
                return struct.pack(">I",len(data))+kind+data+struct.pack(">I",zlib.crc32(kind+data))
            pixels = (b"\0" + bytes([colour])*width)*height
            return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR",struct.pack(">IIBBBBB",width,height,8,0,0,0,0))
                    + chunk(b"IDAT",zlib.compress(pixels)) + chunk(b"IEND",b""))
        def pack(size,family,files):
            import io
            wire = io.BytesIO()
            with zipfile.ZipFile(wire,"w") as archive:
                for name,data in files.items():
                    archive.writestr(zipfile.ZipInfo(name),data)
            data = wire.getvalue()
            h = hashlib.sha256(data).hexdigest()
            (self.folder/(h+".zip")).write_bytes(data)
            return dict(selector_id=self.sid, orbital_position="41.0e", family=family,
                        resolution=size, filename=h+".zip", sha256=h, bytes=len(data))
        self.pack = pack
        self.incoming = []
        for size in exporter.SAT_SIZES:
            for values in self.approved.values():
                values[size] = {}
            for family in exporter.SAT_FAMILIES:
                original = {self.name:png(size,0),self.other:png(size,1)}
                self.before[(size,family)] = original
                old = pack(size,family,original)
                old["url"] = self.url(old,"1")
                self.base["release_assets"]["packages"].append(old)
                next_files = dict(original)
                next_files[self.added] = png(size,2)
                if (size,family)==("220x132","channel-white"):
                    next_files[self.name] = png(size,3)
                for name in self.approved:
                    self.approved[name][size][family] = hashlib.sha256(next_files[name]).hexdigest()
                self.incoming.append(pack(size,family,next_files))

    @staticmethod
    def url(p,tag):
        return ("https://github.com/Evolution-by-Warder/PiconHub-Warder-Evolution/releases/download/"
                + "picon-data-"+tag*40+"/"+p["sha256"]+".zip")

    def envelope(self):
        return dict(generated_from=dict(repository="Evolution-by-Warder/PiconHub-Warder-Evolution",
                                        ref="2"*40),
                    selector_catalog=dict(selectors=[self.row],packages=self.incoming))

    def plan(self,baseline=None):
        return exporter.release_asset_plan(self.envelope(),self.base if baseline is None else baseline,
                                          self.folder,{self.sid:self.approved})

    def test_existing_update_preserves_members_and_unique_binding_on_retry(self):
        base_copy = copy.deepcopy(self.base)
        plan = self.plan()
        by_digest = {p["sha256"]:self.url(p,"2") for p in self.incoming}
        output = exporter.release_projection(self.envelope(),self.base,plan,by_digest)
        self.assertEqual(self.base,base_copy)
        self.assertEqual(len(output["release_assets"]["packages"]),9)
        self.assertEqual([row["name"] for row in output["recent_black"]["items"]], [self.name,self.added])
        self.assertTrue(all(row["spans"][0]["url"].endswith(".zip") for row in output["recent_black"]["items"]))
        self.assertEqual(len(self.plan(output)["assets"]),0)
        self.assertEqual(exporter.release_projection(self.envelope(),output,self.plan(output),{}),output)

    def test_one_changed_variant_keeps_eight_existing_urls(self):
        import hashlib
        import zipfile
        binding = ("220x132", "channel-white")
        old = next(p for p in self.base["release_assets"]["packages"]
                   if (p["resolution"], p["family"]) == binding)
        incoming = next(p for p in self.incoming if (p["resolution"], p["family"]) == binding)
        with zipfile.ZipFile(self.folder / incoming["filename"]) as z:
            files = {self.name:z.read(self.name), self.other:z.read(self.other)}
        self.incoming = [self.pack(*binding, files)]
        del self.approved[self.added]
        plan = self.plan()
        self.assertEqual(len(plan["assets"]), 1)
        updated = self.incoming[0]
        self.assertNotEqual(updated["sha256"], old["sha256"])
        black = next(p for p in self.base["release_assets"]["packages"] if
                     (p["resolution"], p["family"]) == ("220x132", "channel-black"))
        output = exporter.release_projection(self.envelope(), self.base, plan,
                                              {updated["sha256"]:self.url(updated, "2")})
        self.assertEqual(output["recent_black"]["items"][0]["name"], self.name)
        self.assertEqual(output["recent_black"]["items"][0]["spans"][0]["url"], black["url"])
        self.assertEqual([p for p in self.base["release_assets"]["packages"] if p != old],
                         [p for p in output["release_assets"]["packages"] if p["sha256"] != updated["sha256"]])
        self.assertEqual(hashlib.sha256((self.folder / old["filename"]).read_bytes()).hexdigest(), old["sha256"])

    def test_235e_legacy_member_is_preserved_and_cannot_be_approved(self):
        import hashlib
        legacy = "4115_0_2_1019_C98_3_EB0000_1019_100D_10BC.png"
        target = "1_0_16_1E5A_C9E_3_EB0000_0_0_0.png"
        before, after, variants = {}, {}, {}
        self.sid = "235E"
        for (size, family), files in self.before.items():
            a, b = files[self.name], files[self.other]
            key = (self.sid, family, size)
            before[key] = self.pack(size, family, {legacy:a})
            after[key] = self.pack(size, family, {legacy:a, target:b})
            variants.setdefault(size, {})[family] = hashlib.sha256(b).hexdigest()
        def verify(approved):
            exporter.verify_sat_changes(self.sid, {"kind":"sat-tv","position":"23.5e"},
                                        before, after, approved, self.folder)
        verify({target:variants})
        with self.assertRaisesRegex(ValueError, "invalid approved SAT service"):
            verify({legacy:variants})
        key = (self.sid, family, size)
        for changed in ({legacy:b,target:b}, {target:b}, {legacy:a,target:b,legacy.replace("1019","101A"):a}):
            after[key] = self.pack(size, family, changed)
            with self.assertRaisesRegex(ValueError, "unapproved SAT PNG"):
                verify({target:variants})
        with self.assertRaisesRegex(ValueError, "invalid SAT PNG member"):
            exporter.sat_inventory(dict(before[key], selector_id="260E"), self.folder)

    def test_rejects_unapproved_member_removal(self):
        p = self.incoming[0]
        import zipfile
        with zipfile.ZipFile(self.folder/p["filename"]) as z:
            files = {n:z.read(n) for n in z.namelist() if n != self.other}
        self.incoming[0] = self.pack(p["resolution"],p["family"],files)
        with self.assertRaisesRegex(ValueError,"unapproved SAT PNG"):
            self.plan()

    def test_missing_variant_wrong_category_and_unverified_baseline(self):
        del self.approved[self.added]["50x30"]["channel-white"]
        with self.assertRaisesRegex(ValueError,"incomplete approved SAT styles"):
            self.plan()
        self.approved.pop(self.added)
        self.row["kind"] = "sat-radio"
        with self.assertRaisesRegex(ValueError,"incorrect service category"):
            self.plan()
        self.row["kind"] = "sat-tv"
        old = self.base["release_assets"]["packages"][0]
        (self.folder/old["filename"]).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError,"missing or oversized SAT archive"):
            self.plan()

    def test_crc_of_actual_member_and_stable_staging_name(self):
        import hashlib
        import zipfile
        package = self.incoming[0]
        old = self.base["release_assets"]["packages"][0]
        old["filename"] = package["filename"] = "existing-logical-name.zip"
        data = (self.folder/(package["sha256"]+".zip")).read_bytes()
        (self.folder/package["filename"]).write_bytes(data)
        plan = self.plan()
        self.assertIn(package["sha256"]+".zip", [a["filename"] for a in plan["assets"]])
        damaged = bytearray(data)
        damaged[damaged.index(b"IHDR") + 12] ^= 1
        package["sha256"] = hashlib.sha256(damaged).hexdigest()
        (self.folder/package["filename"]).write_bytes(damaged)
        with self.assertRaises(zipfile.BadZipFile):
            self.plan()

    def test_namespace_and_delta_approval_through_cli(self):
        import hashlib
        import json
        import subprocess
        import sys
        self.row["position"] = "23.5e"
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.plan()
        self.row["position"] = "41.0e"
        manager = dict(schema=1, generated_from=self.envelope()["generated_from"],
                       packages=[dict(selector_id="192E", family="channel-white",
                                      resolution="220x132", sha256="d"*64, bytes=42, filename="unused.zip")])
        baseline = dict(manager, release_assets=self.base["release_assets"])
        manager["packages"] = manager["packages"] + self.incoming
        ready = dict(state="READY", selector_id=self.sid, catalogue_kind="sat-tv",
                     catalogue_label=self.row["label"], orbital_position="41.0e", approved_pngs=self.approved)
        for name, value in [("base",baseline),("manager",manager),("plan",dict(selectors=[ready]))]:
            (self.folder/name).write_text(json.dumps(value))
        output = self.folder/"output"
        subprocess.run([sys.executable, exporter.__file__, "--manifest", str(self.folder/"manager"),
                        "--plan", str(self.folder/"plan"), "--packages", str(self.folder),
                        "--output", str(output), "--compatible-envelope", "--production-baseline",
                        str(self.folder/"base"), "--baseline-sha256",
                        hashlib.sha256((self.folder/"base").read_bytes()).hexdigest(),
                        "--release-assets-plan-only"], check=True, capture_output=True)
        self.assertEqual({a["sha256"] for a in json.loads(output.read_bytes())["assets"]},
                         {p["sha256"] for p in self.incoming})

    def test_raw_binding_fails_before_upload(self):
        old = self.base["release_assets"]["packages"].pop()
        self.base["packages"].append(old)
        with self.assertRaisesRegex(ValueError,"RAW selector"):
            self.plan()


class BuiltinReceiptTests(unittest.TestCase):
    def test_receipt_requires_existing_slot_and_ordered_parts(self):
        ref = "1" * 40
        base = dict(selector_id="90E", family="channel-black", resolution="220x132", sha256="2"*64)
        part = dict(index=0, bytes=7, sha256="3"*64)
        row = dict(base, base_sha256=base["sha256"], sha256="4"*64, bytes=7, ref=ref, parts=[part])
        manifest = {"packages":[base]}
        request = {"selectors":[dict(selector_id="90E",state="READY")]}
        exporter.validate_builtin_receipt([row], manifest, request, ref)
        for invalid in (dict(row,parts=[dict(part,index=1)]), dict(row,base_sha256="5"*64),
                        dict(row,selector_id="192E"), dict(row,bytes=8)):
            with self.assertRaises(ValueError):
                exporter.validate_builtin_receipt([invalid], manifest, request, ref)
        with self.assertRaises(ValueError):
            exporter.validate_builtin_receipt([row,row], manifest, request, ref)


class DttItaliaBuiltinRelease(unittest.TestCase):
    def test_exact_dtt_namespace_and_nine_variant_integrity(self):
        import hashlib
        import io
        import tempfile
        import zipfile
        from unittest.mock import patch

        names = ("1_0_19_3F5_10E1_217C_EEEE0000_0_0_0.png",
                 "1_0_19_409_10E1_217C_EEEE0272_0_0_0.png")
        sizes = exporter.SAT_SIZES
        families = exporter.SAT_FAMILIES
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            approval = {}
            previous = {}
            current = {}
            for size in sizes:
                w, h = map(int, size.split("x"))
                data = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                        + __import__("struct").pack(">II", w, h) + b"test")
                png_hash = hashlib.sha256(data).hexdigest()
                for name in names:
                    approval.setdefault(name, {}).setdefault(size, {})
                    for family in families:
                        approval[name][size][family] = png_hash
                for family in families:
                    raw = io.BytesIO()
                    with zipfile.ZipFile(raw, "w") as archive:
                        for name in names:
                            archive.writestr(name, data)
                    payload = raw.getvalue()
                    digest = hashlib.sha256(payload).hexdigest()
                    (folder / (digest + ".zip")).write_bytes(payload)
                    current[("DTT_ITALIA", family, size)] = dict(
                        filename=digest + ".zip", bytes=len(payload), sha256=digest,
                        resolution=size, selector_id="DTT_ITALIA", png_count=2)
            with self.assertRaisesRegex(ValueError, "missing or changed"):
                bad = copy.deepcopy(approval)
                bad[names[0]]["50x30"]["channel-black"] = "0"*64
                exporter.verify_sat_changes(
                    "DTT_ITALIA", dict(kind="dvb-t", position="dtt"),
                    {}, current, bad, folder)
            self.assertEqual(
                exporter.verify_sat_changes(
                    "DTT_ITALIA", dict(kind="dvb-t", position="dtt"),
                    {}, current, approval, folder), set(names))
            for namespace in ("1040000", "EEEE0123"):
                with self.subTest(namespace=namespace), self.assertRaisesRegex(ValueError, "namespace"):
                    bad_namespace = names[0].replace("EEEE0000", namespace)
                    exporter.verify_sat_changes(
                        "DTT_ITALIA", dict(kind="dvb-t", position="dtt"),
                        {}, current, {bad_namespace: approval[names[0]]}, folder)
            with self.assertRaisesRegex(ValueError, "category"):
                exporter.verify_sat_changes(
                    "DTT_UNKNOWN", dict(kind="dvb-t", position="dtt"),
                    {}, {}, approval, folder)

    def test_rejects_mismatched_selector_kind(self):
        import tempfile
        with tempfile.TemporaryDirectory() as work:
            base = {"packages": [], "parts": []}
            request = {"selectors": [dict(selector_id="DTT_ITALIA", state="READY",
                                          catalogue_kind="sat-tv", approved_pngs={},
                                          orbital_position="dtt")]}
            with self.assertRaisesRegex(ValueError, "category"):
                exporter.prepare_builtin(base, request, "a"*40, Path(work),
                                         lambda *args: None, fetch=lambda *args: b"")



    def test_prepare_builtin_dtt_italia_reuses_verified_donor(self):
        import hashlib
        import io
        import struct
        import tempfile
        import zipfile
        import zlib

        names = ("1_0_19_3F5_10E1_217C_EEEE0000_0_0_0.png",
                 "1_0_19_409_10E1_217C_EEEE0000_0_0_0.png")
        def png(width, height):
            def chunk(kind, data):
                return (struct.pack(">I", len(data)) + kind + data
                        + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff))
            return (b"\x89PNG\r\n\x1a\n"
                    + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress((b"\x00" + b"\x00\x00\x00\x00" * width) * height, 9))
                    + chunk(b"IEND", b""))

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            base, parts, sources, approval, payloads = [], [], {}, {}, {}
            for size in exporter.SAT_SIZES:
                w, h = map(int, size.split("x"))
                data = png(w, h)
                digest = hashlib.sha256(data).hexdigest()
                for name in names:
                    approval.setdefault(name, {}).setdefault(size, {})
                    for family in exporter.SAT_FAMILIES:
                        approval[name][size][family] = digest
                for family in exporter.SAT_FAMILIES:
                    key = ("DTT_ITALIA", family, size)
                    output = io.BytesIO()
                    with zipfile.ZipFile(output, "w") as archive:
                        archive.writestr("1_0_19_3F5_10E1_217C_AAAA0000_0_0_0.png", data)
                    raw = output.getvalue()
                    sha = hashlib.sha256(raw).hexdigest()
                    filename = "dtt-%s-%s.zip" % (size, family)
                    base.append(dict(selector_id=key[0], family=family,
                                     resolution=size, warder_key="dtt-italia",
                                     filename=filename, sha256=sha, bytes=len(raw),
                                     png_count=1,
                                     parts=[exporter.RAW_ROOT + filename + ".part00"]))
                    parts.append(dict(filename=filename + ".part00", sha256=sha, bytes=len(raw)))
                    payloads[exporter.RAW_ROOT + filename + ".part00"] = raw
                sources[digest] = dict(donor=["DTT_ITALIA", "channel-black", size],
                                       member="1_0_19_3F5_10E1_217C_AAAA0000_0_0_0.png")
            request = dict(selectors=[dict(selector_id="DTT_ITALIA", state="READY",
                                           catalogue_kind="dvb-t", orbital_position="dtt",
                                           approved_pngs=approval)], sources=sources)
            class Materializer:
                @staticmethod
                def write_zip(path, files):
                    with zipfile.ZipFile(path, "w") as archive:
                        for name in sorted(files):
                            archive.writestr(name, files[name][1])
                    content = path.read_bytes()
                    return len(content), hashlib.sha256(content).hexdigest()
            updates = exporter.prepare_builtin(
                dict(packages=base, parts=parts), request, "a"*40, folder,
                Materializer.write_zip,
                fetch=lambda url, length, sha: payloads[url])
            self.assertEqual(len(updates), 9)
            self.assertEqual({row["selector_id"] for row in updates}, {"DTT_ITALIA"})
            self.assertTrue(all(row["base_sha256"] in {p["sha256"] for p in base}
                                for row in updates))
            wrong_base = copy.deepcopy(base)
            wrong_base[0]["warder_key"] = "dtt-other"
            with self.assertRaisesRegex(ValueError, "incorrect requested DTT Italia"):
                exporter.prepare_builtin(
                    dict(packages=wrong_base, parts=parts), request, "a"*40, folder,
                    Materializer.write_zip,
                    fetch=lambda url, length, sha: payloads[url])
            for row in updates:
                with zipfile.ZipFile(folder / (row["sha256"] + ".zip")) as archive:
                    self.assertEqual(len(archive.namelist()), 3)
                    self.assertTrue(set(names) <= set(archive.namelist()))
                    self.assertIsNone(archive.testzip())


if __name__ == '__main__':
    unittest.main()
