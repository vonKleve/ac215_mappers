#!/usr/bin/env bash
# Generates synthetic test dataset with Synthea.
#
# The same settings always produce byte-identical files, so everyone
# gets exactly the same patients.
#
# Output (git-ignored):
#   data/raw/<dataset>/fhir/            <patient-id>.json per patient + 2 shared files
#   data/raw/<dataset>/manifest.json    settings + a checksum of every file
#
# Usage:  ./synthea/generate.sh         the default dataset, synthea-boston-v2 (settings below)
#         ./synthea/generate.sh --dataset synthea-boston-1k --population 1000 --seed 215
# Requires: Java 17 or newer for Synthea

# Stop at the first error.
set -euo pipefail

# Sort and compare text the same way on every machine.
export LC_ALL=C

# ---------------------------------------------------------------------------
# Settings. Changing any of these produces a different dataset:
# if you change one, also change DATASET (version) for tracking.
# ---------------------------------------------------------------------------
DATASET="synthea-boston-v2"   # folder name and dataset name used by ingestion
SYNTHEA_VERSION="v4.0.0"      # Synthea version (needs Java 17+)
POPULATION=20                # # of living patients; Synthea also keeps anyone who dies during the simulation
SEED=42                       # random seed for identical randomness
REFERENCE_DATE="20261001"     # Dates don't shift between runs
STATE="Massachusetts"
CITY="Boston"                 # demographics follow census data for this city
TIMEZONE="America/New_York"   # Synthea's dates depend on the computer's time zone; pinned so every machine matches

# ---------------------------------------------------------------------------
# Options. Without any, the script makes the default dataset above, unchanged.
# Another population or seed is another dataset, so it needs its own --dataset
# name; otherwise it would replace the default dataset's files.
# ---------------------------------------------------------------------------
DEFAULT_DATASET="$DATASET"
DEFAULT_POPULATION="$POPULATION"
DEFAULT_SEED="$SEED"
while [ $# -gt 0 ]; do
    case "$1" in
        --dataset)    DATASET="${2:?Missing value for --dataset}" ;;
        --population) POPULATION="${2:?Missing value for --population}" ;;
        --seed)       SEED="${2:?Missing value for --seed}" ;;
        *) echo "Unknown option: $1 (options: --dataset, --population, --seed)" >&2; exit 2 ;;
    esac
    shift 2
done
# The dataset folder is deleted and rewritten below, so only allow a plain folder name.
if [[ ! "$DATASET" =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]]; then
    echo "--dataset must be a plain folder name (letters, digits, '.', '_', '-')" >&2
    exit 2
fi
if [[ ! "$POPULATION" =~ ^[1-9][0-9]*$ || ! "$SEED" =~ ^[0-9]+$ ]]; then
    echo "--population and --seed must be whole numbers" >&2
    exit 2
fi
if [ "$DATASET" = "$DEFAULT_DATASET" ] && { [ "$POPULATION" != "$DEFAULT_POPULATION" ] || [ "$SEED" != "$DEFAULT_SEED" ]; }; then
    echo "A different --population or --seed makes a different dataset: give it its own --dataset name" >&2
    exit 2
fi

# ---------------------------------------------------------------------------
# Paths
# ---------------------------------------------------------------------------
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
JAR="$ROOT/data/tools/synthea-$SYNTHEA_VERSION.jar"   # the downloaded Synthea program
OUT="$ROOT/data/raw/$DATASET"                         # final dataset folder
TMP="$ROOT/data/raw/.$DATASET-tmp"                    # Synthea's raw output, cleaned up below
LOG="$ROOT/data/tools/$DATASET-synthea.log"           # Synthea's console output, checked below

# Prints a file's SHA-256 checksum.
sha256() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

# Check Java is installed.
if ! command -v java >/dev/null 2>&1; then
    echo "Java 17+ is required to run Synthea. Install it, then re-run this script." >&2
    exit 1
fi

# Download Synthea once; later runs reuse the same file.
if [ ! -f "$JAR" ]; then
    echo "Downloading Synthea $SYNTHEA_VERSION..."
    mkdir -p "$(dirname "$JAR")"
    curl -L --fail -o "$JAR" \
        "https://github.com/synthetichealth/synthea/releases/download/$SYNTHEA_VERSION/synthea-with-dependencies.jar"
fi

# Run Synthea into a temporary folder.
#    -p   number of living patients      -s / -cs  patient and clinician random seeds
#    -r   reference date ("today")       last two arguments: state and city
#    -e   end date: stop simulating here. Without it, Synthea simulates up to
#         the day the script runs, so the data would change from day to day.
#    thread_pool_size=1  simulate one patient at a time. With several threads,
#    Synthea occasionally records a care-plan step twice, so runs differ slightly.
#    LC_ALL=C.UTF-8: LC_ALL=C (set above, for sorting) stops Java on Linux from
#    writing file names with accented letters (e.g. "Adán"). Synthea then skips
#    those patients and only logs an error, so give Java a UTF-8 locale.
#    -Duser.timezone: without it, Synthea uses the computer's time zone, and the
#    same settings give different patients (e.g. 111 instead of 109 on UTC).
echo "Generating $POPULATION patients in $CITY, $STATE..."
rm -rf "$TMP"
LC_ALL=C.UTF-8 java -Duser.timezone="$TIMEZONE" -jar "$JAR" \
    -p "$POPULATION" \
    -s "$SEED" \
    -cs "$SEED" \
    -r "$REFERENCE_DATE" \
    -e "$REFERENCE_DATE" \
    --generate.thread_pool_size=1 \
    --exporter.baseDirectory="$TMP" \
    --exporter.fhir.export=true \
    "$STATE" "$CITY" | tee "$LOG"

# Keep only the FHIR files.
rm -rf "$OUT"
mkdir -p "$OUT"
mv "$TMP/fhir" "$OUT/fhir"
rm -rf "$TMP"

# Synthea puts a timestamp in the names of the two shared files
# (e.g. hospitalInformation1792285310222.json). Their content is identical on
# every run, so give them fixed names; otherwise every run would look like new data.
mv "$OUT"/fhir/hospitalInformation*.json     "$OUT/fhir/hospitalInformation.json"
mv "$OUT"/fhir/practitionerInformation*.json "$OUT/fhir/practitionerInformation.json"

# Name each patient file by its patient ID only (Synthea writes First_Last_<id>.json).
# Accented names like "Adán" are stored as different bytes on Mac and Windows,
# which would make identical datasets look different. IDs are plain ASCII.
# The patient's name is still inside the file, and ingestion finds patients by the ID.
ID_PATTERN='([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.json$'
for f in "$OUT"/fhir/*.json; do
    if [[ "$(basename "$f")" =~ $ID_PATTERN ]]; then
        mv "$f" "$OUT/fhir/${BASH_REMATCH[1]}.json"   # BASH_REMATCH[1] = the ID matched above
    fi
done

# Write manifest.json: how the data was made, plus a checksum of every file.
#    Two copies of the dataset are identical exactly when their manifests are.
#    (No generation timestamp on purpose: it would make identical data look different.)
cd "$OUT"
FILES=(fhir/*.json)                                  # every output file, sorted by name
PATIENT_FILES=$(( ${#FILES[@]} - 2 ))                # all files minus the 2 shared ones

# Synthea prints how many patients it simulated ("Records: total=109, ...").
# Stop if any of them did not get a file.
SIMULATED=$(sed -n 's/^Records: total=\([0-9]*\).*/\1/p' "$LOG")
if [ "$PATIENT_FILES" != "$SIMULATED" ]; then
    echo "ERROR: Synthea simulated $SIMULATED patients but only $PATIENT_FILES were written to files (see $LOG)" >&2
    exit 1
fi
{
    echo "{"
    echo "  \"dataset\": \"$DATASET\","
    echo "  \"generator\": {"
    echo "    \"tool\": \"Synthea\","
    echo "    \"version\": \"$SYNTHEA_VERSION\","
    echo "    \"jar_sha256\": \"$(sha256 "$JAR")\""
    echo "  },"
    echo "  \"settings\": {"
    echo "    \"population\": $POPULATION,"
    echo "    \"seed\": $SEED,"
    echo "    \"clinician_seed\": $SEED,"
    echo "    \"reference_date\": \"$REFERENCE_DATE\","
    echo "    \"end_date\": \"$REFERENCE_DATE\","
    echo "    \"threads\": 1,"
    echo "    \"timezone\": \"$TIMEZONE\","
    echo "    \"location\": \"$CITY, $STATE\""
    echo "  },"
    echo "  \"patient_files\": $PATIENT_FILES,"
    echo "  \"files\": {"
    for i in "${!FILES[@]}"; do
        comma=","; [ "$i" -eq $(( ${#FILES[@]} - 1 )) ] && comma=""   # no comma after the last entry
        echo "    \"${FILES[$i]}\": \"$(sha256 "${FILES[$i]}")\"$comma"
    done
    echo "  }"
    echo "}"
} > manifest.json

echo "Done: $PATIENT_FILES patient files in $OUT/fhir"
echo "Manifest: $OUT/manifest.json"
