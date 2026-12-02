"""Calls Claude to turn a design request into a feature plan.

Uses the official ``anthropic`` Python SDK. Inside Fusion the SDK is vendored
into the add-in's ``lib`` folder (see README / the Settings panel's
"Install dependencies" button), so this module adds that folder to sys.path.
"""

import json
import os
import sys
import time

from . import prompts
from .schema import PLAN_SCHEMA

LIB_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "lib")

DEFAULT_MODEL = "claude-opus-5-5"
MODELS = [
    ("claude-opus-5-5", "Opus 5.5 · best"),
    ("claude-sonnet-5-5", "Sonnet 5.5 · faster"),
    ("claude-fable-5-2", "Fable 5.2 · most capable"),
]
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AIError(Exception):
    pass


def _import_sdk():
    if os.path.isdir(LIB_DIR) and LIB_DIR not in sys.path:
        sys.path.insert(0, LIB_DIR)
    try:
        import anthropic  # noqa: F401
    except ImportError as exc:
        raise AIError(
            "The Anthropic Python SDK is not installed for Fusion's Python. "
            "Open Settings and click 'Install dependencies' (details in the README). ({})".format(exc)
        )
    return sys.modules["anthropic"]


def sdk_available():
    try:
        _import_sdk()
        return True
    except AIError:
        return False


def _extract_json(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise AIError("Claude did not return a JSON plan.")
    return json.loads(text[start:end + 1])


def generate_plan(api_key, request, profile, images=None, reference=None, previous_plan=None,
                  issues=None, model=DEFAULT_MODEL, effort="high", on_progress=None, cancelled=None):
    """Return (plan_dict, info). Runs synchronously; call it from a worker thread."""
    anthropic = _import_sdk()
    if not api_key:
        raise AIError("No Anthropic API key. Add one in Settings or set ANTHROPIC_API_KEY.")

    client = anthropic.Anthropic(api_key=api_key, max_retries=2, timeout=900)
    content = prompts.build_user_content(request, profile, images, reference, previous_plan, issues)
    kwargs = dict(
        model=model,
        max_tokens=64000,
        system=prompts.SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        thinking={"type": "adaptive", "display": "summarized"},
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": PLAN_SCHEMA}},
    )

    def progress(stage, detail=""):
        if on_progress:
            on_progress(stage, detail)

    def run(use_fallbacks):
        call = dict(kwargs)
        if use_fallbacks:
            call["betas"] = [FALLBACK_BETA]
            call["fallbacks"] = "default"
        chars = 0
        last = 0.0
        with client.beta.messages.stream(**call) as stream:
            for event in stream:
                if cancelled and cancelled():
                    raise AIError("Cancelled.")
                if event.type == "content_block_delta":
                    d = event.delta
                    now = time.time()
                    if d.type == "thinking_delta":
                        if now - last > 0.4:
                            progress("thinking", (d.thinking or "")[-160:])
                            last = now
                    elif d.type == "text_delta":
                        chars += len(d.text)
                        if now - last > 0.4:
                            progress("writing", "{} characters of plan".format(chars))
                            last = now
            return stream.get_final_message()

    progress("sending", "Contacting {}".format(model))
    try:
        try:
            message = run(use_fallbacks=True)
        except TypeError:
            # Older SDK without the `fallbacks` argument.
            message = run(use_fallbacks=False)
        except anthropic.BadRequestError as exc:
            if "fallback" in str(exc).lower():
                message = run(use_fallbacks=False)
            else:
                raise
    except anthropic.AuthenticationError:
        raise AIError("The API key was rejected. Check it in Settings.")
    except anthropic.RateLimitError:
        raise AIError("Rate limited by the API. Wait a minute and try again.")
    except anthropic.APIStatusError as exc:
        raise AIError("API error {}: {}".format(exc.status_code, getattr(exc, "message", exc)))
    except anthropic.APIConnectionError as exc:
        raise AIError("Could not reach the Anthropic API: {}".format(exc))

    if message.stop_reason == "refusal":
        raise AIError("Claude declined this request.")
    if message.stop_reason == "max_tokens":
        raise AIError("The plan was cut off (too long). Try a simpler request.")

    texts = [b.text for b in message.content if getattr(b, "type", "") == "text"]
    if not texts:
        raise AIError("Claude returned no plan.")
    try:
        plan = _extract_json(texts[-1])
    except (ValueError, AIError):
        plan = _extract_json("".join(texts))
    usage = getattr(message, "usage", None)
    info = {
        "model": getattr(message, "model", model),
        "input_tokens": getattr(usage, "input_tokens", 0) if usage else 0,
        "output_tokens": getattr(usage, "output_tokens", 0) if usage else 0,
    }
    return plan, info
