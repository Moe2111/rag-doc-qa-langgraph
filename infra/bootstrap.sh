#!/usr/bin/env bash
# One-time Azure setup for the DocQA v2 API (docs/ARCHITECTURE.md "Deployment", ADR-0010).
# Safe to re-run: every step checks before it creates.
#
# Run it yourself from the repo root. It reads the secrets from backend/.env (or the file
# in ENV_FILE) without executing it; variables already set in your shell win.
#
#   bash infra/bootstrap.sh --check   # read-only preflight first
#   bash infra/bootstrap.sh
#   # from PowerShell: & "C:\Program Files\Git\bin\bash.exe" infra/bootstrap.sh
#
# Optional: DOCQA_CORS_ORIGINS='["https://<your-app>.vercel.app"]', DOCQA_SAMPLE_WORKSPACE,
# DOCQA_ADMIN_KEY (generated if unset).
# Needs: az (logged in to the Students subscription), gh (logged in), openssl.
set -euo pipefail

# Git Bash on Windows: don't rewrite /subscriptions/... into a Windows path, and drop the
# \r that az.cmd puts on each output line.
export MSYS_NO_PATHCONV=1
az() { command az "$@" | tr -d '\r'; }

ENV_FILE=${ENV_FILE:-backend/.env}
if [ -f "$ENV_FILE" ]; then
  # KEY=VALUE lines only; CRLF, comments and surrounding quotes are stripped. Never `source`d,
  # so characters like & or $ in a value stay literal.
  while IFS= read -r line || [ -n "$line" ]; do
    line=${line%$'\r'}
    [[ "$line" =~ ^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$ ]] || continue
    key=${BASH_REMATCH[2]}
    value=${BASH_REMATCH[3]}
    if [[ "$value" =~ ^\"(.*)\"$ || "$value" =~ ^\'(.*)\'$ ]]; then value=${BASH_REMATCH[1]}; fi
    [ -n "${!key:-}" ] || export "$key=$value"
  done < "$ENV_FILE"
fi

RESOURCE_GROUP=rg-docqa
LOCATION=spaincentral
ENVIRONMENT=cae-docqa
APP=ca-docqa-api
POSTGRES=psql-docqa-lang
REPO=Moe2111/rag-doc-qa-langgraph
DEPLOY_APP_NAME=gh-docqa-deploy
# Placeholder until the first deploy-backend run pushes the real image. It listens on
# port 80; deploy-backend.yml moves ingress to 8000 when it ships the API.
PLACEHOLDER_IMAGE=mcr.microsoft.com/k8se/quickstart:latest
PLACEHOLDER_PORT=80

step() { printf '\n== %s\n' "$*"; }
need() {
  local missing=()
  for name in "$@"; do [ -n "${!name:-}" ] || missing+=("$name"); done
  if [ ${#missing[@]} -gt 0 ]; then
    echo "Missing environment variables: ${missing[*]}" >&2
    exit 1
  fi
}

need ANTHROPIC_API_KEY VOYAGE_API_KEY DATABASE_URL AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY \
  AWS_REGION S3_BUCKET
case "$DATABASE_URL" in
  *sslmode=require*) ;;
  *) echo "DATABASE_URL must include sslmode=require" >&2; exit 1 ;;
esac

SUBSCRIPTION_ID=$(az account show --query id --output tsv)
TENANT_ID=$(az account show --query tenantId --output tsv)
echo "Subscription: $(az account show --query name --output tsv) ($SUBSCRIPTION_ID)"

if [ "${1:-}" = "--check" ]; then
  # Read-only preflight: inputs, logins and what already exists. Prints no secret values.
  echo "Required variables: all set; DATABASE_URL has sslmode=require"
  for name in DOCQA_ADMIN_KEY DOCQA_SAMPLE_WORKSPACE DOCQA_CORS_ORIGINS LANGSMITH_API_KEY; do
    if [ -n "${!name:-}" ]; then echo "  $name: set"; else echo "  $name: not set (optional)"; fi
  done
  gh auth status --hostname github.com >/dev/null 2>&1 && echo "gh: logged in" || echo "gh: NOT logged in"
  gh repo view "$REPO" --json name >/dev/null 2>&1 && echo "repo $REPO: reachable" || echo "repo $REPO: NOT reachable"
  command -v openssl >/dev/null && echo "openssl: found" || echo "openssl: NOT found"
  az group show --name "$RESOURCE_GROUP" --output none 2>/dev/null && echo "$RESOURCE_GROUP: exists" || echo "$RESOURCE_GROUP: will be created"
  az containerapp env show --name "$ENVIRONMENT" --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null \
    && echo "$ENVIRONMENT: exists" || echo "$ENVIRONMENT: will be created"
  az postgres flexible-server show --name "$POSTGRES" --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null \
    && echo "$POSTGRES: exists" || echo "$POSTGRES: MISSING (create it by hand first)"
  az containerapp show --name "$APP" --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null \
    && echo "$APP: exists (secrets and env vars will be updated)" || echo "$APP: will be created"
  echo "Check only: nothing was changed."
  exit 0
fi

step "Resource group and Container Apps environment"
# The existing group's metadata lives in germanywestcentral (made before the region moved);
# its resources are in spaincentral. A group's location doesn't constrain its resources.
if ! az group show --name "$RESOURCE_GROUP" --output none 2>/dev/null; then
  az group create --name "$RESOURCE_GROUP" --location "$LOCATION" --output none
fi
if ! az containerapp env show --name "$ENVIRONMENT" --resource-group "$RESOURCE_GROUP" --output none 2>/dev/null; then
  az containerapp env create --name "$ENVIRONMENT" --resource-group "$RESOURCE_GROUP" \
    --location "$LOCATION" --logs-destination none --output none
fi

step "Postgres ($POSTGRES, created by hand on Day 0)"
az postgres flexible-server show --name "$POSTGRES" --resource-group "$RESOURCE_GROUP" \
  --query "{state:state,version:version,sku:sku.name}" --output tsv

step "Admin key for the sample workspace"
if [ -z "${DOCQA_ADMIN_KEY:-}" ]; then
  DOCQA_ADMIN_KEY=$(openssl rand -hex 32)
  echo "Generated DOCQA_ADMIN_KEY. Save it in your password manager now:"
  echo "  $DOCQA_ADMIN_KEY"
fi

SECRETS=(
  "anthropic-api-key=$ANTHROPIC_API_KEY"
  "voyage-api-key=$VOYAGE_API_KEY"
  "database-url=$DATABASE_URL"
  "aws-access-key-id=$AWS_ACCESS_KEY_ID"
  "aws-secret-access-key=$AWS_SECRET_ACCESS_KEY"
  "docqa-admin-key=$DOCQA_ADMIN_KEY"
)
ENV_VARS=(
  "DOCQA_ADAPTERS=live"
  "ANTHROPIC_API_KEY=secretref:anthropic-api-key"
  "VOYAGE_API_KEY=secretref:voyage-api-key"
  "DATABASE_URL=secretref:database-url"
  "AWS_ACCESS_KEY_ID=secretref:aws-access-key-id"
  "AWS_SECRET_ACCESS_KEY=secretref:aws-secret-access-key"
  "AWS_REGION=$AWS_REGION"
  "S3_BUCKET=$S3_BUCKET"
  "DOCQA_ADMIN_KEY=secretref:docqa-admin-key"
  "DOCQA_CORS_ORIGINS=${DOCQA_CORS_ORIGINS:-[]}"
)
if [ -n "${DOCQA_SAMPLE_WORKSPACE:-}" ]; then
  ENV_VARS+=("DOCQA_SAMPLE_WORKSPACE=$DOCQA_SAMPLE_WORKSPACE")
fi
if [ -n "${LANGSMITH_API_KEY:-}" ]; then
  SECRETS+=("langsmith-api-key=$LANGSMITH_API_KEY")
  ENV_VARS+=(
    "LANGSMITH_TRACING=true"
    "LANGSMITH_API_KEY=secretref:langsmith-api-key"
    "LANGSMITH_PROJECT=${LANGSMITH_PROJECT:-docqa-v2}"
  )
fi

step "Container app $APP (0.5 vCPU, 1 GiB, 0-2 replicas)"
current_image=$(az containerapp show --name "$APP" --resource-group "$RESOURCE_GROUP" \
  --query "properties.template.containers[0].image" --output tsv 2>/dev/null || true)
app_state=$(az containerapp show --name "$APP" --resource-group "$RESOURCE_GROUP" \
  --query "properties.provisioningState" --output tsv 2>/dev/null || true)
if [ -n "${current_image:-}" ] && [ "$app_state" = "Failed" ] && [[ "$current_image" != ghcr.io/* ]]; then
  # A failed first create: updating it re-provisions the broken template, so start over.
  # The URL comes from the app name, so it doesn't change.
  echo "Replacing never-deployed app in state Failed (image $current_image)"
  az containerapp delete --name "$APP" --resource-group "$RESOURCE_GROUP" --yes --output none
  current_image=""
fi
if [ -n "${current_image:-}" ]; then
  # Exists: update secrets and settings, keep whatever image it runs.
  az containerapp secret set --name "$APP" --resource-group "$RESOURCE_GROUP" \
    --secrets "${SECRETS[@]}" --output none
  az containerapp update --name "$APP" --resource-group "$RESOURCE_GROUP" \
    --set-env-vars "${ENV_VARS[@]}" --output none
else
  az containerapp create --name "$APP" --resource-group "$RESOURCE_GROUP" \
    --environment "$ENVIRONMENT" --image "$PLACEHOLDER_IMAGE" \
    --ingress external --target-port "$PLACEHOLDER_PORT" \
    --cpu 0.5 --memory 1Gi --min-replicas 0 --max-replicas 2 \
    --secrets "${SECRETS[@]}" --env-vars "${ENV_VARS[@]}" --output none
fi
FQDN=$(az containerapp show --name "$APP" --resource-group "$RESOURCE_GROUP" \
  --query properties.configuration.ingress.fqdn --output tsv)
echo "URL: https://$FQDN"

step "Postgres firewall"
# Consumption environments with workload profiles (like cae-docqa) don't report outbound
# IPs, so this uses ARCHITECTURE.md's fallback: allow Azure services (0.0.0.0). It admits
# any Azure customer's resources; TLS and the generated password still guard the server.
outbound_ips=$(az containerapp show --name "$APP" --resource-group "$RESOURCE_GROUP" \
  --query "properties.outboundIpAddresses[]" --output tsv 2>/dev/null || true)
if [ -n "$outbound_ips" ]; then
  for ip in $outbound_ips; do
    az postgres flexible-server firewall-rule create --server-name "$POSTGRES" \
      --resource-group "$RESOURCE_GROUP" --name "aca-${ip//./-}" \
      --start-ip-address "$ip" --end-ip-address "$ip" --output none
    echo "allowed $ip"
  done
else
  az postgres flexible-server firewall-rule create --server-name "$POSTGRES" \
    --resource-group "$RESOURCE_GROUP" --name AllowAllAzureServicesAndResourcesWithinAzureIps \
    --start-ip-address 0.0.0.0 --end-ip-address 0.0.0.0 --output none
  echo "no outbound IPs reported: allowed Azure services (see ARCHITECTURE.md Security caveat)"
fi

step "Deploy identity: OIDC federated credential for GitHub Actions (ADR-0010)"
CLIENT_ID=$(az ad app list --display-name "$DEPLOY_APP_NAME" --query "[0].appId" --output tsv)
if [ -z "$CLIENT_ID" ]; then
  CLIENT_ID=$(az ad app create --display-name "$DEPLOY_APP_NAME" --query appId --output tsv)
fi
az ad sp show --id "$CLIENT_ID" --output none 2>/dev/null || az ad sp create --id "$CLIENT_ID" --output none
# GitHub may send either subject format: the classic one, or one with immutable owner and
# repo IDs (repo:Owner@123/name@456:...), which this repo uses. Register both.
OWNER_ID=$(gh api "repos/$REPO" --jq .owner.id)
REPO_ID=$(gh api "repos/$REPO" --jq .id)
add_subject() {
  local name=$1 subject=$2
  if [ -z "$(az ad app federated-credential list --id "$CLIENT_ID" --query "[?subject=='$subject'].name" --output tsv)" ]; then
    az ad app federated-credential create --id "$CLIENT_ID" --output none --parameters \
      "{\"name\": \"$name\", \"issuer\": \"https://token.actions.githubusercontent.com\", \"subject\": \"$subject\", \"audiences\": [\"api://AzureADTokenExchange\"]}"
  fi
  echo "federated subject: $subject"
}
add_subject github-production "repo:$REPO:environment:production"
add_subject github-production-ids "repo:${REPO%%/*}@$OWNER_ID/${REPO#*/}@$REPO_ID:environment:production"
# Contributor on this resource group only: enough for `az containerapp update`.
az role assignment create --assignee "$CLIENT_ID" --role Contributor \
  --scope "/subscriptions/$SUBSCRIPTION_ID/resourceGroups/$RESOURCE_GROUP" --output none

step "GitHub secrets for deploy-backend.yml"
gh secret set AZURE_CLIENT_ID --repo "$REPO" --body "$CLIENT_ID"
gh secret set AZURE_TENANT_ID --repo "$REPO" --body "$TENANT_ID"
gh secret set AZURE_SUBSCRIPTION_ID --repo "$REPO" --body "$SUBSCRIPTION_ID"

cat <<EOF

Done. Next (RUNBOOK.md "First deploy"):
  1. Merge the T7 PR (or run deploy-backend from the Actions tab).
  2. Make the GHCR package public: https://github.com/users/Moe2111/packages/container/docqa-api/settings
     The container app pulls without credentials, so the first deploy's revision fails until then.
  3. curl https://$FQDN/health
EOF
