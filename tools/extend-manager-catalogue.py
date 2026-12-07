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
    for field in ("builtin_release_updates", "recent_black"):
        if field in baseline:
            envelope[field] = baseline[field]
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


LEGACY_235E_PNG = re.compile(r"4115_0_2_(?:[0-9A-F]+_){3}EB0000(?:_[0-9A-F]+){3}\.png")


def sat_inventory(package, package_dir, max_bytes=20*1024*1024):
    """Read the actual pinned ZIP; a member list or a ZIP checksum alone is insufficient."""
    digest = package["sha256"]
    name = package["filename"]
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or not re.fullmatch(r"[A-Za-z0-9_.-]+[.]zip", name):
        raise ValueError("invalid SAT archive identity")
    path = package_dir / (digest + ".zip")
    if not path.exists():
        path = package_dir / name
    if (path.is_symlink() or not path.is_file() or path.stat().st_size != package["bytes"]
            or not 0 < package["bytes"] <= max_bytes):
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
                legacy = package.get("selector_id") == "235E" and LEGACY_235E_PNG.fullmatch(m.filename)
                if ((not SAT_PNG.fullmatch(m.filename) and not legacy) or m.filename in files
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


def verify_sat_changes(sid, selector, before, after, approval, package_dir, max_bytes=20*1024*1024):
    """Prove nine final bindings per approved service and byte preservation for all others."""
    if not isinstance(approval, dict) or not approval:
        raise ValueError("missing approved SAT PNG digests for " + sid)
    position = selector["position"]
    terrestrial = sid == "DTT_ITALIA" and selector["kind"] == "dvb-t" and position == "dtt"
    if selector["kind"] not in ("sat-tv", "sat-radio") and not terrestrial:
        raise ValueError("invalid built-in service category")
    if not terrestrial:
        tenths = int(position[:-1].replace(".", ""))
        orbit = tenths if position.endswith("e") else 3600 - tenths
    for name, variants in approval.items():
        if not SAT_PNG.fullmatch(name) or not isinstance(variants, dict):
            raise ValueError("invalid approved SAT service")
        parts = name[:-4].split("_")
        radio = int(parts[2], 16) in (2, 10)
        if terrestrial:
            if int(parts[6], 16) not in (0xEEEE0000, 0xEEEE0272):
                raise ValueError("service namespace does not match DTT Italia: " + name)
        elif int(parts[6], 16) >> 16 != orbit:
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
    changed = set()
    for size in SAT_SIZES:
        for family in SAT_FAMILIES:
            key = (sid, family, size)
            previous = before.get(key)
            current = after.get(key, previous)
            if current is None:
                raise ValueError("incomplete final SAT matrix: " + sid)
            inventory = sat_inventory(current, package_dir, max_bytes)
            for name, variants in approval.items():
                if inventory.get(name) != variants[size][family]:
                    raise ValueError("approved SAT PNG missing or changed: " + name)
            if previous is not None and previous["sha256"] == current["sha256"]:
                continue
            old = sat_inventory(previous, package_dir, max_bytes) if previous is not None else {}
            if old == inventory:
                raise ValueError("unchanged SAT PNG set was repackaged: " + sid)
            if {n:h for n,h in old.items() if n not in approval} != {
                    n:h for n,h in inventory.items() if n not in approval}:
                raise ValueError("unapproved SAT PNG addition, replacement or removal")
            changed.update(n for n in approval if old.get(n) != inventory[n])
    return changed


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
    recent = {}
    for sid, approved in approvals.items():
        if sid not in selectors or selectors[sid]["kind"] not in ("sat-tv", "sat-radio"):
            raise ValueError("approval has no matching SAT selector")
        if sid in raw_ids:
            raise ValueError("installed receivers cannot bind a Release URL to this RAW selector: " + sid)
        changed = verify_sat_changes(sid, selectors[sid], prior_keys, after, approved, package_dir)
        key = (sid, "channel-black", "220x132")
        for name in sorted(changed):
            recent.setdefault(name, (after.get(key) or prior_keys[key], approved[name]["220x132"]["channel-black"]))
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
    plan = dict(repository=repo, source_commit=ref, release_tag="picon-data-"+ref, make_latest="false",
                assets=[jobs[digest] for digest in sorted(jobs)], packages=bindings)
    if recent:
        known_urls = {p["sha256"]:p["url"] for p in prior}
        plan["recent_black"] = []
        for name in sorted(recent)[:6]:
            package, digest = recent[name]
            asset = package["sha256"]
            path = package_dir / (asset + ".zip")
            if not path.exists():
                path = package_dir / package["filename"]
            url = known_urls.get(asset) or RELEASE_ROOT + ref + "/" + asset + ".zip"
            plan["recent_black"].append(black_locator(path,name,[(url,package["bytes"])],digest))
    return plan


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
    if (release.get("immutable") is not True or release.get("draft") is not False
            or release.get("prerelease") or release.get("tag_name") != tag):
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
    recent = plan.get("recent_black", [])
    verified = {p["url"] for p in packages.values()}
    if any(part["url"] not in verified for row in recent for part in row["spans"]):
        raise ValueError("unverified recent BLACK Release asset")
    return project_recent(result,recent)


# Built-in selectors keep the RAW manifest as the fallback for older receivers.
HUB = "Evolution-by-Warder/PiconHub-Warder-Evolution"
SKIN = "Evolution-by-Warder/FullHDGlass-Warder-Evolution"
RAW_ROOT = "https://raw.githubusercontent.com/" + SKIN + "/main/assets/warder/downloads/picons/channels/"
RELEASE_ROOT = "https://github.com/" + HUB + "/releases/download/picon-data-"
PART_BYTES = 16 * 1024 * 1024
MAX_BUILTIN_BYTES = 128 * 1024 * 1024


def builtin_part_name(digest, index):
    return "%s.zip.part%02d" % (digest, index)


def black_locator(path, name, chunks, digest):
    """Derive a small locator for the exact existing BLACK ZIP member, never render a new PNG."""
    with path.open("rb") as stream, zipfile.ZipFile(stream) as archive:
        info = archive.getinfo(name)
        if (info.flag_bits & 1 or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                or not 0 < info.file_size <= 512*1024 or not 0 < info.compress_size <= 544*1024):
            raise ValueError("unsupported recent BLACK PNG")
        data = archive.read(info)
        if (hashlib.sha256(data).hexdigest() != digest
                or data[:24] != struct.pack(">8sI4sII", b"\x89PNG\r\n\x1a\n", 13, b"IHDR", 220, 132)):
            raise ValueError("incorrect recent BLACK PNG")
        stream.seek(info.header_offset)
        local = stream.read(30)
        if local[:4] != b"PK\x03\x04":
            raise ValueError("invalid BLACK ZIP local header")
        start = info.header_offset + 30 + sum(struct.unpack_from("<HH", local, 26))
    end = start + info.compress_size
    offset = 0
    spans = []
    for url, size in chunks:
        lo, hi = max(start, offset), min(end, offset + size)
        if lo < hi:
            spans.append(dict(url=url, start=lo-offset, length=hi-lo, total=size))
        offset += size
    if offset != path.stat().st_size or not 1 <= len(spans) <= 2 or sum(p["length"] for p in spans) != info.compress_size:
        raise ValueError("incorrect recent BLACK ZIP layout")
    return dict(name=name, sha256=digest, bytes=len(data), method=info.compress_type, spans=spans)


def project_recent(document, changes):
    if not changes:
        return document
    prior = document.get("recent_black", {})
    if prior and prior.get("schema") != 1:
        raise ValueError("unknown recent BLACK projection")
    items = {}
    for row in changes + prior.get("items", []):
        items.setdefault(row["name"], row)
    return dict(document, recent_black=dict(schema=1, items=list(items.values())[:6]))


def builtin_black_chunks(base, package, update):
    if update:
        return [(RELEASE_ROOT+update["ref"]+"/"+builtin_part_name(update["sha256"], i), part["bytes"])
                for i, part in enumerate(update["parts"])]
    sizes = {p["filename"]: p["bytes"] for p in base["parts"]}
    return [(url, sizes[url.rsplit("/", 1)[-1]]) for url in package["parts"]]


def validate_builtin_recent(recent, baseline, request, updates):
    base = {_key(p):p for p in baseline["packages"]}
    effective = {_key(p):p for p in baseline.get("builtin_release_updates",{}).get("packages",[]) + updates}
    approved = {}
    for selector in request["selectors"]:
        key = (selector["selector_id"], "channel-black", "220x132")
        for name, variants in selector["approved_pngs"].items():
            approved.setdefault(name, []).append((variants["220x132"]["channel-black"], key))
    if not isinstance(recent,list) or len(recent)>6 or len({r["name"] for r in recent}) != len(recent):
        raise ValueError("invalid built-in recent BLACK receipt")
    for row in recent:
        spans = row["spans"]
        allowed = [builtin_black_chunks(baseline,base[key],effective.get(key))
                   for digest,key in approved.get(row["name"],[]) if digest == row["sha256"]]
        if (row["method"] not in (0,8) or not 33 <= row["bytes"] <= 512*1024
                or not 1 <= len(spans) <= 2 or sum(p["length"] for p in spans) > 544*1024
                or any(not 0 <= p["start"] < p["start"]+p["length"] <= p["total"] for p in spans)
                or not any(any(parts[i:i+len(spans)] == [(p["url"],p["total"]) for p in spans]
                               for i in range(len(parts))) for parts in allowed)):
            raise ValueError("recent BLACK receipt differs from approved production packages")


def retrieve(url, size, digest):
    """Public unauthenticated HTTPS only. Validate before using the bytes."""
    from urllib.request import build_opener, HTTPRedirectHandler
    class Redirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if (not url.startswith(RELEASE_ROOT) or req.full_url != url
                    or not re.fullmatch(r"https://release-assets\.githubusercontent\.com/"
                                        r"github-production-release-asset/1360985451/[0-9a-f-]{36}\?[^#\s]+",newurl)
                    or not re.search(r"[?&]sig=[^&]+",newurl)):
                raise ValueError("untrusted data redirect")
            return super().redirect_request(req,fp,code,msg,headers,newurl)
    if type(size) is not int or not 0 < size <= 20*1024*1024:
        raise ValueError("invalid input size")
    with build_opener(Redirect()).open(url, timeout=60) as response:
        data = response.read(size+1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("source size or SHA mismatch")
    return data


def split_builtin(path, digest, folder):
    parts=[]
    with path.open("rb") as stream:
        while data:=stream.read(PART_BYTES):
            i=len(parts)
            (folder/builtin_part_name(digest,i)).write_bytes(data)
            parts.append(dict(index=i,bytes=len(data),sha256=hashlib.sha256(data).hexdigest()))
    return parts


def probe_builtin(baseline, request, ref, folder):
    """Upload existing approved bytes only to a private draft; never project this receipt."""
    if request["operation"]!="draft" or request.get("selectors"):
        raise ValueError("transport probe is draft-only")
    key=tuple(request["probe_package"])
    p=next(p for p in baseline["packages"] if _key(p)==key)
    if (not 20*1024*1024<p["bytes"]<=MAX_BUILTIN_BYTES or not re.fullmatch("[0-9a-f]{64}",p["sha256"])
            or p["sha256"] != request["archive_sha256"]):
        raise ValueError("probe requires a multipart-sized pinned ZIP")
    folder.mkdir(parents=True,exist_ok=True)
    metadata={part["filename"]:part for part in baseline["parts"]}
    path=folder/(p["sha256"]+".zip")
    with path.open("wb") as stream:
        for i,url in enumerate(p["parts"]):
            name=p["filename"]+".part%02d"%i
            if url!=RAW_ROOT+name:
                raise ValueError("incorrect RAW probe part")
            part=metadata[name]
            stream.write(retrieve(url,part["bytes"],part["sha256"]))
    if path.stat().st_size!=p["bytes"] or hashlib.sha256(path.read_bytes()).hexdigest()!=p["sha256"]:
        raise ValueError("incorrect RAW probe ZIP")
    with zipfile.ZipFile(path) as z:
        if z.testzip() is not None:raise ValueError("incorrect probe CRC")
    return [dict(selector_id=key[0],family=key[1],resolution=key[2],base_sha256=p["sha256"],
                 sha256=p["sha256"],bytes=p["bytes"],ref=ref,parts=split_builtin(path,p["sha256"],folder))]


def prepare_builtin(baseline, request, ref, folder, materialize, fetch=retrieve, recent=None):
    """Apply approved PNG deltas to verified, effective packages. Return receipt rows."""
    if not re.fullmatch("[0-9a-f]{40}",ref):
        raise ValueError("full data commit required")
    base = {_key(p):p for p in baseline["packages"]}
    rawparts = {p["filename"]:p for p in baseline["parts"]}
    overrides = {_key(p):p for p in baseline.get("builtin_release_updates",{}).get("packages",[])}
    folder.mkdir(parents=True,exist_ok=True)
    def archive(p, update):
        digest = (update or p)["sha256"]
        path = folder / (digest+".zip")
        if not re.fullmatch("[0-9a-f]{64}",digest):
            raise ValueError("invalid archive digest")
        if not path.exists():
            if update:
                chunks = [(RELEASE_ROOT+update["ref"]+"/"+builtin_part_name(digest,i), part)
                          for i,part in enumerate(update["parts"])]
            else:
                chunks = []
                for i,url in enumerate(p["parts"]):
                    filename = p["filename"]+".part%02d"%i
                    if url != RAW_ROOT+filename:
                        raise ValueError("untrusted baseline part")
                    chunks.append((url,rawparts[filename]))
            size = (update or p)["bytes"]
            if not 0 < size <= MAX_BUILTIN_BYTES or sum(part["bytes"] for _,part in chunks)!=size:
                raise ValueError("invalid baseline size")
            with path.open("xb") as stream:
                for url,part in chunks:
                    stream.write(fetch(url,part["bytes"],part["sha256"]))
        with path.open("rb") as stream:
            if (path.is_symlink() or path.stat().st_size != (update or p)["bytes"]
                    or hashlib.file_digest(stream,"sha256").hexdigest() != digest):
                raise ValueError("incorrect effective baseline")
        return dict(p,filename=path.name,bytes=(update or p)["bytes"],sha256=digest)
    def input_png(digest, reference):
        src=request["sources"][digest]
        if "donor" in src:
            key=tuple(src["donor"])
            donor=archive(base[key],overrides.get(key))
            with zipfile.ZipFile(folder/donor["filename"]) as z:
                member=z.getinfo(src["member"])
                if not SAT_PNG.fullmatch(member.filename) or not 0<member.file_size<=2*1024*1024:
                    raise ValueError("invalid donor PNG")
                data=z.read(member)
        else:
            url=src["url"]
            # Exact, prepared PNG from an approved immutable input; no credentials on public reads.
            if (not re.fullmatch(r"https://raw\.githubusercontent\.com/(?:picons/picons|"
                                  r"Evolution-by-Warder/(?:PiconHub|FullHDGlass)-Warder-Evolution)/"
                                  r"[0-9a-f]{40}/[A-Za-z0-9_./+-]+\.png",url)
                    or ".." in url.split("/") or src["bytes"]>2*1024*1024):
                raise ValueError("unpinned input PNG")
            data=fetch(url,src["bytes"],digest)
        if hashlib.sha256(data).hexdigest()!=digest:
            raise ValueError("incorrect approved PNG "+reference)
        return data
    updates=[];seen=set(); candidates={}
    for entry in request["selectors"]:
        sid=entry["selector_id"]
        if sid in seen or entry.get("state")!="READY" or (sid != "DTT_ITALIA" and not re.fullmatch(r"[0-9]+[EW](?:_[AB])?",sid)):
            raise ValueError("invalid built-in request")
        seen.add(sid)
        kind=entry["catalogue_kind"]
        if kind not in (("dvb-t",) if sid == "DTT_ITALIA" else ("sat-tv","sat-radio")):
            raise ValueError("invalid satellite category")
        approved=entry["approved_pngs"]
        previous={};current={}
        for size in SAT_SIZES:
            for family in SAT_FAMILIES:
                key=(sid,family,size)
                p=base[key]
                position=entry["orbital_position"]
                if sid == "DTT_ITALIA":
                    if (position != "dtt" or p.get("warder_key") != "dtt-italia"
                            or p.get("orbital_position", "dtt") != "dtt"):
                        raise ValueError("incorrect requested DTT Italia")
                else:
                    orbit_id=re.fullmatch(r"([0-9]+)([EW])(?:_([AB]))?",sid)
                    tenths=int(orbit_id[1])+(1 if sid=="48E_B" else 0)
                    canonical="%d.%d%s"%(tenths//10,tenths%10,orbit_id[2].lower())
                    if position!=canonical or p.get("orbital_position",canonical)!=canonical:
                        raise ValueError("incorrect requested satellite")
                old=archive(p,overrides.get(key))
                if key in overrides:
                    old.pop("png_count",None)
                previous[key]=old
                inventory=sat_inventory(old,folder,MAX_BUILTIN_BYTES)
                changes={n:variants[size][family] for n,variants in approved.items()
                         if variants[size][family]!=inventory.get(n)}
                if not changes:
                    continue
                with zipfile.ZipFile(folder/old["filename"]) as z:
                    files={n:(None,z.read(n)) for n in inventory if n not in changes}
                for n,h in changes.items():
                    files[n]=(None,input_png(h,n))
                path=folder/"next.zip"
                length,digest=materialize(path,files)
                path=path.rename(folder/(digest+".zip"))
                current[key]=dict(old,filename=path.name,sha256=digest,bytes=length,png_count=len(files))
                parts=split_builtin(path,digest,folder)
                updates.append(dict(selector_id=sid,family=family,resolution=size,base_sha256=p["sha256"],
                                    sha256=digest,bytes=length,ref=ref,parts=parts))
        changed = verify_sat_changes(sid,dict(kind=kind,position=position),previous,current,approved,folder,MAX_BUILTIN_BYTES)
        if recent is not None and changed:
            key = (sid, "channel-black", "220x132")
            final = current.get(key, previous[key])
            update = next((row for row in updates if _key(row)==key), overrides.get(key))
            for name in sorted(changed):
                candidates.setdefault(name, (folder/final["filename"], base[key], update,
                                              approved[name]["220x132"]["channel-black"]))
    if recent is not None:
        for name in sorted(candidates)[:6]:
            path, package, update, digest = candidates[name]
            recent.append(black_locator(path, name, builtin_black_chunks(baseline,package,update), digest))
    return updates


def builtin_projection(base, rows):
    old={_key(p):p for p in base.get("builtin_release_updates",{}).get("packages",[])}
    old.update({_key(p):p for p in rows})
    if not old:
        return base
    return dict(base,builtin_release_updates={"schema":1,"packages":[old[k] for k in sorted(old)]})


def api(path, method="GET", body=None):
    cmd=["gh","api","--method",method,"repos/"+HUB+"/"+path]
    payload=None
    if body is not None:
        cmd+=["--input","-"];payload=json.dumps(body).encode()
    return json.loads(subprocess.check_output(cmd,input=payload))


def deliver_builtin(rows, folder, ref, draft_only=False, request_api=api, upload=None, readback=None, recent=None):
    """Retry a matching draft without clobbering. Activate only after an immutable read-back."""
    if not rows:
        return
    if not re.fullmatch("[0-9a-f]{40}",ref) or any(row["ref"]!=ref for row in rows):
        raise ValueError("incorrect data release ref")
    tag="picon-data-"+ref
    expected={builtin_part_name(row["sha256"],p["index"]):p for row in rows for p in row["parts"]}
    latest=request_api("releases/latest")
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",latest["tag_name"]):
        raise ValueError("unexpected software Latest")
    def pages(path):
        result=[];page=1
        while True:
            batch=request_api(path+"?per_page=100&page="+str(page));result.extend(batch)
            if len(batch)<100:return result
            page+=1
    body = {"schema":1,"updates":rows}
    if recent and not draft_only:
        body["recent_black"] = recent
    receipt=json.dumps(body,sort_keys=True,separators=(",",":"))
    if len(receipt.encode())>120000:
        raise ValueError("data batch exceeds release receipt size")
    matches=[r for r in pages("releases") if r["tag_name"]==tag]
    if len(matches)>1:raise ValueError("ambiguous data Release")
    rel=matches[0] if matches else request_api("releases","POST",dict(tag_name=tag,target_commitish=ref,
                    name=tag,body=receipt,draft=True,prerelease=False,make_latest="false"))
    if rel.get("body")!=receipt or rel["target_commitish"]!=ref:raise ValueError("wrong draft target")
    dest="releases/"+str(rel["id"])
    if upload is None:
        def upload(path):
            subprocess.run(["gh","release","upload",tag,str(path),"--repo",HUB],check=True)
    if readback is None:
        def readback(asset):
            data=subprocess.check_output(["gh","api","repos/"+HUB+"/releases/assets/"+str(asset["id"]),
                                          "-H","Accept: application/octet-stream"])
            return len(data),hashlib.sha256(data).hexdigest()
    def assets():
        items=pages(dest+"/assets")
        known={a["name"]:a for a in items}
        if len(known)!=len(items) or set(known)-expected.keys():
            raise ValueError("unexpected data Release attachment")
        return known
    def verify(public):
        known=assets()
        if known.keys()!=expected.keys():raise ValueError("incomplete Release")
        for name,part in expected.items():
            a=known[name];digest=part["sha256"]
            if ((a["size"],a["digest"],a["state"])!=(part["bytes"],"sha256:"+digest,"uploaded")
                    or (public and a["browser_download_url"]!=RELEASE_ROOT+ref+"/"+name)
                    or readback(a)!=(part["bytes"],digest)):
                raise ValueError("Release read-back mismatch")
    if rel["draft"]:
        known=assets()
        for name in sorted(expected.keys()-known.keys()):
            p=folder/name
            if (p.is_symlink() or p.stat().st_size!=expected[name]["bytes"] or
                    hashlib.sha256(p.read_bytes()).hexdigest()!=expected[name]["sha256"]):
                raise ValueError("staged part changed")
            upload(p)
        verify(False)
        if draft_only:
            reread=request_api(dest)
            if (reread["draft"] is not True or reread["id"]!=rel["id"]
                    or request_api("releases/latest")["id"]!=latest["id"]):
                raise ValueError("draft or software Latest changed")
            print(json.dumps({"draft_id":rel["id"],"tag":tag,"latest_id":latest["id"],
                              "assets":{n:{"id":a["id"],"bytes":a["size"],"digest":a["digest"]}
                                        for n,a in assets().items()}},sort_keys=True))
            return
        if latest.get("immutable") is not True:
            raise ValueError("no prior evidence of immutable software Release")
        request_api(dest,"PATCH",dict(draft=False,make_latest="false"))
    elif draft_only:
        raise ValueError("probe requires an unpublished draft")
    actual=request_api(dest)
    tag_ref=request_api("git/ref/tags/"+tag)["object"]
    if (actual.get("immutable") is not True or actual["draft"] or actual["tag_name"]!=tag
            or tag_ref.get("type")!="commit" or tag_ref["sha"]!=ref
            or request_api("releases/latest")["id"]!=latest["id"]):
        raise ValueError("published data Release not verified")
    verify(True)


def validate_builtin_receipt(rows, baseline, request, ref):
    base = {_key(p):p for p in baseline["packages"]}
    ready = {s["selector_id"] for s in request["selectors"] if s["state"] == "READY"}
    seen = set()
    for row in rows:
        key = _key(row)
        parts = row["parts"]
        if (key in seen or key not in base or key[0] not in ready
                or key[1] not in SAT_FAMILIES or key[2] not in SAT_SIZES
                or row["ref"] != ref or row["base_sha256"] != base[key]["sha256"]
                or not re.fullmatch("[0-9a-f]{64}",row["sha256"])
                or not 0 < row["bytes"] <= MAX_BUILTIN_BYTES
                or not 0 < len(parts) <= 100 or sum(p["bytes"] for p in parts) != row["bytes"]
                or any(p["index"] != i or not 0 < p["bytes"] <= 20*1024*1024
                       or not re.fullmatch("[0-9a-f]{64}",p["sha256"]) for i,p in enumerate(parts))):
            raise ValueError("invalid built-in Release receipt")
        seen.add(key)


def verify_published_builtin(rows, ref, recent=None):
    tag="picon-data-"+ref
    release=public_api("releases/tags/"+tag)
    target=public_api("git/ref/tags/"+tag)["object"]
    latest=public_api("releases/latest")
    if (release.get("immutable") is not True or release["draft"] or release["prerelease"] or release["tag_name"]!=tag
            or target["type"]!="commit" or target["sha"]!=ref
            or not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+",latest["tag_name"])):
        raise ValueError("unverified public data Release")
    body = {"schema":1,"updates":rows}
    if recent:
        body["recent_black"] = recent
    if json.loads(release["body"])!=body:
        raise ValueError("public receipt mismatch")
    expected={builtin_part_name(row["sha256"],part["index"]):part for row in rows for part in row["parts"]}
    seen=set()
    page=1
    while True:
        batch=public_api("releases/"+str(release["id"])+"/assets?per_page=100&page="+str(page))
        for a in batch:
            name=a["name"];part=expected[name];url=RELEASE_ROOT+ref+"/"+name
            if (name in seen or a["browser_download_url"]!=url or a["size"]!=part["bytes"]
                    or a["state"]!="uploaded" or a["digest"]!="sha256:"+part["sha256"]):
                raise ValueError("public asset metadata mismatch")

            seen.add(name)
        if len(batch)<100:break
        page+=1
    if seen!=expected.keys():raise ValueError("incomplete public assets")
    import tempfile
    for row in rows:
        whole = hashlib.sha256()
        with tempfile.TemporaryFile() as archive:
            for part in row["parts"]:
                url = RELEASE_ROOT+ref+"/"+builtin_part_name(row["sha256"],part["index"])
                data = retrieve(url,part["bytes"],part["sha256"])
                whole.update(data)
                archive.write(data)
            if archive.tell()!=row["bytes"] or whole.hexdigest()!=row["sha256"]:
                raise ValueError("incorrect public archive digest")
            with zipfile.ZipFile(archive) as z:
                if z.testzip() is not None:raise ValueError("incorrect public archive CRC")


def public_api(path):
    from urllib.request import urlopen
    with urlopen("https://api.github.com/repos/"+HUB+"/"+path,timeout=45) as response:
        return json.load(response)


def builtin_main(argv):
    import importlib.util
    import os
    parser=argparse.ArgumentParser(description="Prepare and verify built-in SAT data")
    parser.add_argument("action",choices=("stage","draft","publish","project"))
    for name in ("request","baseline","folder"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--ref",required=True)
    parser.add_argument("--materializer",type=Path)
    args=parser.parse_args(argv)
    request=json.loads(args.request.read_bytes())
    raw=args.baseline.read_bytes()
    if not re.fullmatch("[0-9a-f]{40}",args.ref) or hashlib.sha256(raw).hexdigest()!=request["baseline_sha256"]:
        raise ValueError("stale live catalogue or invalid commit")
    if request["operation"] not in ("draft","publish") or (args.action in ("project","publish") and
            (request["operation"]!="publish" or "probe_package" in request)):
        raise ValueError("request does not authorize public delivery")
    baseline=json.loads(raw);folder=args.folder
    if args.action=="stage":
        spec=importlib.util.spec_from_file_location("materializer",args.materializer)
        materializer=importlib.util.module_from_spec(spec);spec.loader.exec_module(materializer)
        recent = []
        if "probe_package" in request:
            rows=probe_builtin(baseline,request,args.ref,folder)
        else:
            rows=prepare_builtin(baseline,request,args.ref,folder,materializer.write_zip,
                                 recent=recent if request["operation"]=="publish" else None)
        (folder/"updates.json").write_text(json.dumps(rows,sort_keys=True))
        if recent:
            (folder/"recent-black.json").write_text(json.dumps(recent,sort_keys=True))
    else:
        if args.action=="project":
            from urllib.request import urlopen
            with urlopen("https://raw.githubusercontent.com/"+HUB+"/"+args.ref+
                         "/reports/sat-manager/publication-request.json",timeout=30) as resp:
                if resp.read()!=args.request.read_bytes():raise ValueError("request differs from release commit")
            rel=public_api("releases/tags/picon-data-"+args.ref)
            receipt=json.loads(rel["body"])
            rows=receipt["updates"]
            recent=receipt.get("recent_black",[])
            if not rows or any(row["ref"]!=args.ref for row in rows):
                raise ValueError("invalid published receipt")
            validate_builtin_receipt(rows, baseline, request, args.ref)
            validate_builtin_recent(recent, baseline, request, rows)
            if public_api("compare/"+args.ref+"...main?per_page=1")["merge_base_commit"]["sha"]!=args.ref:
                raise ValueError("data request is outside protected main history")
            # Never project a draft, partial upload or unchecked response.
            if rows:
                verify_published_builtin(rows,args.ref,recent)
            folder.mkdir(parents=True,exist_ok=True)
            document=project_recent(builtin_projection(baseline,rows),recent)
            encoded=(json.dumps(document,ensure_ascii=False,indent=2)+"\n").encode()
            if len(encoded)>4*1024*1024:raise ValueError("manifest exceeds common receiver limit")
            (folder/"manifest.json").write_bytes(encoded if rows else raw)
            with urlopen(RAW_ROOT+"SHA256SUMS",timeout=30) as resp:
                sums=resp.read(4*1024*1024).decode("ascii").splitlines()
            before=request["baseline_sha256"]+"  manifest.json"
            if sums.count(before)!=1:raise ValueError("catalogue checksums have moved")
            sums[sums.index(before)]=hashlib.sha256((folder/"manifest.json").read_bytes()).hexdigest()+"  manifest.json"
            (folder/"SHA256SUMS").write_text("\n".join(sums)+"\n",encoding="ascii")
        else:
            if (os.environ.get("GITHUB_REPOSITORY")!=HUB or os.environ.get("GITHUB_REF")!="refs/heads/main"
                    or os.environ.get("GITHUB_REF_PROTECTED")!="true" or os.environ.get("GITHUB_SHA")!=args.ref):
                raise ValueError("trusted protected data workflow required")
            rows=json.loads((folder/"updates.json").read_bytes())
            recent_path=folder/"recent-black.json"
            recent=json.loads(recent_path.read_bytes()) if recent_path.exists() else None
            if recent:
                validate_builtin_recent(recent,baseline,request,rows)
            deliver_builtin(rows,folder,args.ref,draft_only=args.action=="draft",recent=recent)


def main():
    import sys
    if sys.argv[1:2]==["builtin"]:
        return builtin_main(sys.argv[2:])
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
