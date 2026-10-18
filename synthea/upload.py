# Uploads a generated Synthea dataset into a HAPI FHIR server via its REST API.
#
# Usage:  python synthea/upload.py [path/to/fhir/dir]

import json
import sys
from pathlib import Path
import requests

# Default path matches generate.sh output location
FHIR_DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "data/raw/synthea-boston-v1/fhir")
SERVER_URL = "http://hapi:8080/fhir"
HEADERS = {"Content-Type": "application/fhir+json"}

def upload_bundle(path: Path):
    """Sends a FHIR JSON bundle or resource to the HAPI server root."""
    with open(path, "r", encoding="utf-8") as f:
        bundle_data = json.load(f)
    
    response = requests.post(SERVER_URL, json=bundle_data, headers=HEADERS)
    
    if response.status_code in (200, 201):
        print(f"  [SUCCESS] Uploaded {path.name}")
    else:
        print(f"  [ERROR] Failed to upload {path.name} (Status {response.status_code}): {response.text[:300]}")

def main():
    if not FHIR_DIR.exists():
        print(f"Error: FHIR directory not found at {FHIR_DIR}")
        sys.exit(1)

    print(f"Connecting to HAPI FHIR server at {SERVER_URL}...")
    try:
        requests.get(SERVER_URL, timeout=5)
    except requests.ConnectionError:
        print(f"Error: Could not connect to HAPI FHIR server. Is it running?")
        sys.exit(1)

    # 1. Upload shared reference files first (Hospitals, Practitioners)
    # HAPI requires referenced organizations/practitioners to exist before patients.
    shared_files = ["hospitalInformation.json", "practitionerInformation.json"]
    print("\n--- Uploading Shared Reference Data ---")
    for filename in shared_files:
        path = FHIR_DIR / filename
        if path.exists():
            print(f"Uploading shared file: {filename}...")
            upload_bundle(path)
        else:
            print(f"  [WARNING] Shared file not found: {filename}")

    # 2. Upload individual patient transaction bundles
    patient_files = [p for p in sorted(FHIR_DIR.glob("*.json")) if p.name not in shared_files]
    print(f"\n--- Uploading {len(patient_files)} Patient Bundles ---")
    for i, path in enumerate(patient_files, 1):
        print(f"[{i}/{len(patient_files)}] Uploading patient bundle: {path.name}...")
        upload_bundle(path)

    print("\nUpload process finished!")

if __name__ == "__main__":
    main()