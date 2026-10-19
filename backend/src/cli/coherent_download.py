"""Download the Coherent Data Set subset: patients with a FHIR bundle, a DICOM image,
AND a DNA file (171 patients in the 11-07-2022 release; the paper reports 172 for 2021).

Public S3 bucket, no AWS account needed. Safe to re-run: finished files are skipped.

    python -m cli.ingest download-coherent --list      # bucket layout, downloads nothing
    python -m cli.ingest download-coherent --dry-run   # subset size, downloads nothing
    python -m cli.ingest download-coherent             # download into data/raw/coherent/
"""
import argparse
import collections
import re

import boto3
from botocore import UNSIGNED
from botocore.config import Config

from application.settings import get_settings

BUCKET = "synthea-open-data"
ROOT = "coherent/unzipped/"
# Adjust these after running --list if the folder names differ.
FOLDERS = {"fhir": "fhir/", "dicom": "dicom/", "dna": "dna/"}
OUT = get_settings().data_dir / "raw" / "coherent"

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
s3 = boto3.client("s3", config=Config(signature_version=UNSIGNED), region_name="us-east-1")


def list_keys(prefix):
    keys = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix=prefix):
        # Skip zero-byte "folder" placeholder keys like "coherent/unzipped/fhir/"
        keys += [(o["Key"], o["Size"]) for o in page.get("Contents", [])
                 if not o["Key"].endswith("/")]
    return keys


def patient_id(key):
    """First UUID in the filename. Check against --list output; adjust if needed."""
    m = UUID.search(key.rsplit("/", 1)[-1])
    return m.group(0) if m else None


def show_layout():
    for prefix in ["coherent/", ROOT]:
        resp = s3.list_objects_v2(Bucket=BUCKET, Prefix=prefix, Delimiter="/")
        print(f"\n== {prefix}")
        for o in resp.get("Contents", []):
            print(f"   {o['Key']}  ({o['Size'] / 1e9:.2f} GB)")
        for p in resp.get("CommonPrefixes", []):
            print(f"   {p['Prefix']}")
            sample = s3.list_objects_v2(Bucket=BUCKET, Prefix=p["Prefix"], MaxKeys=3)
            for o in sample.get("Contents", []):
                print(f"      {o['Key']}  ({o['Size'] / 1e6:.1f} MB)")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m cli.ingest download-coherent")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    if args.list:
        show_layout()
        return

    by_type, shared_fhir = {}, []
    for kind, folder in FOLDERS.items():
        by_type[kind] = collections.defaultdict(list)
        for key, size in list_keys(ROOT + folder):
            pid = patient_id(key)
            if pid:
                by_type[kind][pid].append((key, size))
            elif kind == "fhir":
                # hospitalInformation / practitionerInformation bundles: no patient UUID,
                # but patient bundles reference them, so keep them.
                shared_fhir.append((key, size))
        print(f"{kind:6s}: {len(by_type[kind])} patients")
    print("(expected from the paper: fhir 1346, dicom 298, dna 949 -- "
          "if these are off, fix patient_id())")

    subset = set(by_type["fhir"]) & set(by_type["dicom"]) & set(by_type["dna"])
    print(f"\npatients with all three: {len(subset)} (paper reports 172)")
    for kind in by_type:
        kind_total = sum(s for pid in subset for _, s in by_type[kind][pid])
        print(f"  {kind:6s}: {kind_total / 1e9:.2f} GB")

    files = [f for kind in by_type for pid in subset for f in by_type[kind][pid]] + shared_fhir
    total = sum(size for _, size in files)
    print(f"to download (incl. shared FHIR): {len(files)} files, {total / 1e9:.2f} GB")

    if args.dry_run:
        return

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "subset_patient_ids.txt").write_text("\n".join(sorted(subset)) + "\n")
    for i, (key, size) in enumerate(files, 1):
        dest = OUT / key[len(ROOT):]
        if dest.exists() and dest.stat().st_size == size:
            continue  # already downloaded; safe to re-run after interruptions
        dest.parent.mkdir(parents=True, exist_ok=True)
        print(f"[{i}/{len(files)}] {key}")
        s3.download_file(BUCKET, key, str(dest))


if __name__ == "__main__":
    main()
