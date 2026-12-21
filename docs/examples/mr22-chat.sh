#!/usr/bin/env bash
# Requires enabled MR-23 enforcement, a reviewed org policy and healthy control Redis.
set -eu
: "${MINI_RAG_URL:?Set the API base URL}"
: "${MINI_RAG_API_KEY:?Set the server integration key privately}"
: "${ASSISTANT_ID:?Set the published assistant UUID}"
: "${REQUEST_ID:?Set a stable idempotency key for this operation}"
curl --silent --show-error --fail-with-body \
  "${MINI_RAG_URL%/}/api/v1/chat" \
  -H "Authorization: Bearer ${MINI_RAG_API_KEY}" \
  -H "Idempotency-Key: ${REQUEST_ID}" \
  -H 'Content-Type: application/json' \
  --data-binary @- <<JSON
{"assistant_id":"${ASSISTANT_ID}","conversation_id":null,"message":"What is the refund policy?","external_user_id":"customer-demo-1"}
JSON
