"""Load Synthea FHIR bundles into the FHIR server (HAPI), keeping Synthea's resource IDs.

Synthea bundles ask the server to create every resource with a new, server-chosen ID
(POST). We rewrite each entry to "create or update this exact ID" (PUT Type/<id>), so:
  - IDs are identical in the raw files, in HAPI, and in the chunks MAP cites
  - re-running the load updates records instead of duplicating them

Shared bundles (hospitals, practitioners) are loaded first, because patient bundles
point to them by identifier ("Practitioner?identifier=<NPI>"), which the server resolves by
searching. Every Synthea run reuses the same NPIs for different practitioners, so once two
datasets are loaded that search finds two and the server refuses the bundle. The loader therefore
points each such reference at the record in the same folder's shared bundles ("Practitioner/<id>"),
so datasets can share one server.
"""
import copy
import json
import re
import time
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from ingestion.ports import FhirClient, FhirError

# Not loaded (and not chunked): billing records, and the per-bundle audit record
# (Provenance points at every resource in the bundle, including the billing ones).
SKIP_TYPES = frozenset({"Claim", "ExplanationOfBenefit", "Provenance"})
SHARED_PREFIXES = ("hospitalInformation", "practitionerInformation")
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


class UnknownPatientsError(ValueError):
    """Some requested patient IDs have no bundle in the FHIR folder."""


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


def shared_references(bundles: Iterable[dict]) -> dict[str, str]:
    """What each reference by identifier means in these shared bundles:
    "Practitioner?identifier=<system>|<value>" -> "Practitioner/<id>". An identifier that two
    records of one type share is left out, for the server to resolve as before."""
    references, ambiguous = {}, set()
    for bundle in bundles:
        for e in bundle.get("entry", []):
            r = e.get("resource", {})
            if not (r.get("resourceType") and r.get("id")):
                continue
            for identifier in r.get("identifier", []):
                if identifier.get("system") and identifier.get("value"):
                    query = f"{r['resourceType']}?identifier={identifier['system']}|{identifier['value']}"
                    target = f"{r['resourceType']}/{r['id']}"
                    if references.setdefault(query, target) != target:
                        ambiguous.add(query)
    return {query: target for query, target in references.items() if query not in ambiguous}


def _point_references(node: object, references: Mapping[str, str]) -> None:
    """Replaces, in place, every reference by identifier that `references` knows with Type/<id>."""
    if isinstance(node, dict):
        if node.get("reference") in references:
            node["reference"] = references[node["reference"]]
        for value in node.values():
            _point_references(value, references)
    elif isinstance(node, list):
        for value in node:
            _point_references(value, references)


def to_upsert_transaction(bundle: dict, references: Mapping[str, str] | None = None) -> dict:
    """Copy of the bundle with skipped types removed and POSTs rewritten to PUT <Type>/<id>.

    fullUrl (urn:uuid:...) is kept, so references between entries still resolve;
    the server replaces them with the final Type/<id>. references (from shared_references):
    references by identifier to point at those records instead of leaving them to a search.
    """
    out = copy.deepcopy(bundle)
    if references:
        _point_references(out, references)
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


def ordered_files(fhir_dir: Path,
                  patients: Collection[str] | None = None) -> tuple[list[Path], list[Path]]:
    """(shared bundles, patient bundles). Synthea names patient bundles First_Last_<uuid>.json
    (synthea/generate.sh renames them <uuid>.json); shared bundles (hospitalInformation...,
    practitionerInformation...) have no UUID in the name.

    patients: keep only these patients' bundles, by the patient ID in the file name (the Patient
    resource's ID). Shared bundles are always kept. Raises UnknownPatientsError if an ID has no
    bundle, so a typo fails before anything is loaded. The loader and the chunker both select
    bundles here, so they always use the same patients.
    """
    files = sorted(fhir_dir.glob("*.json"))
    shared = [f for f in files if f.name.startswith(SHARED_PREFIXES) or not UUID.search(f.name)]
    bundles = [f for f in files if f not in shared]
    if patients is not None:
        wanted = set(patients)
        found = {UUID.search(f.name).group(0) for f in bundles}
        missing = sorted(wanted - found)
        if missing:
            raise UnknownPatientsError(
                f"No bundle in {fhir_dir.as_posix()} for patient(s): {', '.join(missing)}")
        bundles = [f for f in bundles if UUID.search(f.name).group(0) in wanted]
    return shared, bundles


def load_directory(client: FhirClient, fhir_dir: Path, limit: int | None = None,
                   force: bool = False, patients: Collection[str] | None = None) -> LoadReport:
    """patients: load only these patients (plus the shared bundles); see ordered_files."""
    shared, bundles = ordered_files(fhir_dir, patients)
    if limit:
        bundles = bundles[:limit]
    report = LoadReport()
    # Patient bundles point at this folder's own practitioners, hospitals and locations
    references = shared_references(json.loads(path.read_text(encoding="utf-8")) for path in shared)
    print("Waiting for the FHIR server ...")
    client.wait_until_ready()
    print(f"{len(shared)} shared bundles, {len(bundles)} patient bundles from {fhir_dir}")

    for i, path in enumerate(shared + bundles, 1):
        tag = f"[{i}/{len(shared) + len(bundles)}] {path.name}"
        bundle = json.loads(path.read_text(encoding="utf-8"))
        pid = patient_id_of(bundle)
        if pid and not force and client.exists("Patient", pid):
            report.skipped.append(path.name)
            print(f"{tag}: already loaded, skipped")
            continue
        tx = to_upsert_transaction(bundle, None if path in shared else references)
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
