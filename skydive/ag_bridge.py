"""Direct bridge to Antigravity's local ConversationService (documented Connect HTTP+JSON API).

Allows SkyDive to execute complex Antigravity AI voice/text commands even from the
left-sidebar Global view or global hotkeys (when iframe app.sendMessage is unavailable),
exclusively using Antigravity's built-in AI (defaulting to fast 'flash' model).
"""

from __future__ import annotations

import json
import logging
import os
import urllib.request
from typing import Any

log = logging.getLogger("skydive.ag_bridge")


def get_bridge_env() -> tuple[str, str, str]:
    addr = (os.environ.get("ANTIGRAVITY_LS_ADDRESS") or "").strip()
    token = (os.environ.get("ANTIGRAVITY_CSRF_TOKEN") or "").strip()
    project_id = (os.environ.get("ANTIGRAVITY_PROJECT_ID") or "").strip()
    return addr, token, project_id


def is_bridge_available() -> bool:
    addr, token, _ = get_bridge_env()
    return bool(addr and token)


def dispatch_to_antigravity_conversation(
    prompt: str,
    title: str = "SkyDive 语音指令",
    model: str = "flash",
    timeout_sec: float = 6.0,
) -> dict[str, Any]:
    """Create a fresh lightweight Antigravity conversation and immediately submit the prompt."""
    addr, token, project_id = get_bridge_env()
    if not addr or not token:
        return {"ok": False, "error": "no_ls_env"}

    url = f"http://{addr}/product.v1.ConversationService/CreateConversation"
    payload: dict[str, Any] = {
        "title": title[:48],
        "model": model,
        "tags": ["skydive-voice"],
        "prompt": [{"text": prompt}],
    }
    if project_id:
        payload["projectId"] = project_id

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Connect-Protocol-Version": "1",
            "x-antigravity-csrf-token": token,
        },
    )
    try:
        # Bypass any HTTP proxy for local Antigravity language server loopback calls
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw) if raw.strip() else {}
            conv = data.get("conversation") or {}
            return {
                "ok": True,
                "conversation_id": conv.get("id", ""),
                "model": model,
            }
    except Exception as e:
        log.warning("ConversationService dispatch failed: %s", e)
        return {"ok": False, "error": str(e)}
