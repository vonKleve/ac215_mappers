"""The Google APIs MAP uses. Resources that need one wait for all of them (after_apis)."""
import pulumi
import pulumi_gcp as gcp

# GCP 'particularity': enable GCP services via enabling it's APIs
apis = [
    gcp.projects.Service(api, service=f"{api}.googleapis.com", disable_on_destroy=False)
    for api in [ "cloudresourcemanager", "iam", "compute", "run", "sqladmin", "servicenetworking",
                "artifactregistry", "secretmanager", "aiplatform", "logging", "cloudtrace", "container",
                # CD signs in through Workload Identity Federation (github_deploy.py)
                "sts", "iamcredentials" ]
]
after_apis = pulumi.ResourceOptions(depends_on=apis)
