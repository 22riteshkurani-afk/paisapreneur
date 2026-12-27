# Azure Deployment Setup Guide

This guide explains how to configure secure CI/CD deployments for **Paisapreneur** to Azure Container Registry (ACR) and Azure Foundry using `.github/workflows/azure-foundry-deploy.yml`.

## CI vs. Deployment Architecture

| Workflow | Trigger | Requires Azure Secrets? | Purpose |
| :--- | :--- | :--- | :--- |
| `.github/workflows/ci.yml` | `push` to `main`, `pull_request`, `workflow_call` | No | Runs backend dependency audit (`pip check`), `pytest -q`, frontend `npm ci && npm run build`, and a non-pushing Docker build check (`paisapreneur:ci`). |
| `.github/workflows/azure-foundry-deploy.yml` | `workflow_dispatch` only | Yes (all 4 required) | Reuses `ci.yml` as a gate (`ci-gate`), enforces production confirmation & GitHub Environment protections, validates secret structure, builds and pushes to ACR, and writes a deployment summary. |

Normal pushes and pull requests to `main` stay green even before Azure secrets are configured.

---

## Azure Prerequisites

1. An active **Azure subscription** where you can create resources and assign RBAC roles (Owner or User Access Administrator + Contributor).
2. A **Resource Group** dedicated to Paisapreneur (for example, `rg-paisapreneur-prod`).
3. An **Azure Container Registry (ACR)** inside that resource group.
4. *(Optional)* An **Azure Foundry** workspace/environment configured to pull container images from your ACR.
5. **Azure CLI** (`az`) installed locally and authenticated (`az login`).

Example resource creation (replace `<...>` with your real values):

```bash
az group create \
  --name "<RESOURCE_GROUP>" \
  --location "<AZURE_REGION>"

az acr create \
  --resource-group "<RESOURCE_GROUP>" \
  --name "<ACR_NAME>" \
  --sku Basic \
  --admin-enabled false
```

> **Note on `--admin-enabled`:** Keeping the ACR admin user disabled and using a scoped service principal (or RBAC token) is recommended for production security.

---

## Required GitHub Secrets

Configure all four secrets under:

**GitHub Repository → Settings → Secrets and variables → Actions**
*(Recommended: scope them separately inside GitHub **Environments** named `staging` and `production` rather than globally.)*

| Secret Name | Required | Description |
| :--- | :--- | :--- |
| `AZURE_CREDENTIALS` | Yes | Service principal JSON in the format accepted by `azure/login@v3` (`creds`). |
| `ACR_LOGIN_SERVER` | Yes | Registry hostname only (e.g., `<ACR_NAME>.azurecr.io`). Do **not** include `https://` or any path. |
| `ACR_USERNAME` | Yes | Username for ACR push authentication (service principal `appId` or scoped ACR token name). |
| `ACR_PASSWORD` | Yes | Password for ACR push authentication (service principal password or scoped ACR token password). |
| `FOUNDRY_WORKSPACE_ID` | No | Optional Azure Foundry workspace identifier checked for the deployment summary notice. |
| `FOUNDRY_ENVIRONMENT_ID` | No | Optional Azure Foundry environment identifier checked for the deployment summary notice. |

### 1. Creating `AZURE_CREDENTIALS`

Create a least-privilege service principal scoped strictly to your Paisapreneur resource group (do **not** grant Subscription-wide Owner):

```bash
SUBSCRIPTION_ID="$(az account show --query id -o tsv)"

az ad sp create-for-rbac \
  --name "sp-paisapreneur-github-deploy" \
  --role "Contributor" \
  --scopes "/subscriptions/${SUBSCRIPTION_ID}/resourceGroups/<RESOURCE_GROUP>" \
  --json-auth
```

Expected JSON keys validated by the workflow (do **not** commit this JSON to git):

```json
{
  "clientId": "<service-principal-app-id>",
  "clientSecret": "<service-principal-password>",
  "subscriptionId": "<azure-subscription-id>",
  "tenantId": "<azure-tenant-id>"
}
```

Paste the full JSON output from `--json-auth` into the `AZURE_CREDENTIALS` GitHub secret.

### 2. Configuring `ACR_LOGIN_SERVER`, `ACR_USERNAME`, and `ACR_PASSWORD`

Retrieve your ACR login server hostname:

```bash
az acr show \
  --name "<ACR_NAME>" \
  --query loginServer \
  -o tsv
```

Store that hostname (without `https://` or trailing `/`) as `ACR_LOGIN_SERVER`.

#### Recommended: Scoped ACR Pull/Push Token (Least Privilege)

Create a repository-scoped ACR token instead of enabling the global ACR admin account (requires ACR Standard/Premium SKU for scoped tokens; on Basic SKU, use a service principal with the `AcrPush` role instead):

```bash
az acr token create \
  --name "token-github-ci-push" \
  --registry "<ACR_NAME>" \
  --scope-map _repositories_push
```

Or assign `AcrPush` to the GitHub deploy service principal (works on **all** ACR SKUs, including Basic):

```bash
ACR_ID="$(az acr show --name "<ACR_NAME>" --query id -o tsv)"
SP_APP_ID="<clientId-from-AZURE_CREDENTIALS>"

az role assignment create \
  --assignee "${SP_APP_ID}" \
  --role "AcrPush" \
  --scope "${ACR_ID}"
```

- Set `ACR_USERNAME` to the token name (or the service principal `clientId`).
- Set `ACR_PASSWORD` to the generated token password (or the service principal `clientSecret`).

---

## GitHub Environment Protection (Recommended)

Before running production deployments, create two environments under **Settings → Environments**:

1. **`staging`** — optional reviewer; holds staging Azure/ACR secrets.
2. **`production`** — enable **Required reviewers**, restrict **Deployment branches** to `main`, and store production Azure/ACR secrets.

The workflow binds the `build-and-push` job to `environment: ${{ inputs.environment }}` and also enforces `confirm_production: true` before allowing any production deployment.

---

## Running a Deployment

1. Confirm the latest commit on `main` has a green **CI** run.
2. Open **GitHub → Actions → Azure Foundry Deployment → Run workflow**.
3. Choose inputs:
   - **`environment`**: `staging` (default) or `production`.
   - **`image_tag`**: optional custom tag (defaults to the full commit SHA).
   - **`push_latest`**: check only when you explicitly want to update `:latest`.
   - **`confirm_production`**: **must** be checked when `environment` is `production`.
4. The workflow runs `ci.yml` as `ci-gate` first, then validates secrets and builds/pushes the container image to ACR.
5. View the pushed image tag, digest, and Foundry status in the workflow run's **Summary** tab.
6. Rotate credentials on a regular schedule (and immediately if ever exposed).

---

## Runtime Environment Variables (Container Hosting)

The Docker image does **not** bake in `.env` files or secrets (`.dockerignore` excludes all `.env*` files except `.env.example`). Configure these variables in your Azure Foundry / container host runtime:

| Variable | Required in Production | Notes |
| :--- | :--- | :--- |
| `FLASK_ENV` | Yes (`production`) | Enables `Flask-Talisman` HTTPS enforcement and strict secret validation. |
| `JWT_SECRET_KEY` | Yes | Strong random secret (at least 32 bytes). App fails fast on startup if missing in production. |
| `DATABASE_URL` | Yes | PostgreSQL / Supabase connection string. Default SQLite is ephemeral inside containers. |
| `CORS_ORIGINS` | Yes | Comma-separated list of allowed frontend origins. |
| `GOOGLE_CLIENT_ID` | If Google OAuth enabled | Must match `VITE_GOOGLE_CLIENT_ID` used at frontend build time. |
| `GEMINI_API_KEY` | If AI chat enabled | Server-side Gemini API key. |
| `RAZORPAY_KEY_ID` / `RAZORPAY_SECRET` | When payments enabled | Never leave blank in live payment environments. |

> **Reverse proxy / HTTPS note:** When `FLASK_ENV=production`, `Flask-Talisman` enforces HTTPS (`force_https=True`). Ensure your Azure ingress terminates TLS and forwards `X-Forwarded-Proto: https`. The Dockerfile's `HEALTHCHECK` sends `X-Forwarded-Proto: https` to `http://127.0.0.1:8000/api/health` for this reason.

---

## Security Recommendations (Next Step)

1. **Migrate from `AZURE_CREDENTIALS` to OIDC federated credentials:** `azure/login@v3` supports passwordless login using `id-token: write`, `client-id`, `tenant-id`, and `subscription-id` without storing a long-lived `clientSecret`.
2. **Restrict `AcrPush` scope:** Grant `AcrPush` only on the Paisapreneur ACR resource (never Subscription-wide `Contributor` if you only need image push).
3. **Enable image scanning:** Turn on Microsoft Defender for Containers / ACR vulnerability scanning on pushed images.
4. **Rotate `clientSecret` / ACR tokens:** Set an expiration policy (e.g., 90–180 days) and document rotation ownership.

---

## Troubleshooting

| Symptom | Cause / Fix |
| :--- | :--- |
| `Production deployment blocked` | `environment` was `production` without checking `confirm_production`. Re-run with confirmation checked. |
| `Missing required GitHub secret: ...` | One or more of `AZURE_CREDENTIALS`, `ACR_LOGIN_SERVER`, `ACR_USERNAME`, `ACR_PASSWORD` is missing in repository/environment secrets. |
| `AZURE_CREDENTIALS is not valid JSON` or `missing required keys` | Re-generate using `az ad sp create-for-rbac ... --json-auth` and paste the complete JSON object containing `clientId`, `clientSecret`, `subscriptionId`, and `tenantId`. |
| `ACR_LOGIN_SERVER must be a hostname only` | Remove `https://` and any path suffix (use `<registry>.azurecr.io`). |
| `docker/login-action` unauthorized | Verify `ACR_USERNAME` / `ACR_PASSWORD` match an active token or service principal with `AcrPush` role on the target ACR. |
