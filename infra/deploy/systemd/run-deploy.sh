#!/usr/bin/env bash
# Wrapper for signalmerge-deploy.service.
# Loads GH_TOKEN from systemd LoadCredential and invokes deploy_release.py.
# Never prints credential contents.
set -euo pipefail

REPO_ROOT="${SIGNALMERGE_REPO_ROOT:-/home/ubuntu/signalmerge}"
CRED_NAME="${SIGNALMERGE_GH_TOKEN_CREDENTIAL:-gh_token}"
DEPLOY_PY="${REPO_ROOT}/infra/deploy/deploy_release.py"

if [[ -z "${CREDENTIALS_DIRECTORY:-}" ]]; then
  echo "error: CREDENTIALS_DIRECTORY unset; require LoadCredential=${CRED_NAME}" >&2
  exit 2
fi

token_file="${CREDENTIALS_DIRECTORY}/${CRED_NAME}"
if [[ ! -r "$token_file" ]]; then
  echo "error: missing or unreadable LoadCredential file ${CRED_NAME}" >&2
  exit 2
fi

# Strip CR/LF only; do not echo the value.
GH_TOKEN="$(tr -d '\r\n' <"$token_file")"
if [[ -z "$GH_TOKEN" ]]; then
  echo "error: GH_TOKEN credential is empty" >&2
  exit 2
fi
export GH_TOKEN

if [[ ! -f "$DEPLOY_PY" ]]; then
  echo "error: deployer missing: ${DEPLOY_PY}" >&2
  exit 2
fi

exec /usr/bin/python3 "$DEPLOY_PY" --repo-root "$REPO_ROOT" "$@"
