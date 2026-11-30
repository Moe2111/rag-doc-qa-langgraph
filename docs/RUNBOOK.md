# Runbook

How the API is deployed, checked and rolled back. The design is in `ARCHITECTURE.md` ("Deployment and CI/CD") and ADR-0010.

| Thing | Name |
| --- | --- |
| Resource group | `rg-docqa` (metadata in Germany West Central; every resource in Spain Central) |
| Container Apps environment | `cae-docqa` (no log destination; use log streaming) |
| Container app | `ca-docqa-api` (0.5 vCPU, 1 GiB, 0–2 replicas, port 8000) |
| Postgres | `psql-docqa-lang`, B1MS, PostgreSQL 18, database `docqa` |
| Image | `ghcr.io/moe2111/docqa-api:<commit SHA>` |
| Deploy identity | App registration `gh-docqa-deploy`, OIDC, subjects `repo:Moe2111/rag-doc-qa-langgraph:environment:production` and the ID form GitHub sends, `repo:Moe2111@54471220/rag-doc-qa-langgraph@1472086867:environment:production`, Contributor on `rg-docqa` |

## First deploy (once)

1. Run the bootstrap from the repo root. It reads the secrets from `backend/.env` without executing the file, creates the container app with a placeholder image, opens the Postgres firewall to the app's outbound IPs, sets up the OIDC deploy identity and writes the three `AZURE_*` GitHub secrets:

   ```powershell
   & "C:\Program Files\Git\bin\bash.exe" infra/bootstrap.sh    # PowerShell
   ```

   From Git Bash, `bash infra/bootstrap.sh`. Plain `bash` in PowerShell may start WSL instead, which has no `az` login.

   If `DOCQA_ADMIN_KEY` isn't set, the script generates one and prints it once. Save it.
2. Merge to `main` (or run **deploy-backend** from the Actions tab). The first run pushes the image and then fails at the update or smoke step, because the new GHCR package is private.
3. Make the package public: GitHub → Packages → `docqa-api` → Package settings → Change visibility → Public. Re-run the failed job.
4. Run the checks below.

## Checks after a deploy

```sh
URL=https://$(az containerapp show -n ca-docqa-api -g rg-docqa --query properties.configuration.ingress.fqdn -o tsv)
curl -s $URL/health                       # {"status":"ok","version":"<SHA>"}
```

**One live question (spends a few cents).** Upload a small PDF to a fresh workspace and ask about it:

```sh
WS=$(python -c "import uuid; print(uuid.uuid4())")
curl -s -F "file=@some.pdf;type=application/pdf" $URL/v1/workspaces/$WS/documents
curl -s -H 'content-type: application/json' -d '{"question":"What is this document about?"}' \
  $URL/v1/workspaces/$WS/ask
```

The answer carries citations, and the trace shows in LangSmith (`docqa-v2`) if tracing is on.

**`X-Forwarded-For` (free).** The rate limits key on the rightmost `X-Forwarded-For` entry (ADR-0018), which must be the address ACA ingress saw, not one the client sent and not a proxy's. The upload limit is checked before the file is read, so rejected uploads count and cost nothing:

```sh
WS=$(python -c "import uuid; print(uuid.uuid4())")
printf '\377\376junk' > junk.bin   # not PDF, not UTF-8: rejected with 415, nothing embedded or stored
for i in $(seq 1 11); do
  curl -s -o /dev/null -w "%{http_code} " -H "X-Forwarded-For: 10.0.0.$i" \
    -F "file=@junk.bin" $URL/v1/workspaces/$WS/documents
done; echo
```

1. Expect ten `415`s, then `429`. A spoofed header changed nothing.
2. Within the hour, from another network (Azure Cloud Shell works), send one more junk upload. Expect `415`, not `429`. Different clients get different buckets, so the key is not a proxy address.

The limits are in memory, so a scale to zero wipes them, and the first request after an idle spell can return `503` while the replica starts. Run step 2 promptly after step 1, and redo step 1 if `/health` was slow (a cold start) in between. Verified Nov 29.

If step 1 never returns 429, ingress is passing the client's header through as the last entry: stop and fix `server/limits.py:client_ip` before the URL goes public.

## Logs

```sh
az containerapp logs show -n ca-docqa-api -g rg-docqa --follow --format text
az containerapp logs show -n ca-docqa-api -g rg-docqa --type system   # pulls, probes, crashes
```

Lines are JSON with `request_id`, which matches the `X-Request-ID` response header and the `request_id` in error bodies.

## Rollback

Each deploy is a new revision running the image tagged with the commit SHA (the express environment doesn't allow revision suffixes, so revision names are generated). Point the app back at the previous image:

```sh
az containerapp revision list -n ca-docqa-api -g rg-docqa --query "[].{name:name,image:properties.template.containers[0].image,active:properties.active}" -o table
az containerapp update -n ca-docqa-api -g rg-docqa --image ghcr.io/moe2111/docqa-api:<previous SHA>
```

Then revert the bad commit on `main`, so the next deploy doesn't bring it back.

## Common jobs

| Job | Command |
| --- | --- |
| Rotate a secret | `az containerapp secret set -n ca-docqa-api -g rg-docqa --secrets anthropic-api-key=<new>`, then `az containerapp revision restart` on the active revision |
| Change a setting | `az containerapp update -n ca-docqa-api -g rg-docqa --set-env-vars DOCQA_DAILY_QUESTION_CAP=50` |
| Warm for a demo | `az containerapp update -n ca-docqa-api -g rg-docqa --min-replicas 1`; set back to `0` afterwards |
| Allow a UI origin | See "Frontend (Vercel)" below |
| Database refuses the app | The firewall allows Azure services (rule `AllowAllAzureServicesAndResourcesWithinAzureIps`), because `cae-docqa` reports no outbound IPs. Check the rule still exists: `az postgres flexible-server firewall-rule list -s psql-docqa-lang -g rg-docqa`. Re-running `infra/bootstrap.sh` restores it |
| Take the API offline now | `az containerapp ingress disable -n ca-docqa-api -g rg-docqa`; `ingress enable --type external --target-port 8000` brings it back |

## Frontend (Vercel)

**Project** (once, in the Vercel dashboard): import `Moe2111/rag-doc-qa-langgraph`, framework Next.js, **Root Directory `frontend`**, Node.js 24.x. Under Git → Ignored Build Step, "only build if there are changes in `frontend`" saves builds on backend-only pushes. Environment variables for Production and Preview:

| Variable | Value |
| --- | --- |
| `NEXT_PUBLIC_DOCQA_API_URL` | `https://ca-docqa-api.mangoocean-f6ea863a.spaincentral.azurecontainerapps.io` (no trailing slash) |
| `NEXT_PUBLIC_DOCQA_SAMPLE_WORKSPACE` | `dede8255-fc68-4aea-a810-0790fd93840a` |

Both are inlined into the bundle at build time: changing one needs a redeploy, and neither may ever hold a secret. A Vercel build without the API URL fails on purpose (`next.config.ts`).

**Allow the UI's origin on the API (CORS).** The browser calls the API directly, so each origin the UI is served from must be listed exactly: scheme and host, no trailing slash, no wildcards. Run in Git Bash (PowerShell mangles the JSON quotes):

```sh
az containerapp update -n ca-docqa-api -g rg-docqa --output none \
  --set-env-vars 'DOCQA_CORS_ORIGINS=["https://<app>.vercel.app"]'
API=https://ca-docqa-api.mangoocean-f6ea863a.spaincentral.azurecontainerapps.io
curl -s $API/health    # malformed JSON in the setting crashes startup: check straight away
curl -s -o /dev/null -D - -X OPTIONS -H "Origin: https://<app>.vercel.app" \
  -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: content-type" \
  $API/v1/workspaces/dede8255-fc68-4aea-a810-0790fd93840a/ask | grep -i '^HTTP\|^access-control-allow-origin'
```

Put the same `DOCQA_CORS_ORIGINS=[...]` line in `backend/.env`: re-running `infra/bootstrap.sh` sets the variable from its environment and falls back to `[]`, which would cut the UI off.

**Previews** run on their own origins (`<project>-git-<branch>-<team>.vercel.app`). To try one against the live API, add its branch alias to the list for as long as you need it, then remove it. Otherwise check UI changes locally:

```sh
# backend/ (Git Bash): memory mode, a local sample workspace, CORS for the dev server
DOCQA_ADAPTERS=memory LANGSMITH_TRACING=false DOCQA_ADMIN_KEY=local-dev-key \
DOCQA_SAMPLE_WORKSPACE=11111111-1111-4111-8111-111111111111 \
DOCQA_CORS_ORIGINS='["http://localhost:3000"]' \
uv run uvicorn --factory docqa.wiring:app_from_env
# frontend/: .env.local from .env.example with the API at http://localhost:8000 and the same sample ID
npm ci && npm run dev    # open http://localhost:3000 (not 127.0.0.1: a different origin)
```

**Rollback:** Vercel → Deployments → pick the last good one → Instant Rollback.

**Stuck on "Waking up the API" or "Couldn't reach the API":** open the browser console. A CORS error means the page's origin isn't in `DOCQA_CORS_ORIGINS`. Otherwise check `curl $API/health`: a cold start answers within a minute.
