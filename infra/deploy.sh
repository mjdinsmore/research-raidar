#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"   # always run from infra/ regardless of where script is called from

SENDER="${RAIDAR_SENDER:?Set RAIDAR_SENDER in your shell profile}"
RECIPIENT="${RAIDAR_RECIPIENT:?Set RAIDAR_RECIPIENT in your shell profile}"
RAIDAR_BASE_BUCKET="${RAIDAR_BASE_BUCKET:-research-raidar}"
CONFIG_ENV=dev
SLACK_SECRET_NAME="${RAIDAR_SLACK_SECRET_NAME:-research-raidar-slack}"
SLACK_CHANNEL="${RAIDAR_SLACK_CHANNEL:-research-raidar}"
export RAIDAR_BASE_BUCKET

CONFIG_FILE=../config/personal/config.json
[[ -f "$CONFIG_FILE" ]] || CONFIG_FILE=../config/config.json

uv venv --allow-existing
source .venv/bin/activate
uv pip install -r requirements.txt

cdk deploy \
  --method=direct \
  --parameters SesSender=$SENDER \
  --parameters SesRecipient=$RECIPIENT \
  --parameters SlackSecretName=$SLACK_SECRET_NAME \
  --parameters SlackChannel=$SLACK_CHANNEL

echo ""
echo "Uploading assets to s3://${RAIDAR_BASE_BUCKET}-${CONFIG_ENV} ..."
echo "Using config: ${CONFIG_FILE}"
aws s3 cp "$CONFIG_FILE" "s3://${RAIDAR_BASE_BUCKET}-${CONFIG_ENV}/config.json"
aws s3 cp ../resources/research-raidar-logo.png "s3://${RAIDAR_BASE_BUCKET}-${CONFIG_ENV}/research-raidar-logo.png"
echo "Assets uploaded."
