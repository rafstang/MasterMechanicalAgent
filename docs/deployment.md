# Cloud Run deployment

This repository can deploy the CopilotKit stack (FastAPI AG-UI backend + Next.js frontend) to Google Cloud Run in two ways:

1. **GitHub Actions CD** (recommended once Workload Identity is configured): [`.github/workflows/deploy-cloud-run.yml`](../.github/workflows/deploy-cloud-run.yml)
2. **Local bash fallback**: [`scripts/deploy-copilotkit-cloud-run.sh`](../scripts/deploy-copilotkit-cloud-run.sh) and [`scripts/deploy.sh`](../scripts/deploy.sh)

The GitHub Actions pipeline authenticates with **Workload Identity Federation (OIDC)**. It does not use a static service-account JSON key. Images are built on the runner, scanned with **Trivy**, and deployed only after the scan passes. Production deploys use the GitHub Environment `production`, so you can require reviewers in **Settings → Environments**.

The CD workflow runs on pushes to `main` and on **workflow_dispatch**. It does **not** run on pull requests.

## What the pipeline deploys

| Image | Dockerfile | Default Cloud Run service (production) | Default Cloud Run service (staging) |
|-------|------------|----------------------------------------|-------------------------------------|
| AG-UI FastAPI backend | [`Dockerfile`](../Dockerfile) | `mastermechanical-ag-ui` | `mastermechanical-ag-ui-staging` |
| Next.js frontend | [`frontend/Dockerfile`](../frontend/Dockerfile) | `mastermechanical-web` | `mastermechanical-web-staging` |

Override service names with the optional GitHub variables `BACKEND_SERVICE` and `FRONTEND_SERVICE`.

Pushes to `main` deploy **production**. Manual runs can target `staging` or `production`, and can set **dry_run** to build and scan without pushing or deploying.

## One-time Google Cloud setup

Run these commands from a workstation with `gcloud` authenticated as a project owner or IAM admin. Replace values only if you use a different project, region, or repository name.

```bash
export PROJECT_ID=mastermechanical
export REGION=us-central1
export REPO=rafstang/MasterMechanicalAgent
export POOL_ID=github-actions
export PROVIDER_ID=mastermechanical-github
export DEPLOY_SA=github-cloud-run-deploy
export ARTIFACT_REPOSITORY=mastermechanical

gcloud config set project "${PROJECT_ID}"
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"
```

### 1. Enable APIs

```bash
gcloud services enable \
  iam.googleapis.com \
  iamcredentials.googleapis.com \
  cloudresourcemanager.googleapis.com \
  sts.googleapis.com \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  secretmanager.googleapis.com \
  --project="${PROJECT_ID}"
```

### 2. Create the Artifact Registry repository

```bash
gcloud artifacts repositories create "${ARTIFACT_REPOSITORY}" \
  --repository-format=docker \
  --location="${REGION}" \
  --description="Master Mechanical Cloud Run images" \
  --project="${PROJECT_ID}"
```

### 3. Create the deploy service account

```bash
gcloud iam service-accounts create "${DEPLOY_SA}" \
  --display-name="GitHub Actions Cloud Run deploy" \
  --project="${PROJECT_ID}"

DEPLOY_SA_EMAIL="${DEPLOY_SA}@${PROJECT_ID}.iam.gserviceaccount.com"
```

Grant the minimum roles needed to push images and update the two Cloud Run services:

```bash
gcloud artifacts repositories add-iam-policy-binding "${ARTIFACT_REPOSITORY}" \
  --location="${REGION}" \
  --project="${PROJECT_ID}" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/artifactregistry.writer"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/run.admin"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/iam.serviceAccountUser"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${DEPLOY_SA_EMAIL}" \
  --role="roles/secretmanager.secretAccessor"
```

`roles/run.admin` lets the workflow deploy Cloud Run services. `roles/iam.serviceAccountUser` lets it attach the Cloud Run runtime service account. `roles/secretmanager.secretAccessor` is required because the backend deploy mounts Secret Manager secret `GOOGLE_API_KEY` as `GOOGLE_GENAI_API_KEY`.

The Cloud Run **runtime** identity (typically `PROJECT_NUMBER-compute@developer.gserviceaccount.com`) still needs BigQuery access as described in the README.

### 4. Create the Workload Identity Pool and GitHub OIDC provider

Restrict the provider to this repository so tokens from other GitHub repos cannot impersonate the deploy service account.

```bash
gcloud iam workload-identity-pools create "${POOL_ID}" \
  --location="global" \
  --display-name="GitHub Actions" \
  --project="${PROJECT_ID}"

gcloud iam workload-identity-pools providers create-oidc "${PROVIDER_ID}" \
  --location="global" \
  --workload-identity-pool="${POOL_ID}" \
  --display-name="rafstang/MasterMechanicalAgent" \
  --issuer-uri="https://token.actions.githubusercontent.com" \
  --attribute-mapping="google.subject=assertion.sub,attribute.actor=assertion.actor,attribute.repository=assertion.repository,attribute.ref=assertion.ref" \
  --attribute-condition="assertion.repository=='${REPO}'" \
  --project="${PROJECT_ID}"
```

Allow GitHub Actions from this repository to impersonate the deploy service account:

```bash
gcloud iam service-accounts add-iam-policy-binding "${DEPLOY_SA_EMAIL}" \
  --project="${PROJECT_ID}" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/${PROJECT_NUMBER}/locations/global/workloadIdentityPools/${POOL_ID}/attribute.repository/${REPO}"
```

Print the provider resource name; you will paste it into GitHub as `GCP_WORKLOAD_IDENTITY_PROVIDER`:

```bash
gcloud iam workload-identity-pools providers describe "${PROVIDER_ID}" \
  --location="global" \
  --workload-identity-pool="${POOL_ID}" \
  --project="${PROJECT_ID}" \
  --format="value(name)"
```

The value looks like:

```text
projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/github-actions/providers/mastermechanical-github
```

## GitHub repository configuration

### Environments

1. Open **Settings → Environments**.
2. Create `production` and `staging`.
3. On `production`, enable **Required reviewers** and add yourself. Optional: restrict deployment branches to `main`.

The deploy job sets `environment:` to `production` or `staging`, so a required reviewer on `production` gates live deploys.

### Variables

Add these as **repository variables** (or as environment variables on both `staging` and `production`):

| Variable | Example |
|----------|---------|
| `GCP_WORKLOAD_IDENTITY_PROVIDER` | `projects/PROJECT_NUMBER/locations/global/workloadIdentityPools/github-actions/providers/mastermechanical-github` |
| `GCP_SERVICE_ACCOUNT` | `github-cloud-run-deploy@mastermechanical.iam.gserviceaccount.com` |
| `GCP_PROJECT_ID` | `mastermechanical` |
| `GCP_REGION` | `us-central1` |

Optional overrides:

| Variable | Default |
|----------|---------|
| `GCP_ARTIFACT_REPOSITORY` | `mastermechanical` |
| `BACKEND_SERVICE` | `mastermechanical-ag-ui` (production) or `mastermechanical-ag-ui-staging` |
| `FRONTEND_SERVICE` | `mastermechanical-web` (production) or `mastermechanical-web-staging` |

No service-account JSON secret is required.

### Runtime configuration (unchanged)

The workflow updates the container image. It does not replace Auth.js or invoker secrets. Keep these on the Cloud Run services (console or `gcloud run services update`):

**Backend (`mastermechanical-ag-ui`):**

- Secret Manager: `GOOGLE_API_KEY` mounted as `GOOGLE_GENAI_API_KEY` (the workflow re-applies this mapping)
- `AG_UI_INVOKER_SECRET` (required in production)
- `GOOGLE_CLOUD_PROJECT` / `GOOGLE_CLOUD_LOCATION` (the workflow sets these)

**Frontend (`mastermechanical-web`):**

- `AUTH_SECRET`, `AUTH_GOOGLE_ID`, `AUTH_GOOGLE_SECRET`
- `AUTH_URL` = frontend HTTPS URL
- `AG_UI_BACKEND_URL` = backend URL with a trailing slash
- `AG_UI_INVOKER_SECRET` (same value as the backend)

Do not set `AG_UI_ALLOW_UNAUTHENTICATED` on Cloud Run.

## Run the pipeline

After the one-time setup:

1. Merge to `main`, or open **Actions → Deploy Cloud Run → Run workflow**.
2. For a rehearsal, choose `staging` and enable **dry_run**. The job builds both images and fails on CRITICAL Trivy findings, then skips Artifact Registry and Cloud Run.
3. For a live staging deploy, choose `staging` with **dry_run** off.
4. Production deploys from `main` or from a manual **production** run wait on the `production` environment approval if you enabled required reviewers.

Trivy uploads SARIF results to GitHub code scanning and fails the workflow on CRITICAL CVEs (fixed or unfixed) before any deploy.

## Local bash fallback

Until the GitHub Actions path is verified in your project, the existing scripts still work and build from source with Cloud Build:

```bash
chmod +x scripts/deploy-copilotkit-cloud-run.sh
export PROJECT_ID=mastermechanical
export REGION=us-central1
./scripts/deploy-copilotkit-cloud-run.sh
```

For a single IAP-protected AG-UI service, use [`scripts/deploy.sh`](../scripts/deploy.sh). See the README Deployment section for IAP and OAuth follow-up.

## Pull request checks

Pull requests do not deploy. [`.github/workflows/security.yml`](../.github/workflows/security.yml) runs hadolint against `Dockerfile`, `Dockerfile.adk-web`, and `frontend/Dockerfile` so image definitions stay lint-clean without GCP credentials.
