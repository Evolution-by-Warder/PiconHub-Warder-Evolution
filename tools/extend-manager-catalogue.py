"""Extend the existing Picon Manager delivery manifest; no publishing or IPK input.

Inputs: manager materialization ZIPs and its existing publication manifest
(prepare-picon-publication output). The manager plan carries optional
catalogue_label and catalogue_kind on READY selector rows. This step emits
the same manifest, augmented in place conceptually, not a second authority.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess
import zipfile


def extend(manifest, plan, package_dir):
    selectors = plan["selectors"]
    approved = {}
    for item in selectors:
        if "catalogue_kind" not in item and "catalogue_label" not in item:
            continue
        sid = item["selector_id"]
        kind = item["catalogue_kind"]
        label = item["catalogue_label"]
        pos = item["orbital_position"]
        if (item["state"]!="READY" or sid in approved or not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,47}",sid)
                or sid=="DAB" or not isinstance(label,str) or not 1<=len(label)<=96
                or label!=label.strip() or not label.isprintable()):
            raise ValueError("unapproved or invalid manager selector: "+sid)
        if kind in ("dab","iptv-tv","dvb-t"):
            prefix,expected = {"dab":("DAB_","dab"),"iptv-tv":("IPTVTV_","iptv-tv"),"dvb-t":("DTT_","dtt")}[kind]
            if not sid.startswith(prefix) or pos!=expected:
                raise ValueError("invalid manager transport binding: "+sid)
        elif kind not in ("sat-tv","sat-radio","provider") or not isinstance(pos,str) or not re.fullmatch(r"(?:0|[1-9][0-9]{0,2})\.[0-9][ew]",pos) or not 0<float(pos[:-1])<=180:
            raise ValueError("invalid manager orbital binding: "+sid)
        approved[sid] = dict(id=sid,kind=kind,label=label,position=pos)
    if not approved or len(approved)>512:
        raise ValueError("invalid number of approved manager selectors")
    result=dict(manifest)
    if result.get("schema")!=1 or "selector_catalog" in result or result.get("generated_from",{}).get("repository")!="Evolution-by-Warder/PiconHub-Warder-Evolution":
        raise ValueError("not a fresh Warder Manager publication manifest")
    packages=[]; seen=set()
    for original in manifest["packages"]:
        p=dict(original)
        sid=p["selector_id"]
        if sid in approved:
            row=approved[sid];position=row["position"]
            if p.get("orbital_position")!=position:
                raise ValueError("materialized package has another binding: "+sid)
            name=p["filename"]
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.zip",name):
                raise ValueError("unsafe materialized package basename")
            zip_path=package_dir/name
            if (not zip_path.is_file() or zip_path.is_symlink() or zip_path.stat().st_size!=p["bytes"]):
                raise ValueError("missing or changed materialized package: "+name)
            with zip_path.open("rb") as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=p["sha256"]:
                    raise ValueError("materialized package digest mismatch: "+name)
            if position in ("dab","iptv-tv"):
                if (p["resolution"] not in ("50x30","220x132","400x240")
                        or (position=="dab" and p["resolution"]!="220x132")
                        or not 0<p["bytes"]<=32*1024*1024):
                    raise ValueError("unsupported transport size")
                files={}
                width,height=map(int,p["resolution"].split("x"))
                with zipfile.ZipFile(zip_path) as z:
                    members=z.infolist()
                    if not 1<=len(members)<=10000 or sum(m.file_size for m in members)>128*1024*1024:
                        raise ValueError("invalid exact transport ZIP inventory")
                    for member in members:
                        n=member.filename
                        if (n in files or not re.fullmatch(r"[A-F0-9]+(?:_[A-F0-9]+){9}\.png",n)
                                or member.external_attr>>28 == 0xA or not 0<member.file_size<=2*1024*1024):
                            raise ValueError("unsafe ZIP entry: "+n)
                        service=n[:-4].split("_")
                        if int(service[1],16) != 0:
                            raise ValueError("non-playable service: "+n)
                        if position=="dab":
                            typed=service[0]=="4115" and int(service[2],16)==2 and int(service[3],16)
                        else:
                            typed=(service[0] in ("4097","5001","5002","8193")
                                   and int(service[2],16) in (1,0x11,0x16,0x19,0x1f,0x20,0x21)
                                   and any(int(x,16) for x in service[3:10]))
                        if not typed:
                            raise ValueError("foreign or unidentified transport service: "+n)
                        data=z.read(member)
                        if (len(data)<24 or data[:8]!=b"\x89PNG\r\n\x1a\n" or data[12:16]!=b"IHDR"
                                or struct.unpack(">II",data[16:24])!=(width,height)):
                            raise ValueError("bad exact transport PNG: "+n)
                        files[n]=hashlib.sha256(data).hexdigest()
                p["files"]=files
            seen.add(sid)
        packages.append(p)
    if seen!=set(approved):
        raise ValueError("approved manager selector has no package")
    result["packages"]=packages
    result["selector_catalog"]={"schema":1,"selectors":[approved[s] for s in sorted(approved)]}
    if len(json.dumps(result,ensure_ascii=False).encode("utf-8"))>4*1024*1024:
        raise ValueError("manifest exceeds common receiver limit")
    return result


def compatible_envelope(document):
    """Project one export to one legacy-compatible response, without copying assets."""
    catalogue = document["selector_catalog"]
    if catalogue["schema"] != 1:
        raise ValueError("not a flat Manager export")
    dynamic_ids = {row["id"] for row in catalogue["selectors"]}
    legacy, dynamic = [], []
    for package in document["packages"]:
        (dynamic if package["selector_id"] in dynamic_ids else legacy).append(package)
    if not legacy or not dynamic:
        raise ValueError("compatible manifest requires both legacy and dynamic packages")
    legacy_names = {url.rsplit("/", 1)[-1] for p in legacy for url in p.get("parts", [])}
    dynamic_names = {url.rsplit("/", 1)[-1] for p in dynamic for url in p.get("parts", [])}
    result = dict(document, packages=legacy)
    extra_parts = []
    if document.get("delivery") == "raw-github-parts":
        original_parts = document["parts"]
        names = {p["filename"] for p in original_parts}
        if len(names) != len(original_parts) or names != legacy_names | dynamic_names:
            raise ValueError("inconsistent part inventory")
        result["parts"] = [p for p in original_parts if p["filename"] in legacy_names]
        extra_parts = [p for p in original_parts if p["filename"] not in legacy_names]
    result["selector_catalog"] = dict(schema=2, selectors=catalogue["selectors"],
                                      packages=dynamic, parts=extra_parts)
    return result


def production_projection(document, baseline):
    """Prepare an additive release on the old URL; do not write to that URL."""
    envelope = compatible_envelope(document)
    key = "selector_catalog"
    def legacy(view):
        return {k:v for k,v in view.items() if k not in (key, "generated_from", "release_assets")}
    if legacy(envelope) != legacy(baseline):
        raise ValueError("legacy delivery differs from the pinned live catalogue")
    provenance = envelope["generated_from"]
    if (provenance.get("repository") != "Evolution-by-Warder/PiconHub-Warder-Evolution"
            or not re.fullmatch(r"[a-f0-9]{40}", str(provenance.get("ref", "")))):
        raise ValueError("production requires the full Manager source commit")
    rows = envelope[key]["selectors"]
    if any(re.search(r"(?:^|[_-])(?:ACCEPT|TEST|FIXTURE)(?:$|[_-])", row["id"])
           or re.search(r"\baccept(?:ance)?\b|\bfixture\b", row["label"], re.I)
           for row in rows):
        raise ValueError("acceptance or fixture selectors are not production data")
    if key in baseline:
        old = baseline[key]
        if old.get("schema") != 2:
            raise ValueError("live extension is not the compatible envelope")
        by_id = {row["id"]: row for row in rows}
        if any(by_id.get(row["id"], {}).get("position") != row["position"]
               or by_id[row["id"]]["kind"] != row["kind"] for row in old["selectors"]):
            raise ValueError("published selector deleted or rebound")
    return envelope


SAT_SIZES = ("50x30", "220x132", "400x240")
SAT_FAMILIES = ("channel-transparent", "channel-white", "channel-black")
SAT_PNG = re.compile(r"1_0_[0-9A-F]+(?:_[0-9A-F]+){7}\.png")


def sat_inventory(package, package_dir):
    """Read the actual pinned ZIP; a member list or a ZIP checksum alone is insufficient."""
    digest = package["sha256"]
    name = package["filename"]
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or not re.fullmatch(r"[A-Za-z0-9_.-]+[.]zip", name):
        raise ValueError("invalid SAT archive identity")
    path = package_dir / (digest + ".zip")
    if not path.exists():
        path = package_dir / name
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != package["bytes"]
            or not 0 < package["bytes"] <= 20 * 1024 * 1024):
        raise ValueError("missing or oversized SAT archive: " + name)
    width, height = map(int, package["resolution"].split("x"))
    files = {}
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("SAT archive SHA mismatch: " + name)
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            members = archive.infolist()
            if (not 0 < len(members) <= 10000
                    or sum(m.file_size for m in members) > 128 * 1024 * 1024):
                raise ValueError("invalid SAT archive inventory")
            for m in members:
                if (not SAT_PNG.fullmatch(m.filename) or m.filename in files
                        or m.external_attr >> 28 == 0xA or not 0 < m.file_size <= 2 * 1024 * 1024):
                    raise ValueError("invalid SAT PNG member: " + m.filename)
                data = archive.read(m)  # checks the member CRC
                if (data[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
                        or data[16:24] != struct.pack(">II", width, height)):
                    raise ValueError("invalid SAT PNG dimensions: " + m.filename)
                files[m.filename] = hashlib.sha256(data).hexdigest()
    if "png_count" in package and package["png_count"] != len(files):
        raise ValueError("incorrect SAT PNG count")
    return files


def verify_sat_changes(sid, selector, before, after, approval, package_dir):
    """Prove nine final bindings per approved service and byte preservation for all others."""
    if not isinstance(approval, dict) or not approval:
        raise ValueError("missing approved SAT PNG digests for " + sid)
    position = selector["position"]
    tenths = int(position[:-1].replace(".", ""))
    orbit = tenths if position.endswith("e") else 3600 - tenths
    for name, variants in approval.items():
        if not SAT_PNG.fullmatch(name) or not isinstance(variants, dict):
            raise ValueError("invalid approved SAT service")
        parts = name[:-4].split("_")
        radio = int(parts[2], 16) in (2, 10)
        if int(parts[6], 16) >> 16 != orbit:
            raise ValueError("service namespace does not match the satellite position: " + name)
        if (radio != (selector["kind"] == "sat-radio") or int(parts[3], 16) == 0
                or (not radio and int(parts[2], 16) not in (1, 17, 22, 25, 31, 32, 33))
                or set(variants) != set(SAT_SIZES)):
            raise ValueError("incorrect service category or incomplete SAT sizes: " + name)
        for styles in variants.values():
            if (not isinstance(styles, dict) or set(styles) != set(SAT_FAMILIES)
                    or any(not isinstance(h, str) or not re.fullmatch(r"[a-f0-9]{64}", h)
                           for h in styles.values())):
                raise ValueError("incomplete approved SAT styles: " + name)
    for size in SAT_SIZES:
        for family in SAT_FAMILIES:
            key = (sid, family, size)
            previous = before.get(key)
            current = after.get(key, previous)
            if current is None:
                raise ValueError("incomplete final SAT matrix: " + sid)
            inventory = sat_inventory(current, package_dir)
            for name, variants in approval.items():
                if inventory.get(name) != variants[size][family]:
                    raise ValueError("approved SAT PNG missing or changed: " + name)
            if previous is not None and previous["sha256"] == current["sha256"]:
                continue
            old = sat_inventory(previous, package_dir) if previous is not None else {}
            if old == inventory:
                raise ValueError("unchanged SAT PNG set was repackaged: " + sid)
            if {n:h for n,h in old.items() if n not in approval} != {
                    n:h for n,h in inventory.items() if n not in approval}:
                raise ValueError("unapproved SAT PNG addition, replacement or removal")


def release_asset_plan(envelope, baseline, package_dir, approvals=None):
    """Plan new immutable assets only. Never emit receiver-facing URLs here."""
    extension = "selector_catalog"
    old = {}
    prior = baseline.get("release_assets", {}).get("packages", [])
    raw = baseline["packages"] + baseline.get(extension, {}).get("packages", [])
    keys = {_key(p):p for p in raw + prior}
    reuse = {(p["bytes"], p["sha256"]) for p in prior}
    raw_content = {(p["bytes"], p["sha256"]) for p in raw}
    for p in raw + prior:
        old.setdefault(p["filename"], set()).add((p["bytes"], p["sha256"]))
    if len(keys) != len(raw) + len(prior):
        raise ValueError("duplicate published package binding")
    raw_ids = {p["selector_id"] for p in raw}
    prior_keys = {_key(p):p for p in prior}
    incoming = envelope[extension]["packages"]
    after = {_key(p):p for p in incoming}
    if len(after) != len(incoming):
        raise ValueError("duplicate incoming package binding")
    selectors = {r["id"]:r for r in envelope[extension]["selectors"]}
    approvals = {} if approvals is None else approvals
    for sid, approved in approvals.items():
        if sid not in selectors or selectors[sid]["kind"] not in ("sat-tv", "sat-radio"):
            raise ValueError("approval has no matching SAT selector")
        if sid in raw_ids:
            raise ValueError("installed receivers cannot bind a Release URL to this RAW selector: " + sid)
        verify_sat_changes(sid, selectors[sid], prior_keys, after, approved, package_dir)
    provenance = envelope["generated_from"]
    ref = provenance["ref"]  # validated by production_projection
    repo = provenance["repository"]
    jobs, filenames = {}, {}
    bindings = []
    for package in envelope[extension]["packages"]:
        name = package["filename"]
        content = (package["bytes"], package["sha256"])
        key = _key(package)
        approved_update = key in prior_keys and package["selector_id"] in approvals
        if name in old and content not in old[name] and not approved_update:
            raise ValueError("published ZIP name cannot change content: " + name)
        previous = keys.get(_key(package))
        if previous is not None:
            clean = lambda p: {k:v for k,v in p.items() if k not in ("url", "parts")}
            if clean(previous) == clean(package):
                continue
            if not approved_update:
                raise ValueError("published package cannot change without a verified SAT delta: " + name)
        sid = package["selector_id"]
        if sid in raw_ids and selectors[sid]["kind"] in ("sat-tv", "sat-radio"):
            raise ValueError("installed receivers reject a Release overlay for RAW selector: " + sid)
        if selectors[sid]["kind"] in ("sat-tv", "sat-radio"):
            if (sid not in approvals or package.get("orbital_position") != selectors[sid]["position"]
                    or package["family"] not in SAT_FAMILIES
                    or package["resolution"] not in SAT_SIZES):
                raise ValueError("missing approval or unsupported SAT package binding: " + name)
        if content in raw_content:
            raise ValueError("reuse the existing RAW ZIP instead of duplicating it: " + name)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*[.]zip", name):
            raise ValueError("invalid Release ZIP name")
        digest, size = package["sha256"], package["bytes"]
        source = package_dir / name
        if (not re.fullmatch(r"[0-9a-f]{64}", digest) or type(size) is not int
                or not 0 < size <= 20 * 1024 * 1024 or source.is_symlink() or not source.is_file()
                or source.stat().st_size != size):
            raise ValueError("unverified Release ZIP: " + name)
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("changed Release ZIP: " + name)
        if filenames.setdefault(name, digest) != digest:
            raise ValueError("ambiguous Release ZIP: " + name)
        bindings.append(package)
        if content not in reuse:
            jobs.setdefault(digest, dict(filename=digest + ".zip", source=name,
                                         bytes=size, sha256=digest))
    # No release is necessary for an empty list. This is a staging plan,
    # not a catalogue and not a production input for existing clients.
    return dict(repository=repo, source_commit=ref, release_tag="picon-data-"+ref, make_latest="false",
                assets=[jobs[digest] for digest in sorted(jobs)], packages=bindings)


def _key(package):
    return tuple(package[k] for k in ("selector_id", "family", "resolution"))


def verified_release_urls(plan, read_json=None, verify_download=None):
    """Fail closed until the existing manager's Release is public and immutable."""
    root = "repos/Evolution-by-Warder/PiconHub-Warder-Evolution"
    prefix = "https://github.com/" + root.removeprefix("repos/") + "/releases/download/"
    if not plan["assets"]:
        return {}
    if read_json is None:
        read_json = lambda path: json.loads(subprocess.check_output(["gh", "api", path]))
    if verify_download is None:
        def verify_download(asset_id, expected_size, expected_digest):
            cmd = ["gh", "api", f"{root}/releases/assets/{asset_id}", "-H", "Accept: application/octet-stream"]
            with subprocess.Popen(cmd, stdout=subprocess.PIPE) as proc:
                digest, count = hashlib.sha256(), 0
                for chunk in iter(lambda: proc.stdout.read(128 * 1024), b""):
                    count += len(chunk)
                    if count > expected_size:
                        proc.kill()
                        raise ValueError("Release asset exceeds expected size")
                    digest.update(chunk)
                if proc.wait() or (count, digest.hexdigest()) != (expected_size, expected_digest):
                    raise ValueError("downloaded Release asset integrity mismatch")
    tag = plan["release_tag"]
    latest = read_json(root + "/releases/latest")
    if not re.fullmatch(r"v[0-9]+[.][0-9]+[.][0-9]+", str(latest.get("tag_name", ""))):
        raise ValueError("Latest no longer points at a PiconHub software release")
    release = read_json(root + "/releases/tags/" + tag)
    if release.get("immutable") is not True or release.get("draft") is not False or release.get("tag_name") != tag:
        raise ValueError("picon data Release is not public and immutable")
    ref = read_json(root + "/git/ref/tags/" + tag)["object"]
    # Accommodate lightweight and explicitly resolved annotated tags.
    if ref["type"] == "tag":
        ref = read_json(root + "/git/tags/" + ref["sha"])["object"]
    if (ref.get("type"), ref.get("sha")) != ("commit", plan["source_commit"]):
        raise ValueError("picon data Release has another source commit")
    by_name = {}
    for asset in release["assets"]:
        if asset["name"] in by_name:
            raise ValueError("ambiguous Release asset")
        by_name[asset["name"]] = asset
    result = {}
    for job in plan["assets"]:
        asset = by_name.get(job["filename"], {})
        url = prefix + tag + "/" + job["filename"]
        if (asset.get("size"), asset.get("digest"), asset.get("browser_download_url"), asset.get("state")) != (
                job["bytes"], "sha256:" + job["sha256"], url, "uploaded"):
            raise ValueError("Release asset metadata mismatch")
        if type(asset.get("id")) is not int or asset["id"] <= 0:
            raise ValueError("invalid Release asset identity")
        verify_download(asset["id"], job["bytes"], job["sha256"])
        result[job["sha256"]] = url
    return result


def release_projection(envelope, baseline, plan, urls):
    """Keep the original catalogue shape for clients without Release support."""
    result = dict(baseline)
    old = baseline.get("release_assets", {"schema": 1, "selectors": [], "packages": []})
    if old["schema"] != 1:
        raise ValueError("unsupported prior Release extension")
    selectors = {r["id"]: r for r in old["selectors"]}
    candidate = {r["id"]: r for r in envelope["selector_catalog"]["selectors"]}
    packages = {_key(p):p for p in old["packages"]}
    known = {(p["bytes"], p["sha256"]): p["url"] for p in packages.values()}
    for package in plan["packages"]:
        name = package["selector_id"]
        row = candidate[name]
        if selectors.setdefault(name, row) != row:
            raise ValueError("published Release selector cannot change")
        content = (package["bytes"], package["sha256"])
        url = known.get(content) or urls[package["sha256"]]
        packages[_key(package)] = dict({k:v for k,v in package.items() if k != "parts"}, url=url)
    if packages:
        result["release_assets"] = dict(schema=1, selectors=list(selectors.values()), packages=list(packages.values()))
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("manifest","plan","packages","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--compatible-envelope", action="store_true",
                        help="keep dynamic packages inside the extension for older receivers")
    parser.add_argument("--production-baseline", type=Path,
                        help="read-only exact live manifest used to guard an additive rollout")
    parser.add_argument("--baseline-sha256")
    parser.add_argument("--release-assets-plan-only", action="store_true",
                        help="emit verified upload jobs instead of a client catalogue")
    parser.add_argument("--verified-release-catalogue", action="store_true",
                        help="read and verify the immutable Release before projecting URLs")
    a=parser.parse_args()
    if bool(a.production_baseline) != bool(a.baseline_sha256):
        parser.error("production baseline and SHA-256 must be supplied together")
    if a.production_baseline and not a.compatible_envelope:
        parser.error("production requires the legacy-compatible envelope")
    if a.release_assets_plan_only and a.verified_release_catalogue:
        parser.error("choose either staging or verified projection")
    if (a.release_assets_plan_only or a.verified_release_catalogue) and not a.production_baseline:
        parser.error("Release staging requires a pinned production baseline")
    manager_plan = json.loads(a.plan.read_bytes())
    result=extend(json.loads(a.manifest.read_bytes()),manager_plan,a.packages)
    if a.production_baseline:
        raw = a.production_baseline.read_bytes()
        if hashlib.sha256(raw).hexdigest() != a.baseline_sha256:
            raise ValueError("live baseline SHA-256 mismatch")
        baseline = json.loads(raw)
        result = production_projection(result, baseline)
        if a.release_assets_plan_only or a.verified_release_catalogue:
            approvals = {s["selector_id"]:s["approved_pngs"] for s in manager_plan["selectors"]
                         if "approved_pngs" in s and s["state"] == "READY"}
            plan = release_asset_plan(result, baseline, a.packages, approvals)
            result = (plan if a.release_assets_plan_only else
                      release_projection(result, baseline, plan, verified_release_urls(plan)))
        else:
            old_dynamic = baseline.get("selector_catalog", {}).get("packages", [])
            if "release_assets" in baseline or result["selector_catalog"]["packages"] != old_dynamic:
                raise ValueError("use verified Release projection for new production picon data")
    elif a.compatible_envelope:
        result = compatible_envelope(result)
    encoded = (json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))+"\n").encode()
    if len(encoded)>4*1024*1024:
        raise ValueError("manifest exceeds common receiver limit")
    with a.output.open("x", encoding="utf-8") as file:
        file.write(encoded.decode("utf-8"))


if __name__=="__main__":
    main()
