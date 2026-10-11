"""Load Synthea FHIR bundles into the FHIR server (HAPI), keeping Synthea's resource IDs.

Synthea bundles ask the server to create every resource with a new, server-chosen ID
(POST). We rewrite each entry to "create or update this exact ID" (PUT Type/<id>), so:
  - IDs are identical in the raw files, in HAPI, and in the chunks MAP cites
  - re-running the load updates records instead of duplicating them

Shared bundles (hospitals, practitioners) are loaded first, because patient bundles
point to them by identifier.
"""
import copy
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from shared.fhir.client import FhirClient, FhirError

# Not loaded (and not chunked): billing records, and the per-bundle audit record
# (Provenance points at every resource in the bundle, including the billing ones).
SKIP_TYPES = frozenset({"Claim", "ExplanationOfBenefit", "Provenance"})
SHARED_PREFIXES = ("hospitalInformation", "practitionerInformation")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@dataclass
class LoadReport:
    loaded: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)


def patient_id_of(bundle: dict) -> str | None:
    for e in bundle.get("entry", []):
        r = e.get("resource", {})
        if r.get("resourceType") == "Patient":
            return r.get("id")
    return None


def to_upsert_transaction(bundle: dict) -> dict:
    """Copy of the bundle with skipped types removed and POSTs rewritten to PUT <Type>/<id>.

    fullUrl (urn:uuid:...) is kept, so references between entries still resolve;
    the server replaces them with the final Type/<id>.
    """
    out = copy.deepcopy(bundle)
    out["type"] = "transaction"
    entries = []
    for e in out.get("entry", []):
        r = e.get("resource", {})
        if r.get("resourceType") in SKIP_TYPES:
            continue
        if r.get("id") and e.get("request", {}).get("method", "POST") == "POST":
            e["request"] = {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}
        entries.append(e)
    out["entry"] = entries
    return out


def ordered_files(fhir_dir: Path) -> tuple[list[Path], list[Path]]:
    """(shared bundles, patient bundles). Synthea names patient bundles First_Last_<uuid>.json;
    shared bundles (hospitalInformation..., practitionerInformation...) have no UUID in the name."""
    files = sorted(fhir_dir.glob("*.json"))
    shared = [f for f in files if f.name.startswith(SHARED_PREFIXES) or not UUID.search(f.name)]
    patients = [f for f in files if f not in shared]
    return shared, patients


def load_directory(client: FhirClient, fhir_dir: Path, limit: int | None = None,
                   force: bool = False) -> LoadReport:
    shared, patients = ordered_files(fhir_dir)
    if limit:
        patients = patients[:limit]
    report = LoadReport()
    print("Waiting for the FHIR server ...")
    client.wait_until_ready()
    print(f"{len(shared)} shared bundles, {len(patients)} patient bundles from {fhir_dir}")

    for i, path in enumerate(shared + patients, 1):
        tag = f"[{i}/{len(shared) + len(patients)}] {path.name}"
        bundle = json.loads(path.read_text(encoding="utf-8"))
        pid = patient_id_of(bundle)
        if pid and not force and client.exists("Patient", pid):
            report.skipped.append(path.name)
            print(f"{tag}: already loaded, skipped")
            continue
        tx = to_upsert_transaction(bundle)
        start = time.monotonic()
        try:
            client.transaction(tx)
        except FhirError as err:
            report.failed[path.name] = str(err)
            print(f"{tag}: FAILED: {err}")
            continue
        report.loaded.append(path.name)
        print(f"{tag}: {len(tx['entry'])} resources in {time.monotonic() - start:.1f}s")

    print(f"\nloaded {len(report.loaded)}, skipped {len(report.skipped)} (already there), "
          f"failed {len(report.failed)}; the server now holds {client.count('Patient')} patients")
    for name, err in report.failed.items():
        print(f"  failed: {name}: {err[:200]}")
    return report
