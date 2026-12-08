#!/usr/bin/env bash
# Deploy Central Market Main Street Relief Advisor to Google Cloud Run.
# Sets --min-instances=1 to avoid cold starts during live demos.
set -euo pipefail

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-qwiklabs-gcp-00-e1b96ca01f80}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
SERVICE_NAME="${SERVICE_NAME:-main-street-relief-advisor}"

cd "$(dirname "$0")"

gcloud run deploy "${SERVICE_NAME}" \
  --source . \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --min-instances 1 \
  --memory 1Gi \
  --allow-unauthenticated \
  --set-env-vars "GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION},BQ_DATASET=a4i_econ,MODEL_NAME=gemini-2.5-flash,ENABLE_BIGQUERY_MCP=true"
