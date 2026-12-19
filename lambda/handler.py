"""
arXiv Daily Radar — Lambda handler
Fetches recent papers from configured categories, scores them for relevance
using Claude via Bedrock, and delivers a digest.

Configuration is loaded from s3://{RAIDAR_BASE_BUCKET}-{CONFIG_ENV}/config.json and
cached for the lifetime of a warm Lambda container.
"""

import json
import os
import re
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError
import agrirxiv_client
import biorxiv_client
import email_client
import europepmc_client
import slack_client
from arxiv_client import RateLimitError, fetch_recent_papers

# ── Config environment ─────────────────────────────────────────────────────────

CONFIG_ENV    = os.environ.get("CONFIG_ENV", "dev")
RAIDAR_BASE   = os.environ.get("RAIDAR_BASE_BUCKET", "research-raidar")
CONFIG_BUCKET = f"{RAIDAR_BASE}-{CONFIG_ENV}"

# ── S3-backed config with warm-Lambda caching ──────────────────────────────────

_config: dict | None = None


def _load_config() -> dict:
    """Load config from S3; result is cached for the lifetime of a warm container."""
    global _config
    if _config is None:
        s3  = boto3.client("s3")
        obj = s3.get_object(Bucket=CONFIG_BUCKET, Key="config.json")
        raw = json.loads(obj["Body"].read())
        # Normalise research_interests: accept either a list or a plain string
        if isinstance(raw["research_interests"], list):
            raw["research_interests"] = "\n".join(f"- {r}" for r in raw["research_interests"])
        # Substitute [RESEARCH_INTERESTS] placeholder in scoring_system
        raw["scoring_system"] = raw["scoring_system"].replace(
            "[RESEARCH_INTERESTS]", raw["research_interests"]
        )
        _config = raw
    return _config


# ── Scored-paper history ──────────────────────────────────────────────────────

SEEN_KEY       = "seen.json"
SEEN_KEEP_DAYS = 30   # must exceed days_back, or papers would be scored twice


def _load_seen() -> dict[str, str]:
    """Return {lowercase paper id: date scored}; empty before the first run."""
    try:
        obj = boto3.client("s3").get_object(Bucket=CONFIG_BUCKET, Key=SEEN_KEY)
    except ClientError as e:
        if e.response["Error"]["Code"] == "NoSuchKey":
            return {}
        raise
    return json.loads(obj["Body"].read())


def _save_seen(seen: dict[str, str], scored: list[dict]) -> None:
    """Add newly scored papers to the history and drop old entries."""
    today  = datetime.now(timezone.utc).date()
    oldest = str(today - timedelta(days=SEEN_KEEP_DAYS))
    kept   = {k: d for k, d in seen.items() if d >= oldest}
    kept.update({p["id"].lower(): str(today) for p in scored})
    boto3.client("s3").put_object(Bucket=CONFIG_BUCKET, Key=SEEN_KEY, Body=json.dumps(kept))


# ── Scoring ───────────────────────────────────────────────────────────────────

def score_papers(papers: list[dict], scoring_system: str, claude_model: str) -> list[dict]:
    """Send a batch of abstracts to Claude via Bedrock and return scored results."""
    client = boto3.client("bedrock-runtime")

    lines = []
    for p in papers:
        lines.append(
            f'ID: {p["id"]}\nTitle: {p["title"]}\nAbstract: {p["abstract"][:600]}'
        )
    user_content = "\n\n---\n\n".join(lines)

    response = client.invoke_model(
        modelId=claude_model,
        body=json.dumps({
            "anthropic_version": "bedrock-2023-05-31",
            "max_tokens": 4096,
            "system": scoring_system,
            "messages": [{"role": "user", "content": user_content}],
        }),
    )

    raw = json.loads(response["body"].read())["content"][0]["text"].strip()
    # Strip accidental markdown fences if the model adds them
    raw = re.sub(r"^```[a-z]*\n?", "", raw)
    raw = re.sub(r"\n?```$", "", raw)

    scored    = json.loads(raw)
    score_map = {s["id"]: s for s in scored}
    results   = []
    for p in papers:
        s = score_map.get(p["id"], {})
        results.append({**p, "score": s.get("score", 0.0), "reason": s.get("reason", "")})
    return results


def _dedupe(papers: list[dict]) -> list[dict]:
    """Drop repeats across sources (a bioRxiv preprint is also in Europe PMC under its DOI)."""
    seen, unique = set(), []
    for p in papers:
        key = p["id"].lower()
        if key not in seen:
            seen.add(key)
            unique.append(p)
    return unique


# ── Retry scheduling ──────────────────────────────────────────────────────────

def _schedule_retry(attempt: int, fn_arn: str, retry_interval_minutes: int) -> None:
    run_at = datetime.now(timezone.utc) + timedelta(minutes=retry_interval_minutes)
    name   = f"{RAIDAR_BASE}-retry-{attempt}-{run_at.strftime('%Y%m%d')}"
    scheduler = boto3.client("scheduler")
    try:
        scheduler.create_schedule(
            Name=name,
            ScheduleExpression=f"at({run_at.strftime('%Y-%m-%dT%H:%M:%S')})",
            Target={
                "Arn": fn_arn,
                "RoleArn": os.environ["SCHEDULER_ROLE_ARN"],
                "Input": json.dumps({"attempt": attempt}),
            },
            FlexibleTimeWindow={"Mode": "OFF"},
            ActionAfterCompletion="DELETE",
        )
    except scheduler.exceptions.ConflictException:
        print(f"Retry schedule '{name}' already exists — already queued, skipping")


# ── Lambda entrypoint ─────────────────────────────────────────────────────────

def handler(event, context):
    cfg = _load_config()

    categories             = cfg["categories"]
    max_fetch              = cfg["max_fetch"]
    arxiv_filters          = cfg.get("arxiv_filters", {})
    days_back              = cfg.get("days_back", 7)
    biorxiv_servers        = cfg.get("biorxiv_servers", [])
    biorxiv_max_fetch      = cfg.get("biorxiv_max_fetch", 0)
    biorxiv_categories     = cfg.get("biorxiv_categories", [])
    europepmc_query        = cfg.get("europepmc_query", "")
    europepmc_max_fetch    = cfg.get("europepmc_max_fetch", 0)
    agrirxiv_max_fetch     = cfg.get("agrirxiv_max_fetch", 0)
    top_n                  = cfg["top_n"]
    min_score              = cfg["min_score"]
    claude_model           = cfg["claude_model"]
    scoring_system         = cfg["scoring_system"]
    retry_interval_minutes = cfg["retry_interval_minutes"]
    max_retry_attempts     = cfg["max_retry_attempts"]

    seen    = _load_seen()
    attempt = event.get("attempt", 1)
    print(f"Fetching up to {max_fetch} arXiv papers from {categories} (attempt {attempt})")

    try:
        papers = fetch_recent_papers(categories, max_fetch, days_back, seen, arxiv_filters)
    except RateLimitError:
        if attempt >= max_retry_attempts:
            print(f"Rate limited on attempt {attempt}, max retries reached — giving up")
            return {"statusCode": 429, "body": "rate limit exceeded, giving up"}
        _schedule_retry(attempt + 1, context.invoked_function_arn, retry_interval_minutes)
        print(f"Rate limited on attempt {attempt}, retry {attempt + 1} scheduled in {retry_interval_minutes} min")
        return {"statusCode": 429, "body": f"rate limited, retry {attempt + 1} scheduled"}

    print(f"Fetched {len(papers)} new arXiv papers from the last {days_back} days")

    if biorxiv_servers and biorxiv_max_fetch:
        print(f"Fetching up to {biorxiv_max_fetch} bioRxiv/medRxiv papers from {biorxiv_servers}"
              f" in {biorxiv_categories or 'all subjects'}")
        try:
            biorxiv_papers = biorxiv_client.fetch_recent_papers(
                biorxiv_servers, biorxiv_max_fetch, biorxiv_categories, days_back, seen
            )
            print(f"Fetched {len(biorxiv_papers)} new bioRxiv/medRxiv papers from the last {days_back} days")
            papers.extend(biorxiv_papers)
        except biorxiv_client.RateLimitError as e:
            print(f"bioRxiv/medRxiv rate limited — skipping and continuing with arXiv only: {e}")

    if europepmc_query and europepmc_max_fetch:
        print(f"Fetching up to {europepmc_max_fetch} Europe PMC papers")
        try:
            epmc_papers = europepmc_client.fetch_recent_papers(
                europepmc_query, europepmc_max_fetch, days_back, seen
            )
            print(f"Fetched {len(epmc_papers)} new Europe PMC papers indexed in the last {days_back} days")
            papers.extend(epmc_papers)
        except Exception as e:
            # Europe PMC is slow and intermittently 503s; never let it block the digest
            print(f"Europe PMC fetch failed — continuing without it: {type(e).__name__}: {e}")

    if agrirxiv_max_fetch:
        print(f"Fetching up to {agrirxiv_max_fetch} agriRxiv papers")
        try:
            agrirxiv_papers = agrirxiv_client.fetch_recent_papers(agrirxiv_max_fetch, days_back, seen)
            print(f"Fetched {len(agrirxiv_papers)} new agriRxiv papers registered in the last {days_back} days")
            papers.extend(agrirxiv_papers)
        except Exception as e:
            print(f"agriRxiv fetch failed — continuing without it: {type(e).__name__}: {e}")

    papers = _dedupe(papers)
    print(f"Total papers to score: {len(papers)}")

    if not papers:
        print("No new papers today — skipping digest")
        return {"statusCode": 200, "body": "no papers"}

    # Score in batches of 20 to stay within token limits
    batch_size = 20
    all_scored = []
    for i in range(0, len(papers), batch_size):
        batch = papers[i : i + batch_size]
        print(f"Scoring batch {i//batch_size + 1} ({len(batch)} papers)")
        try:
            all_scored.extend(score_papers(batch, scoring_system, claude_model))
        except json.JSONDecodeError as e:
            # Not recorded as seen, so the next run picks these papers up again
            print(f"Batch {i//batch_size + 1} returned invalid JSON — skipping until next run: {e}")

    top = sorted(
        (p for p in all_scored if p["score"] >= min_score),
        key=lambda p: p["score"],
        reverse=True,
    )[:top_n]

    if not all_scored:
        raise RuntimeError("Every scoring batch returned invalid JSON")

    if not top:
        _save_seen(seen, all_scored)
        print(f"No papers scored above {min_score} today")
        return {"statusCode": 200, "body": "no qualifying papers"}

    email_client.send_digest(top, len(papers), categories)
    print(f"Email digest sent: {len(top)} papers")

    try:
        _save_seen(seen, all_scored)
    except Exception as e:
        # Raising here would make Lambda retry the event and send the email again
        print(f"Saving scored-paper history failed — next digest may repeat papers: {type(e).__name__}: {e}")

    try:
        slack_client.send_digest(top, len(papers), categories)
        print("Slack digest sent")
    except Exception as e:
        print(f"Slack delivery failed (non-fatal): {e}")

    return {
        "statusCode": 200,
        "body": json.dumps({
            "fetched": len(papers),
            "scored":  len(all_scored),
            "sent":    len(top),
            "top_scores": [{"title": p["title"][:60], "score": p["score"]} for p in top],
        }),
    }
