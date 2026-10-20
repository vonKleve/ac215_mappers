# End-to-end example: one record, from input to answer

This page follows one FHIR record through every stage of the pipeline. The same ID appears at
each stage.

| | |
|---|---|
| Commit | `d6b8f16` (`milestone2` branch) |
| Dataset | `synthea-boston-v2-demo` (5 patients, loaded by `docker compose up -d`) |
| Run | 2026-10-20, 19:55 UTC |
| Patient | Rosario Ortiz, `bff9d9d5-ee3d-d852-9c67-36d8361a4a4a` |
| Record | `Condition/bff9d9d5-ee3d-d852-100d-e90a9042d60b`, essential hypertension |

All commands run from the repository root while the stack is up. The pipeline logs of the same
run are in [`logs/`](logs/).

## 1. Input: the raw FHIR resource

The record comes from the Synthea bundle
`data/raw/synthea-boston-v2/fhir/bff9d9d5-ee3d-d852-9c67-36d8361a4a4a.json`. This excerpt leaves out
`meta`, `verificationStatus`, `category`, `encounter` and `recordedDate`.

```json
{
  "resourceType": "Condition",
  "id": "bff9d9d5-ee3d-d852-100d-e90a9042d60b",
  "clinicalStatus": { "coding": [{ "code": "active" }] },
  "code": {
    "coding": [{
      "system": "http://snomed.info/sct",
      "code": "59621000",
      "display": "Essential hypertension (disorder)"
    }]
  },
  "subject": { "reference": "urn:uuid:bff9d9d5-ee3d-d852-9c67-36d8361a4a4a" },
  "onsetDateTime": "2011-03-08T17:57:32-05:00"
}
```

## 2. Load: the same resource in HAPI

```bash
curl -s -H 'Accept: application/fhir+json' \
  http://localhost:8080/fhir/Condition/bff9d9d5-ee3d-d852-100d-e90a9042d60b
```

HAPI returns the resource with the **same ID**. The loader changed the subject from a bundle-local
`urn:uuid:` to a server reference. Excerpt:

```json
{
  "resourceType": "Condition",
  "id": "bff9d9d5-ee3d-d852-100d-e90a9042d60b",
  "meta": { "versionId": "1", "lastUpdated": "2026-10-20T19:26:10.813+00:00" },
  "code": { "text": "Essential hypertension (disorder)" },
  "subject": { "reference": "Patient/bff9d9d5-ee3d-d852-9c67-36d8361a4a4a" },
  "onsetDateTime": "2011-03-08T17:57:32-05:00"
}
```

## 3. Chunk: the text made from the resource

```bash
grep bff9d9d5-ee3d-d852-100d-e90a9042d60b data/processed/synthea-boston-v2-demo/chunks.jsonl
```

The chunker writes one line for this resource. The chunk ID and `source_ids` are the FHIR ID.

```json
{"id": "bff9d9d5-ee3d-d852-100d-e90a9042d60b",
 "patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a",
 "resource_type": "Condition", "date": "2011-03-08",
 "text": "Condition: Essential hypertension (disorder), status active, onset 2011-03-08",
 "source_ids": ["bff9d9d5-ee3d-d852-100d-e90a9042d60b"],
 "dataset": "synthea-boston-v2-demo"}
```

## 4. Index: the row in pgvector

```bash
docker compose exec -T postgres psql -U postgres -d ehr_db -c "
  SELECT id, patient_id, resource_type, date, dataset, vector_dims(embedding) AS dims
  FROM chunks WHERE id = 'bff9d9d5-ee3d-d852-100d-e90a9042d60b';"
```

| id | patient_id | resource_type | date | dataset | dims |
|---|---|---|---|---|---|
| bff9d9d5-ee3d-d852-100d-e90a9042d60b | bff9d9d5-ee3d-d852-9c67-36d8361a4a4a | Condition | 2011-03-08 | synthea-boston-v2-demo | 384 |

The chunk is stored once, with a 384-dimension MiniLM embedding.

## 5. Retrieve: vector search for a patient question

```bash
docker compose exec -T app python -m cli.ingest search --patient Rosario \
  --dataset synthea-boston-v2-demo --k 5 "Do I have high blood pressure?"
```

The hypertension chunk is the **first** result:

| Rank | Chunk | Distance |
|---|---|---|
| 1 | `Condition/bff9d9d5-ee3d-d852-100d-e90a9042d60b` | 0.496 |
| 2 | `ObservationSeries/series:…:systolic-blood-pressure` (10 readings, 2017–2026) | 0.554 |
| 3 | `ObservationSeries/series:…:diastolic-blood-pressure` (10 readings, 2017–2026) | 0.557 |
| 4 | `Observation/bff9d9d5-ee3d-d852-4d8f-50dceb219011` (2018-04-17) | 0.583 |
| 5 | `Observation/bff9d9d5-ee3d-d852-81b2-f472580d3101` (2017-04-11) | 0.594 |

## 6. Answer: the agent, through the API

```bash
curl -s -X POST http://localhost:8000/api/v1/agent/ask \
  -H 'Content-Type: application/json' \
  -d '{"patient_id": "bff9d9d5-ee3d-d852-9c67-36d8361a4a4a",
       "messages": [{"role": "user", "content": "Do I have high blood pressure?"}]}'
```

HTTP 200 in 12.9 s. The full response:

```json
{
  "response": "Based on your medical records, here are your most recent blood pressure readings:\n\n*   **May 21, 2024:** 131/89 mmHg [Observation/bff9d9d5-ee3d-d852-99b6-84332d264b17]\n*   **May 16, 2023:** 125/88 mmHg [Observation/bff9d9d5-ee3d-d852-55f3-8e15f626efcd]\n*   **May 10, 2022:** 125/92 mmHg [Observation/bff9d9d5-ee3d-d852-85a1-376eedf8dce7]\n\nBlood pressure is measured using two numbers: **systolic** (the top number, which measures the pressure in your arteries when your heart beats) and **diastolic** (the bottom number, which measures the pressure in your arteries when your heart rests between beats).\n\nWhether these numbers are considered \"high\" depends on various factors, including your overall health and individual risk factors. Because medical guidelines for blood pressure can be complex, I recommend sharing these results with your healthcare provider to discuss what they mean for you and whether any action is needed."
}
```

## Result

**What works**

- The same ID is in the input bundle, in HAPI, in the chunk file and in pgvector (stages 1–4).
- Retrieval ranks the right record first (stage 5).
- The three readings in the answer are correct, and each one cites a real `Observation`.

**What fails**

- The answer does not mention the diagnosis. The record says the patient has active essential
  hypertension since 2011, and retrieval ranked that record first. The answer does not cite it.
- The answer calls the May 2024 reading the most recent. The record also has readings from
  2025-05-27 (124/86 mmHg) and 2026-06-02 (121/89 mmHg).
- We cannot see which tools the agent called, or what they returned. The app does not log agent
  runs.

These failures are in the answer step, not in the data pipeline. Parts of the design that are not
built yet but which are supposed to address this: a citation gate, Veracity Checker,
and logs of each agent run. See [`ARCHITECTURE.md`](ARCHITECTURE.md#known-gaps).

The agent uses an LLM, so the wording and the errors can change between runs. This page shows one
run, not the best of several.
