#!/usr/bin/env bash
# Deploy Main Street Relief Grant Advisor (Executive UI + ADK + Gemini 4 Neon) to Cloud Run.
# Sets --min-instances=1 to avoid cold starts during live demos.
set -euo pipefail

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "ERROR: No GCP project set. Run: export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID (or gcloud config set project YOUR_PROJECT_ID)" >&2
  exit 1
fi
REGION="${CLOUD_RUN_REGION:-us-central1}"
VERTEX_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"
SERVICE_NAME="${SERVICE_NAME:-main-street-relief-advisor}"
BQ_DATASET="${BQ_DATASET:-a4i_econ}"
MODEL_NAME="${MODEL_NAME:-gemini-3.6-flash}"

cd "$(dirname "$0")"

echo "Deploying ${SERVICE_NAME} to Cloud Run (${REGION}) | Project: ${PROJECT_ID} | Model: ${MODEL_NAME} (${VERTEX_LOCATION})"

gcloud run deploy "${SERVICE_NAME}" \
  --source . \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --min-instances 1 \
  --memory 1Gi \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${VERTEX_LOCATION},BQ_DATASET=${BQ_DATASET},MODEL_NAME=${MODEL_NAME},ENABLE_BIGQUERY_MCP=true"
