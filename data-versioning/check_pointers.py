"""Checks DVC's committed setup, and that every pointer's data is in the team's bucket.

A pointer (e.g. data/raw.dvc) reaches GitHub with `git push`, its data the bucket with `dvc push`.
Forget the second and the pointer names data nobody can pull: teammates' `dvc pull` and the ML
flow fail later, far from the cause. So for each committed pointer this reads the folder's listing
(the small .dir object) from the bucket and checks that every file it names is there. Nothing is
downloaded but the listings.

Also checks that the committed .dvc/config sends `dvc push` to the team's bucket, so a teammate's
own remote never lands in the repo (a personal remote belongs in .dvc/config.local).

Run it in the dvc container, which has DVC's Google Cloud Storage library and, through
compose.yaml, the bucket's key:
    docker compose run --rm -T dvc python data-versioning/check_pointers.py
    docker compose run --rm -T dvc python data-versioning/check_pointers.py --no-bucket   # config only
"""
import argparse
import configparser
import json
import subprocess
import sys

import gcsfs
from ruamel.yaml import YAML   # DVC's own YAML library, in the image with it

TEAM_REMOTE = "gs://map-ac215-dvc/dvc_store"
MAX_LISTED = 10   # missing files printed per pointer


def committed_remote(config_path: str = ".dvc/config") -> tuple[str, str]:
    """(name, url) of the default remote in the committed config (.dvc/config.local is not read)."""
    config = configparser.ConfigParser()
    config.read(config_path)
    name = config.get("core", "remote", fallback="")
    url = config.get(f"'remote \"{name}\"'", "url", fallback="")
    return name, url


def committed_pointers() -> list[str]:
    output = subprocess.run(["git", "ls-files", "*.dvc"], check=True, capture_output=True, text=True).stdout
    return output.split()


def object_path(remote: str, md5: str) -> str:
    """Where DVC 3 keeps an object: <remote>/files/md5/<first 2 characters>/<the rest>."""
    return f"{remote.removeprefix('gs://')}/files/md5/{md5[:2]}/{md5[2:]}"


def objects_in_bucket(fs: gcsfs.GCSFileSystem, remote: str) -> set[str]:
    """Every object's MD5 (with .dir for folder listings), from one listing of the bucket."""
    return {path.rsplit("/files/md5/", 1)[-1].replace("/", "", 1)
            for path in fs.find(f"{remote.removeprefix('gs://')}/files/md5")}


def missing_data(fs: gcsfs.GCSFileSystem, remote: str, pointer: str, in_bucket: set[str]) -> list[str]:
    """What the pointer names that the bucket lacks: the folder listing, or files it lists."""
    with open(pointer, encoding="utf-8") as f:
        outs = YAML(typ="safe").load(f)["outs"]
    missing = []
    for out in outs:
        if out.get("hash") != "md5":
            missing.append(f"{out['path']}: not a DVC 3 pointer (no 'hash: md5'); re-add it with DVC 3")
            continue
        md5 = out["md5"]
        if md5 not in in_bucket:
            missing.append(f"{out['path']}: {md5} (the {'folder listing' if md5.endswith('.dir') else 'file'})")
            continue
        if md5.endswith(".dir"):
            listing = json.loads(fs.cat(object_path(remote, md5)))
            missing += [f"{out['path']}/{entry['relpath']}" for entry in listing if entry["md5"] not in in_bucket]
    return missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-bucket", action="store_true",
                        help="check the committed config only (no Google Cloud sign-in)")
    args = parser.parse_args(argv)

    name, url = committed_remote()
    if url != TEAM_REMOTE:
        print(f"FAIL: .dvc/config's default remote is {name or '(none)'} = {url or '(no url)'}, not the team's "
              f"{TEAM_REMOTE}. Put a remote of your own in .dvc/config.local (dvc remote add --local)")
        return 1
    print(f"ok: the default remote is {name} = {url}")
    if args.no_bucket:
        return 0

    fs = gcsfs.GCSFileSystem()
    in_bucket = objects_in_bucket(fs, url)
    failed = False
    for pointer in committed_pointers():
        missing = missing_data(fs, url, pointer, in_bucket)
        if missing:
            failed = True
            print(f"FAIL: {pointer} names data the bucket doesn't have ({len(missing)}). "
                  f"Run `dvc push` from the commit that changed it:")
            for item in missing[:MAX_LISTED]:
                print(f"  {item}")
            if len(missing) > MAX_LISTED:
                print(f"  ... and {len(missing) - MAX_LISTED} more")
        else:
            print(f"ok: {pointer}: everything it names is in the bucket")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
