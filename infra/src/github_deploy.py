"""How GitHub Actions deploys the stack (.github/workflows/cd.yml) without a key file.

Each GitHub Actions run can get a token, signed by GitHub, that names its repository, workflow and
branch. Workload Identity Federation trades that token for a short-lived Google token of the service
account map-deployer, only when the provider's condition holds: this repository (by its ID, so a
repository re-created under the same name doesn't match), the workflow cd.yml, on master. A pull
request, another workflow, another branch or a fork gets nothing.

map-deployer runs `pulumi up`, so it may change everything the stack manages, IAM included: in effect
about what a project Owner can do. Who can use it is decided by the condition and by who may merge to
master. Its roles are listed here, one per kind of resource in the stack, so a new kind of resource
needs a new role here, in a reviewed change.

`protect` keeps the pool, the provider and the account from being deleted, as it keeps Cloud SQL:
Google holds a deleted pool's ID for 30 days, so a pool deleted by mistake could not be made again
under its name, and CD would stop until then.

Read-only CI has a pool of its own, `github-ci` (end of this file): ci.yml, on any branch or pull
request, may act as map-dvc-reader, which has no role in the project and only reads the DVC bucket
(granted on that bucket by hand: it is in another project, see infra/README.md). It can't be a
second provider in `github`: map-deployer admits every token of that pool that names this
repository, so a provider there for ci.yml would let any pull request deploy.
"""
import pulumi
import pulumi_gcp as gcp

from apis import apis
from config import project, protect, region

GITHUB_REPOSITORY = "vonKleve/ac215_mappers"
GITHUB_REPOSITORY_ID = "1378504992"   # gh api repos/vonKleve/ac215_mappers -q .id
DEPLOY_BRANCH = "refs/heads/master"
DEPLOY_WORKFLOW = f"{GITHUB_REPOSITORY}/.github/workflows/cd.yml@{DEPLOY_BRANCH}"
CI_WORKFLOW = f"{GITHUB_REPOSITORY}/.github/workflows/ci.yml"   # any branch: @refs/heads/... or @refs/pull/...
# The KMS key that encrypts the stack's secrets (secretsprovider in Pulumi.dev.yaml). It was made by
# hand with the state bucket (docs/runbooks/cloud.md, step 2), so it is not in the stack
STATE_KEY = f"projects/{project}/locations/{region}/keyRings/pulumi/cryptoKeys/state"

# What map-deployer may do in the project, and the modules that need each role
DEPLOY_ROLES = [
    "roles/serviceusage.serviceUsageAdmin",    # apis.py
    "roles/compute.admin",                     # network.py, hapi_vm.py, the frontend's static IP
    "roles/servicenetworking.networksAdmin",   # network.py: the peering for Cloud SQL
    "roles/cloudsql.admin",                    # database.py
    "roles/secretmanager.admin",               # secret_store.py; CD's checks read the two login passwords
    "roles/storage.admin",                     # storage.py's buckets, and the state in gs://ac215-map-pulumi
    "roles/artifactregistry.admin",            # storage.py's registry, the image pushes, CD's commit tags
    "roles/run.admin",                         # cloud_run.py
    "roles/container.admin",                   # gke.py and everything in the cluster (k8s_*.py)
    "roles/iam.serviceAccountAdmin",           # service_accounts.py, and who may act as each account
    "roles/iam.serviceAccountUser",            # to run Cloud Run, the VM and the pods as their accounts
    "roles/resourcemanager.projectIamAdmin",   # the project-wide grants (gcp.projects.IAMMember)
    "roles/iam.workloadIdentityPoolAdmin",     # this file's pools and providers
    "roles/aiplatform.user",                   # CD's ML flow: submits the evaluation pipeline (Vertex AI)
]

kept = pulumi.ResourceOptions(depends_on=apis, protect=protect)

github_pool = gcp.iam.WorkloadIdentityPool(
    "github-pool",
    workload_identity_pool_id="github",
    display_name="GitHub Actions",
    description="CD of MAP from GitHub Actions (.github/workflows/cd.yml)",
    opts=kept,
)

github_provider = gcp.iam.WorkloadIdentityPoolProvider(
    "github-provider",
    workload_identity_pool_id=github_pool.workload_identity_pool_id,
    workload_identity_pool_provider_id="ac215-mappers",
    display_name="ac215_mappers, cd.yml on master",
    attribute_mapping={
        "google.subject": "assertion.sub",
        "attribute.repository_id": "assertion.repository_id",
        "attribute.workflow_ref": "assertion.workflow_ref",
    },
    attribute_condition=(f"assertion.repository_id == '{GITHUB_REPOSITORY_ID}'"
                         f" && assertion.workflow_ref == '{DEPLOY_WORKFLOW}'"
                         f" && assertion.ref == '{DEPLOY_BRANCH}'"),
    oidc={"issuer_uri": "https://token.actions.githubusercontent.com"},
    opts=kept,
)

deploy_account = gcp.serviceaccount.Account(
    "map-deployer",
    account_id="map-deployer",
    display_name="MAP CD from GitHub Actions (cd.yml)",
    opts=kept,
)

# A token from the provider may act as map-deployer; the provider admits only cd.yml on master
gcp.serviceaccount.IAMMember(
    "github-acts-as-deployer",
    service_account_id=deploy_account.name,
    role="roles/iam.workloadIdentityUser",
    member=github_pool.name.apply(
        lambda pool: f"principalSet://iam.googleapis.com/{pool}/attribute.repository_id/{GITHUB_REPOSITORY_ID}"),
)

deploy_access = [
    gcp.projects.IAMMember(f"deployer-{role.removeprefix('roles/').replace('.', '-')}", project=project,
                           role=role, member=deploy_account.member)
    for role in DEPLOY_ROLES
]

# Reads and writes the stack's secrets. map-deployer is no KMS admin, so a change to this grant
# fails in CD, and an Owner applies it with `pulumi up` from a laptop
gcp.kms.CryptoKeyIAMMember(
    "deployer-uses-state-key",
    crypto_key_id=STATE_KEY,
    role="roles/cloudkms.cryptoKeyEncrypterDecrypter",
    member=deploy_account.member,
)

# ------- read-only CI: ci.yml's DVC check -------
# Its own pool, so its tokens can never act as map-deployer (see the docstring)

ci_pool = gcp.iam.WorkloadIdentityPool(
    "github-ci-pool",
    workload_identity_pool_id="github-ci",
    display_name="GitHub Actions CI (read-only)",
    description="CI of MAP from GitHub Actions (.github/workflows/ci.yml): read-only checks",
    opts=kept,
)

ci_provider = gcp.iam.WorkloadIdentityPoolProvider(
    "github-ci-provider",
    workload_identity_pool_id=ci_pool.workload_identity_pool_id,
    workload_identity_pool_provider_id="ac215-mappers-ci",
    display_name="ac215_mappers, ci.yml, any ref",   # Google allows 32 characters at most
    attribute_mapping={
        "google.subject": "assertion.sub",
        "attribute.repository_id": "assertion.repository_id",
        "attribute.workflow_ref": "assertion.workflow_ref",
    },
    attribute_condition=(f"assertion.repository_id == '{GITHUB_REPOSITORY_ID}'"
                         f" && assertion.workflow_ref.startsWith('{CI_WORKFLOW}@')"),
    oidc={"issuer_uri": "https://token.actions.githubusercontent.com"},
    opts=kept,
)

# Reads gs://map-ac215-dvc, DVC's remote, and nothing else: the bucket is in another project, so
# its owner grants roles/storage.objectViewer on it by hand (infra/README.md). No role here
dvc_reader = gcp.serviceaccount.Account(
    "map-dvc-reader",
    account_id="map-dvc-reader",
    display_name="MAP CI: reads the DVC bucket (ci.yml, job dvc)",
    opts=kept,
)

gcp.serviceaccount.IAMMember(
    "github-ci-acts-as-dvc-reader",
    service_account_id=dvc_reader.name,
    role="roles/iam.workloadIdentityUser",
    member=ci_pool.name.apply(
        lambda pool: f"principalSet://iam.googleapis.com/{pool}/attribute.repository_id/{GITHUB_REPOSITORY_ID}"),
)
