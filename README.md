# Research rAIdar

Digest (Monday, Wednesday and Friday) of arXiv, bioRxiv/medRxiv, agriRxiv and Europe PMC papers scored for relevance by Claude (via Bedrock), delivered via SES and Slack.

## Project layout

```
research-raidar/
├── lambda/       # Lambda handler and library code
├── config/       # config.json (example) — uploaded to S3 on deploy
├── infra/        # CDK stack
└── tests/
    └── integration/
```

## Prerequisites

1. SES sender address verified in your AWS account
2. Bedrock model access enabled for `anthropic.claude-haiku-4-5-20251001-v1:0` in your region
3. CDK bootstrapped in target account/region

## Deploy

CDK picks up your account and region automatically from your AWS credentials/profile.

```bash
export RAIDAR_SENDER=you@example.com       # SES-verified sender
export RAIDAR_RECIPIENT=you@example.com
cd infra && ./deploy.sh
```

Set `RAIDAR_BASE_BUCKET` to override the default S3 bucket prefix (`research-raidar`).
The deploy script appends `-dev` automatically, so `RAIDAR_BASE_BUCKET=my-papers` creates `my-papers-dev`.

## Test locally

```bash
cd lambda
uv pip install -r requirements.txt

export SES_SENDER=michael@company.com
export SES_RECIPIENT=michael@company.com
export CONFIG_ENV=dev                              # env suffix
export RAIDAR_BASE_BUCKET=research-raidar          # optional, default shown

python -c "import handler; print(handler.handler({}, None))"
```

Bedrock and S3 auth use your local AWS credentials — no API key needed.

## Run unit tests

```bash
uv run python -m pytest tests/
```

## Run integration test (live arXiv fetch)

```bash
RUN_INTEGRATION_TESTS=1 uv run python -m pytest tests/integration -s
```

## Slack integration (optional)

1. Create a Slack app with the `chat:write` bot scope, install it to your workspace, and invite the bot to your target channel
2. Store the bot token in Secrets Manager:
   ```bash
   aws secretsmanager create-secret \
     --name research-raidar-slack \
     --secret-string '{"bot_token": "xoxb-YOUR-TOKEN"}'
   ```
3. Deploy. The channel defaults to `research-raidar`; set `RAIDAR_SLACK_CHANNEL` to change it, or `RAIDAR_SLACK_SECRET_NAME` to use a different secret. The name must start with your `RAIDAR_BASE_BUCKET` value followed by `-`

The digest is sent to both email and Slack. If Slack isn't configured or fails, the email is still sent.

## Tuning

The committed `config/config.json` is a generic example. To use your own settings, copy it to
**`config/personal/config.json`**, which is gitignored, and edit that instead:

```bash
mkdir -p config/personal && cp config/config.json config/personal/config.json
```

`./infra/deploy.sh` uploads the personal file to S3 if it exists, and the example otherwise.
No Lambda redeployment is needed for config-only changes; just run:

```bash
aws s3 cp config/personal/config.json s3://${RAIDAR_BASE_BUCKET:-research-raidar}-dev/config.json
```

Key fields:

| Field | Default | Description |
|-------|---------|-------------|
| `days_back` | `7` | How far back to look. Papers already scored are skipped, so this can safely exceed the gap between runs (keep it under 30) |
| `categories` | `["q-bio.GN", ...]` | arXiv category codes. Full list: https://arxiv.org/category_taxonomy |
| `arxiv_filters` | `{"cs.LG": ...}` | Optional extra arXiv query per category. Use it for high-volume categories, which otherwise only contribute their newest papers |
| `biorxiv_servers` | `["biorxiv"]` | CSHL servers to fetch from: `"biorxiv"`, `"medrxiv"`, or both |
| `biorxiv_max_fetch` | `120` | Max bioRxiv/medRxiv papers to fetch per run, split evenly across servers and categories (0 to disable) |
| `biorxiv_categories` | `["genomics", ...]` | bioRxiv subject areas, filtered server-side. Omit or leave empty for all subjects |
| `europepmc_query` | *(search string)* | [Europe PMC search syntax](https://europepmc.org/searchsyntax). Covers journals the preprint feeds can't see. Wrapped with a filter for papers indexed in the last `days_back` days. Omit to disable |
| `europepmc_max_fetch` | `50` | Max Europe PMC papers per run (0 to disable) |
| `agrirxiv_max_fetch` | `0` | Max agriRxiv papers per run, fetched via Crossref (0 to disable). The whole server is only a few papers a week, so there is no category or keyword filter |
| `min_score` | `70` | Papers below this score (1–100 scale) are excluded from the digest |
| `top_n` | `10` | Max papers included regardless of score |
| `research_interests` | *(your interests)* | Most important tuning lever — be specific |
| `scoring_system` | *(prompt template)* | Full Claude prompt; use `[RESEARCH_INTERESTS]` as placeholder |

Useful category codes for biotech/ML:
- `cs.AI`    artificial intelligence
- `q-bio.GN` genomics
- `q-bio.QM` quantitative methods
- `q-bio.TO` tissues and organs, tumor growth

### Schedule
EventBridge cron is `30 6 ? * MON,WED,FRI *` (06:30 UTC). Edit in `infra/app.py` to match
your timezone. arXiv posts new submissions around 00:00 UTC, so 06:00–08:00 UTC
is a good window.

### Scored-paper history
Each run records the papers it scored in `seen.json` in the config bucket and skips them
next time, so nothing is scored or sent twice. Papers missed because a source was down are
picked up by the next run. Entries expire after 30 days. Delete the file to start over.

### Rate limit retries
If arXiv returns HTTP 429, the Lambda schedules a retry via EventBridge Scheduler
13 minutes later, passing the attempt count in the event payload. It makes up to
10 attempts (~2 hours total, see `max_retry_attempts`) before giving up. The 13-minute interval is intentionally
odd to avoid re-syncing with other clients polling on regular intervals.

If bioRxiv/medRxiv is rate limited, or agriRxiv or Europe PMC fails for any reason
(Europe PMC is slow and intermittently returns 503), the Lambda logs a warning and continues with the
other sources — none of them blocks the digest. Papers found by more than one source are
deduplicated by DOI.

Keep `europepmc_query` restricted to abstracts (`ABSTRACT:(...)`). Unfielded terms
match full text, which pulls in papers that mention a term only in passing.

## Cost estimate (rough)

| Resource | Est. monthly |
|----------|-------------|
| Lambda (up to 10 min, 3 runs/week, 512 MB) | ~$0.01 |
| Claude Haiku via Bedrock (depends on fetch limits) | ~$1–3 |
| SES (3 emails/week) | ~$0.00 |
| S3 (config and history files) | ~$0.00 |
| **Total** | **~$1–3/month** |
