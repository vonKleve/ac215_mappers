"""MAP on Google Cloud: `pulumi up` creates or updates all of it, from the network to the app
service on Cloud Run. One module per part, each creating its resources when imported:

    config.py            the stack's settings (Pulumi.dev.yaml)
    datasets.py          which dataset each copy of app serves: live in the cluster, candidate on Cloud Run
    apis.py              the Google APIs to enable
    network.py           the VPC, its subnet, the peering for Cloud SQL, the firewall
    database.py          Cloud SQL, its databases and users
    secret_store.py      the secrets in Secret Manager
    storage.py           Artifact Registry and the buckets, including the config bucket
    service_accounts.py  one service account per workload, and what each may read
    images.py            the app, ingestion, frontend, HAPI and evaluation images, built and pushed
    hapi_vm.py           the HAPI VM
    cloud_run.py         the app service and the ingestion job, for the evaluation pipeline
    gke.py               the GKE Autopilot cluster, the frontend's static IP, the Kubernetes provider
    k8s_base.py          in the cluster: the namespace, the Kubernetes accounts, app's ConfigMap and Secret
    k8s_app.py           in the cluster: app's Deployment, its Service and its autoscaler
    k8s_frontend.py      in the cluster: frontend's Deployment and its Service
    k8s_ingress.py       in the cluster: the public HTTPS entry and the NetworkPolicy that keeps app private
    k8s_ingestion.py     in the cluster: the ingestion job's template, a suspended CronJob
    github_deploy.py     how GitHub Actions deploys: Workload Identity Federation and map-deployer
"""
import pulumi

from cloud_run import app_service, feature_flags, ingestion_job
from config import paused, project, region
from database import database
from datasets import candidate, live
from github_deploy import ci_provider, deploy_account, dvc_reader, github_provider
from gke import cluster, frontend_ip
from hapi_vm import fhir_server_url
from images import app_image, evaluation_image, frontend_image, git_commit, ingestion_image
from k8s_app import app_deployment
from k8s_base import namespace
from k8s_ingress import hostname
from k8s_ingestion import ingestion_cronjob
from network import network, subnet
from service_accounts import app_sa, hapi_sa, ingestion_sa, pipeline_sa
from storage import data_bucket, pipeline_bucket, registry_url

# ------- outputs -------
# analogous to CloudFormation outputs. The evaluation pipeline's `submit` reads them

pulumi.export("project", project)
pulumi.export("region", region)
pulumi.export("app_url", app_service.uri)
pulumi.export("evaluation_image", evaluation_image.ref)
pulumi.export("ingestion_job", ingestion_job.name)
pulumi.export("network", network.name)
pulumi.export("subnet", subnet.name)
pulumi.export("registry", registry_url)
pulumi.export("db_instance", database.name)
pulumi.export("db_private_ip", database.private_ip_address)
pulumi.export("data_bundles_bucket", data_bucket.name)
pulumi.export("pipeline_bucket", pipeline_bucket.name)
pulumi.export("feature_flags", feature_flags)
pulumi.export("app_service_account", app_sa.email)
pulumi.export("ingestion_service_account", ingestion_sa.email)
pulumi.export("pipeline_service_account", pipeline_sa.email)
pulumi.export("hapi_service_account", hapi_sa.email)
pulumi.export("fhir_server_url", fhir_server_url)
pulumi.export("gke_cluster", cluster.name)
pulumi.export("frontend_ip", frontend_ip.address)
pulumi.export("k8s_namespace", namespace.metadata.name)
pulumi.export("k8s_app_deployment", app_deployment.metadata.name)
pulumi.export("k8s_ingestion_cronjob", ingestion_cronjob.metadata.name)
# the chat, served by frontend in the cluster
pulumi.export("frontend_url", pulumi.Output.concat("https://", hostname))
# CD (.github/workflows/cd.yml) reads these: whether the stack is paused, which commit and images it
# runs, and where GitHub Actions signs in
pulumi.export("paused", paused)
pulumi.export("commit", git_commit())
pulumi.export("app_image", app_image.ref)
pulumi.export("ingestion_image", ingestion_image.ref)
pulumi.export("frontend_image", frontend_image.ref)
pulumi.export("github_workload_identity_provider", github_provider.name)
pulumi.export("deploy_service_account", deploy_account.email)
# ci.yml's read-only sign-in, for its DVC check: the repository variables GCP_CI_WORKLOAD_IDENTITY_PROVIDER
# and GCP_DVC_READER_SERVICE_ACCOUNT (infra/README.md)
pulumi.export("ci_workload_identity_provider", ci_provider.name)
pulumi.export("dvc_reader_service_account", dvc_reader.email)
# The datasets (env/datasets.yaml): CD's ML flow evaluates the candidate when it isn't live, and the
# pipeline reads the candidate's patient files from its folder in the bundles bucket
pulumi.export("live_dataset", live.name)
pulumi.export("candidate_dataset", candidate.name)
pulumi.export("candidate_folder", candidate.folder)
