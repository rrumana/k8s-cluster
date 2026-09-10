#!/usr/bin/env python3
"""Fail-closed fix for vLLM logging the resolved API key at startup."""
from pathlib import Path

p = Path("/usr/local/lib/python3.12/dist-packages/vllm/entrypoints/serve/utils/api_utils.py")
s = p.read_text()
old = '''def log_non_default_args(args: Namespace | EngineArgs):
    non_default_args = get_non_default_args(args)
    logger.info("non-default args: %s", non_default_args)'''
new = '''_QWEN_PILOT_REDACT_LOG_ARGS = frozenset({"api_key"})


def _qwen_pilot_redact_non_default(values: dict[str, Any]) -> dict[str, Any]:
    for key in _QWEN_PILOT_REDACT_LOG_ARGS:
        value = values.get(key)
        if value:
            values[key] = [f"<redacted:{len(value)} value(s)>"] if isinstance(value, (list, tuple)) else "<redacted>"
    return values


def log_non_default_args(args: Namespace | EngineArgs):
    non_default_args = _qwen_pilot_redact_non_default(get_non_default_args(args))
    logger.info("non-default args: %s", non_default_args)'''
if new in s:
    raise SystemExit(0)
if s.count(old) != 1:
    raise SystemExit("API-key log-redaction source lock did not match exactly once")
p.write_text(s.replace(old, new))
check = p.read_text()
if old in check or "_qwen_pilot_redact_non_default(get_non_default_args(args))" not in check:
    raise SystemExit("API-key log redaction verification failed")
