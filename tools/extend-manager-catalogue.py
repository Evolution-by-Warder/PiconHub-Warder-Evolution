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


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ("manifest","plan","packages","output"):
        parser.add_argument("--"+name,type=Path,required=True)
    parser.add_argument("--compatible-envelope", action="store_true",
                        help="keep dynamic packages inside the extension for older receivers")
    a=parser.parse_args()
    result=extend(json.loads(a.manifest.read_bytes()),json.loads(a.plan.read_bytes()),a.packages)
    if a.compatible_envelope:
        result = compatible_envelope(result)
    encoded = (json.dumps(result, ensure_ascii=False, sort_keys=True, separators=(",", ":"))+"\n").encode()
    if len(encoded)>4*1024*1024:
        raise ValueError("manifest exceeds common receiver limit")
    with a.output.open("x", encoding="utf-8") as file:
        file.write(encoded.decode("utf-8"))


if __name__=="__main__":
    main()
