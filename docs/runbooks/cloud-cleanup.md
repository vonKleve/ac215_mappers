# Clean up MAP on Google Cloud

This runbook stops or removes MAP in project `ac215-map`, in four levels from lightest to final, then lists what Pulumi doesn't manage and has to be removed by hand. Pick the lightest level that does the job. Run the commands from `infra/` with the stack `dev`, unless a step says otherwise.

| Level | What goes | What still bills | How to get it back |
|---|---|---|---|
| [1. Pause](#1-pause) | Nothing: Cloud SQL and the HAPI VM stop, the frontend closes, the cluster's pods go to 0 | Disks, images, secrets, the reserved static IP: less than $10 a month | `pulumi config set paused false && pulumi up` |
| [2. Remove the Kubernetes setup](#2-remove-the-kubernetes-setup) | The GKE cluster, everything deployed in it, the static IP, the cluster's address ranges | The Cloud Run stack as before | The Kubernetes runbook again |
| [3. Tear down](#3-tear-down) | Everything `pulumi up` created, the database and the uploaded files included | The state bucket and the KMS key: a few cents a month | [cloud.md](cloud.md), steps 3 to 5 |
| [4. Delete the project](#4-delete-the-project) | Everything, Pulumi's state included | Nothing | `gcloud projects undelete ac215-map` within 30 days |

## Before you start

1. Sign in as in [cloud.md](cloud.md), step 1, then run `pulumi login gs://ac215-map-pulumi` and `cd infra && pulumi stack select dev`.
2. Make sure Docker is running, because every `pulumi up` also checks the images.
3. Once the cluster exists, put `kubectl` and `gke-gcloud-auth-plugin` on your PATH: Pulumi needs the plugin to change anything inside the cluster. With Homebrew's Google Cloud SDK they are in `/opt/homebrew/share/google-cloud-sdk/bin`.
4. See what exists now with the commands in [Check that nothing bills](#check-that-nothing-bills).

## 1. Pause

```bash
pulumi config set paused true && pulumi up    # pause
pulumi config set paused false && pulumi up   # resume; about 10 minutes, so start 15 before a demo
```

Pausing stops Cloud SQL and the HAPI VM, sets every Deployment in the cluster to 0 replicas and deletes the Ingress, so the address stops answering. The cluster itself stays, and Autopilot bills nothing for a cluster without pods.

What still bills: the disks of Cloud SQL and the VM, the images, the secrets, and the static IP `map-frontend-ip`. A reserved IP that nothing uses costs about $7 a month, the largest item while paused.

## 2. Remove the Kubernetes setup

This brings MAP back to its Cloud Run setup. The order matters: the cluster uses the subnet's `pods` and `services` ranges, so it must go before the ranges, and its deletion protection must be off before Pulumi can delete it.

1. Delete the cluster and everything deployed through it. `--target-dependents` takes the Kubernetes provider and every resource in the cluster along, so the Ingress's load balancer is removed before the cluster.

   ```bash
   URN=urn:pulumi:dev::map-infra::gcp:container/cluster:Cluster::map-gke
   pulumi config set protect false
   pulumi up --target "$URN"                            # turns off only the cluster's deletion protection
   pulumi destroy --target "$URN" --target-dependents   # takes about 10 minutes
   pulumi config set protect true
   ```

2. Remove the Kubernetes code, then deploy. Before the migration is merged, switch to `master` (`git switch master`); after it, revert its commits on a new branch. Reverting the cutover commit brings back the Cloud Run `frontend` at its old address. Then:

   ```bash
   pulumi up   # deletes the static IP and removes the subnet's two ranges
   ```

3. Remove the cluster's context from your machine ([local-cleanup.md](local-cleanup.md), level 5).

The Kubernetes Engine API stays enabled; an enabled API costs nothing.

## 3. Tear down

Teardown deletes everything `pulumi up` created: the cluster and its load balancer, Cloud Run, Cloud SQL with its data, the HAPI VM, the buckets with their files, the secrets, the images and the network. It keeps the project, the state bucket, the KMS key and the enabled APIs, so [cloud.md](cloud.md) steps 3 to 5 can redeploy into the same project.

```bash
pulumi config set paused false && pulumi up   # only if the stack is paused
pulumi config set protect false
pulumi up                                     # turns off deletion protection, lets destroy empty the buckets
pulumi destroy
pulumi config set protect true                # the next deploy is protected again
```

Each command is safe to rerun. If `pulumi destroy` stops partway, run it again.

- It stops on the `map-vpc-*` network or `map-psa-range-*` because Cloud SQL's peering still uses it: delete the peering with `gcloud compute networks peerings delete servicenetworking-googleapis-com --network <the map-vpc-* network>`, then run `pulumi destroy` again.
- It stops on the network because GKE left firewall rules or network endpoint groups behind: delete the ones the checks below list, then run `pulumi destroy` again.

## 4. Delete the project

```bash
gcloud projects delete ac215-map
```

This shuts down every resource and Pulumi's state with it, and billing stops. For 30 days `gcloud projects undelete ac215-map` restores the project; after that it is gone, and its ID can never be used again. Data outside the project stays where it is: the W&B runs, the DVC bucket in a teammate's project, and the code on GitHub.

## Not managed by Pulumi

Pulumi neither created nor deletes these. Remove each when its "When" comes.

| Item | Remove with | When |
|---|---|---|
| The teaching staff's access: Viewer on the project, invoker on `app` | `gcloud projects remove-iam-policy-binding ac215-map --member=user:<tf-email> --role=roles/viewer` and `gcloud run services remove-iam-policy-binding app --region us-east1 --member=user:<tf-email> --role=roles/run.invoker` | After grading |
| The unused secret `gemini-api-key` | Revoke the key in Google AI Studio, then `gcloud secrets delete gemini-api-key --project ac215-map` | Any time: nothing reads it |
| GitHub's deploy access, if Kubernetes runbook step 8 was done | `gcloud iam workload-identity-pools delete github --location=global --project ac215-map` and `gcloud iam service-accounts delete map-deployer@ac215-map.iam.gserviceaccount.com` | When deploys from GitHub should stop |
| The unused `default` network | `gcloud compute firewall-rules delete default-allow-internal`, then `gcloud compute networks delete default` | Any time |
| The Editor role of the default Compute Engine account | `gcloud projects remove-iam-policy-binding ac215-map --member=serviceAccount:271893844636-compute@developer.gserviceaccount.com --role=roles/editor` | Once the GKE nodes' own roles are deployed (`gke.py`, Kubernetes runbook step 4); before that, the nodes pull images through this role. Every other MAP workload runs as its own account |
| The state bucket and the KMS key | `gcloud storage rm -r gs://ac215-map-pulumi`; a KMS key cannot be deleted, so destroy its versions: `gcloud kms keys versions destroy 1 --key state --keyring pulumi --location us-east1` | Last, after a teardown |
| A former owner's account | `gcloud projects remove-iam-policy-binding ac215-map --member=user:<old account> --role=roles/owner` | After a handover |
| Billing | In the Billing console: a budget alert on the billing account in use. The free trial ends on 4 March 2027 and stops the resources unless the account is upgraded | Check before the trial ends |

## Check that nothing bills

```bash
gcloud container clusters list --project ac215-map
gcloud run services list --region us-east1 --project ac215-map
gcloud run jobs list --region us-east1 --project ac215-map
gcloud sql instances list --project ac215-map
gcloud compute instances list --project ac215-map
gcloud compute disks list --project ac215-map
gcloud compute addresses list --project ac215-map
# load balancer pieces that an Ingress creates, and GKE's leftovers
gcloud compute forwarding-rules list --project ac215-map
gcloud compute backend-services list --project ac215-map
gcloud compute network-endpoint-groups list --project ac215-map
gcloud compute ssl-certificates list --project ac215-map
gcloud compute firewall-rules list --project ac215-map --filter="name~^(gke-|k8s)"
gcloud storage buckets list --project ac215-map
gcloud artifacts repositories list --project ac215-map
```

Each list should hold only what the chosen level keeps. A day later, the billing report shows what the project still costs: Billing, Reports, filtered to `ac215-map`.
