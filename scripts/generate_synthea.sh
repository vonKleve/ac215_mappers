#!/usr/bin/env bash
# Generates the synthetic patient sample used by MAP.
# Same settings => same patients, so every teammate gets an identical dataset.
#
# Usage:            ./scripts/generate_synthea.sh
# Override e.g.:    POPULATION=200 ./scripts/generate_synthea.sh
# Requires Java 17+.
set -euo pipefail

SYNTHEA_VERSION="${SYNTHEA_VERSION:-v4.0.0}"
POPULATION="${POPULATION:-50}"        # number of living patients
SEED="${SEED:-42}"
REFERENCE_DATE="${REFERENCE_DATE:-20261001}"  # "today" from Synthea's point of view; pinned for reproducibility
AGE_RANGE="${AGE_RANGE:-30-80}"       # adults have far more labs/vitals history than children
STATE="${STATE:-Massachusetts}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
JAR="$ROOT/data/tools/synthea-$SYNTHEA_VERSION.jar"
OUT_DIR="$ROOT/data/synthea"

if [ ! -f "$JAR" ]; then
    mkdir -p "$(dirname "$JAR")"
    echo "Downloading Synthea $SYNTHEA_VERSION..."
    curl -L --fail -o "$JAR" \
        "https://github.com/synthetichealth/synthea/releases/download/$SYNTHEA_VERSION/synthea-with-dependencies.jar"
fi

rm -rf "$OUT_DIR"
java -jar "$JAR" \
    -p "$POPULATION" \
    -s "$SEED" \
    -cs "$SEED" \
    -r "$REFERENCE_DATE" \
    -a "$AGE_RANGE" \
    --exporter.baseDirectory="$OUT_DIR" \
    --exporter.fhir.export=true \
    "$STATE"

echo "Done. Patient bundles are in $OUT_DIR/fhir/"
