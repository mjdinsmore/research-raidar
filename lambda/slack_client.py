"""Slack Bot API delivery for Research rAIdar digests."""

import json
import os

import boto3
import requests

_SECRET_NAME = os.environ.get("RAIDAR_SLACK_SECRET_NAME", "")
_CHANNEL = os.environ.get("RAIDAR_SLACK_CHANNEL", "research-raidar")

_SLACK_POST_URL = "https://slack.com/api/chat.postMessage"

# ── Slack tokens cache (warm Lambda reuse) ───────────────────────────────────

_slack_tokens: dict | None = None


def _get_slack_tokens() -> dict | None:
    """Fetch Slack tokens from Secrets Manager; cached for warm containers.

    Secret is JSON: {"bot_token": "xoxb-...", "app_token": "xapp-..."}
    """
    global _slack_tokens
    if _slack_tokens is None:
        if not _SECRET_NAME:
            return None
        sm = boto3.client("secretsmanager")
        secret = sm.get_secret_value(SecretId=_SECRET_NAME)
        _slack_tokens = json.loads(secret["SecretString"])
    return _slack_tokens


def _get_bot_token() -> str | None:
    """Return the bot token, or None if not configured."""
    tokens = _get_slack_tokens()
    return tokens.get("bot_token") if tokens else None


# ── Public interface ─────────────────────────────────────────────────────────

def send_digest(top_papers: list[dict], total_fetched: int, categories: list[str]) -> None:
    """Format and send the digest to Slack. No-op if bot token is not configured."""
    token = _get_bot_token()
    if not token:
        return
    blocks = _format_blocks(top_papers, total_fetched, categories)
    _send(token, blocks)


def _format_blocks(top_papers: list[dict], total_fetched: int, categories: list[str]) -> list[dict]:
    """Build Slack Block Kit blocks for the digest message."""
    from datetime import date

    today = date.today().strftime("%a %b %-d")
    header = f"Research rAIdar {today} — top {len(top_papers)} of {total_fetched} papers"

    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": header}},
        {"type": "divider"},
    ]

    for i, p in enumerate(top_papers, 1):
        cats = " · ".join(p["categories"][:3])
        blocks.append({
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*{i}. <{p['url']}|{p['title']}>*\n"
                    f"_{p['authors']}_\n"
                    f"{p['reason']}\n"
                    f"`Score {int(p['score'])}` · {cats}"
                ),
            },
        })

    blocks.append({"type": "divider"})
    blocks.append({
        "type": "context",
        "elements": [{"type": "mrkdwn", "text": f"Categories: {', '.join(categories)}"}],
    })

    return blocks


# ── Slack API delivery ──────────────────────────────────────────────────────

class SlackApiError(Exception):
    """Raised when the Slack API returns ok=false."""


def _send(token: str, blocks: list[dict]) -> None:
    resp = requests.post(
        _SLACK_POST_URL,
        headers={"Authorization": f"Bearer {token}"},
        json={"channel": _CHANNEL, "blocks": blocks, "unfurl_links": False, "unfurl_media": False},
        timeout=10,
    )
    resp.raise_for_status()
    body = resp.json()
    if not body.get("ok"):
        raise SlackApiError(f"Slack API error: {body.get('error', 'unknown')}")
