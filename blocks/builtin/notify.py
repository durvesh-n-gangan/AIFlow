import json

import requests
from django.conf import settings

from ..base import Block, cfg, inp, outp, register
from ..context import BlockError


@register
class NotifyBlock(Block):
    key = "notify"
    label = "Notify"
    category = "Integrations"
    description = "Send an email or POST to a webhook (Slack/Discord-style) — value passes through."
    icon = "✉"
    inputs = [inp("value", "any", required=False)]
    outputs = [outp("value", "any"), outp("sent", "boolean")]
    config = [
        cfg("channel", "select", "Channel", default="email", options=[
            {"value": "email", "label": "Email"},
            {"value": "webhook", "label": "Webhook (POST JSON)"},
        ]),
        cfg("to", "text", "To (email)", placeholder="you@example.com",
            help="Leave blank to use the notification email from Settings."),
        cfg("subject", "text", "Subject", default="AIFlow: pipeline update"),
        cfg("message", "textarea", "Message", rows=4,
            placeholder="Run finished. Result:\n{{input.value}}"),
        cfg("webhook_url", "text", "Webhook URL", placeholder="https://hooks.slack.com/..."),
    ]

    def run(self, ctx):
        value = ctx.inputs.get("value")
        message = ctx.conf("message") or ""
        if not message and value is not None:
            message = value if isinstance(value, str) else json.dumps(value, default=str, indent=2)
        channel = ctx.config.get("channel") or "email"
        sent = False
        if channel == "webhook":
            url = (ctx.conf("webhook_url") or "").strip()
            if not url.startswith(("http://", "https://")):
                raise BlockError("Webhook URL must start with http(s)://")
            try:
                resp = requests.post(url, json={"text": message[:4000]},
                                     timeout=settings.AIFLOW["HTTP_BLOCK_TIMEOUT"])
                sent = 200 <= resp.status_code < 300
                ctx.log(f"Webhook → HTTP {resp.status_code}")
            except requests.RequestException as exc:
                raise BlockError(f"Webhook failed: {exc}")
        else:
            to = (ctx.conf("to") or ctx.services.user_settings.get("notify_email") or "").strip()
            if not to:
                raise BlockError("No recipient: set one on the block or in Settings → notification email.")
            ctx.services.send_email(to, ctx.conf("subject") or "AIFlow", message)
            ctx.log(f"Email sent to {to}")
            sent = True
        return {"value": value, "sent": sent}
