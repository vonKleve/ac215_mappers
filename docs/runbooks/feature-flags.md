# Switch a feature flag

Three flags turn MAP's features on and off without a deploy. They live in one JSON file in the config bucket, and every `app` instance reads it again within 30 seconds of a change. Run every command from `infra/`.

| Flag | Default | When changed |
|---|---|---|
| `chat` | `true` | `false`: `POST /api/v1/me/ask` answers 503 `feature_paused`, "Chat is paused. Try again later." |
| `signup` | `true` | `false`: `POST /api/v1/patients` answers 503 `feature_paused`, "Sign-up is closed right now. Try again later." |
| `daily_question_limit` | `DAILY_QUESTION_LIMIT` in `infra/env/app.yaml` (1000) | Once this many questions have been asked on a UTC day, `POST /api/v1/me/ask` answers 429 `daily_limit` until the next day. `0` stops all questions. |

## Before you start

- You need the gcloud CLI, signed in with an account that may write to the config bucket, such as a project Owner or Editor. `map-app` can only read the file, so `app` never changes it.
- The stack must be deployed: `pulumi stack output feature_flags` prints the file's address.

## Switch a flag

1. Get the file's address:

   ```bash
   FLAGS=$(pulumi stack output feature_flags)   # gs://PROJECT-app-config/flags.json
   ```

2. Look at what is set now:

   ```bash
   gcloud storage cat "$FLAGS"
   ```

   "matched no objects" means there is no file, so every flag is at its default.

3. Write the file with every flag you want away from its default. The upload replaces the whole file, so a flag you leave out goes back to its default. For example, to close sign-up while chat was already paused, keep `chat` in the file:

   ```bash
   echo '{"chat": false, "signup": false}' | gcloud storage cp - "$FLAGS"
   ```

   More examples:

   ```bash
   echo '{"signup": false}' | gcloud storage cp - "$FLAGS"                # close sign-up only
   echo '{"chat": false}' | gcloud storage cp - "$FLAGS"                  # pause chat only
   echo '{"daily_question_limit": 200}' | gcloud storage cp - "$FLAGS"    # lower today's limit
   ```

   Write `true` and `false` without quotes, and the limit as a whole number of 0 or more. Any other key or type makes `app` ignore the whole file (step 7).

4. Read the file back and check it is what you meant:

   ```bash
   gcloud storage cat "$FLAGS"
   ```

5. Wait 30 seconds. Each instance keeps its copy of the flags for at most that long, then reads the file again at the next request that needs a flag.

6. Call the API through the proxy from [cloud.md, step 6](cloud.md#6-check-that-it-works) (`gcloud run services proxy app --region REGION --port 8090`). These calls change no data, whatever the flags are, and they make `app` read the file:

   ```bash
   API=http://localhost:8090
   # signup: 503 feature_paused when off; 422 (missing fields) when on
   curl -s -w ' %{http_code}\n' -H 'Content-Type: application/json' -d '{}' $API/api/v1/patients
   # chat: 503 feature_paused when off; 401 (no session) when on
   curl -s -w ' %{http_code}\n' -H 'Content-Type: application/json' \
     -d '{"messages": [{"role": "user", "content": "hi"}]}' $API/api/v1/me/ask
   ```

   The daily limit has no such call: step 7 is its check.

7. Check the log. Each instance logs the flags it uses when they change:

   ```bash
   gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="app" AND jsonPayload.event="feature_flags_changed"' \
     --freshness 10m --limit 5 --format='value(timestamp, jsonPayload.message)'
   ```

   A line such as `feature flags: chat=True signup=False daily_question_limit=1000` is the new state. An instance that starts later logs the flags too, so one line per instance is normal. No new line after step 6 means `app` ignored the file; this query shows why:

   ```bash
   gcloud logging read 'resource.type="cloud_run_revision" AND resource.labels.service_name="app" AND jsonPayload.event="feature_flags_unreadable"' \
     --freshness 10m --limit 5 --format='value(timestamp, jsonPayload.message)'
   ```

## Undo a change

Go back to the defaults by deleting the file:

```bash
gcloud storage rm "$FLAGS"
```

Or restore an earlier version. The bucket keeps every version of the file:

```bash
gcloud storage ls -a "$FLAGS"                         # each version ends in #GENERATION
gcloud storage cat "$FLAGS#GENERATION"                # check its content
gcloud storage cp "$FLAGS#GENERATION" "$FLAGS"        # make it the current file
```

Then do steps 5 to 7 again.

## Change the default daily limit

The `daily_question_limit` flag overrides the default only while the file sets it. To change the default itself, edit `DAILY_QUESTION_LIMIT` in `infra/env/app.yaml` and run `pulumi up` ([cloud.md, step 3](cloud.md#3-deploy)).

## If something fails

| Symptom | Cause and fix |
|---|---|
| `gcloud storage cp` fails with 403 | Your account can't write to the bucket. Use a project Owner or Editor account. |
| The file is right, but after 30 seconds `app` behaves as before, and step 7 shows `feature_flags_unreadable` | The file has an unknown key, a quoted `"false"`, a negative or decimal limit, or broken JSON. `app` keeps its last good flags. Fix the file and upload it again. |
| A flag you set earlier is back at its default | The last upload left it out: each upload replaces the whole file. Upload all the flags you want together. |

## On the local stack

Compose reads the flags from a local file instead of the bucket:

1. Uncomment `FEATURE_FLAGS=/app/data/flags.json` in `backend/.env.local-docker`.
2. Restart `app`: `docker compose up -d app`.
3. Write the file. `./data` is mounted at `/app/data`, so `app` sees each edit within 30 seconds:

   ```bash
   echo '{"chat": false}' > data/flags.json
   ```

4. Use the app (open the chat or sign-up), then check the change in the log: `docker compose logs app | grep feature_flags`.
5. Delete `data/flags.json` to go back to the defaults.
