"""Move saved model pins forward when a newer version of the same family ships.

Pickers already show only the newest model per family; saved spawn defaults,
capability profiles and worker fallback stored a version and stayed on it.

``seen`` remembers the newest version already handled per family, so a pin
moves once per release and an older model picked on purpose afterwards stays.
"""

from __future__ import annotations

import copy
import re
from typing import Dict, List, Tuple

from ccc_server.model_discovery import model_family_version

# Catalog sources that come from a vendor or CLI model list. Ids only ever seen
# in transcripts or typed as an override must not pull defaults forward.
_LISTED_SOURCES = frozenset({
    "curated", "anthropic-api-docs", "anthropic-models-overview",
    "codex-cli", "codex-cache",
})
_PIN = {
    "claude": re.compile(r"(claude-)?(?:fable|mythos|opus|sonnet|haiku)-\d+(?:-\d{1,2})?(\[1m\])?"),
    "codex": re.compile(r"()gpt-\d+(?:\.\d+)?(?:-[a-z]+)*()"),
}


def latest_by_family(catalog: dict) -> Dict[str, Tuple[Tuple[int, ...], str]]:
    latest: Dict[str, Tuple[Tuple[int, ...], str]] = {}
    for engine in _PIN:
        for row in (catalog.get(engine) or {}).get("models") or []:
            sources = set(row.get("sources") or ()) | {row.get("source")}
            if (row.get("available") is False or row.get("policy_blocked")
                    or not sources & _LISTED_SOURCES):
                continue
            model = str(row.get("id") or "")
            if not _PIN[engine].fullmatch(model):
                continue
            family, version = model_family_version(engine, model)
            key = f"{engine}:{family}"
            if key not in latest or version > latest[key][0]:
                latest[key] = (version, model)
    return latest


def roll_forward(config: dict, catalog: dict, seen: dict):
    """Return ``(new_config, new_seen, changes)`` without touching the inputs."""
    latest = latest_by_family(catalog)
    result = copy.deepcopy(config)
    changes: List[dict] = []

    def newer(engine, model, where):
        match = _PIN.get(engine) and _PIN[engine].fullmatch(str(model or ""))
        if not match:
            return model
        family, version = model_family_version(engine, model)
        key = f"{engine}:{family}"
        if key not in latest:
            return model
        top, top_id = latest[key]
        if top <= version or top <= tuple(seen.get(key) or ()):
            return model
        successor = top_id
        if engine == "claude":
            prefix, suffix = match.group(1) or "", match.group(2) or ""
            successor = prefix + top_id.removeprefix("claude-").removesuffix("[1m]") + suffix
        changes.append({"where": where, "from": model, "to": successor})
        return successor

    models = result.get("models")
    if isinstance(models, dict):
        for engine in _PIN:
            if models.get(engine):
                models[engine] = newer(engine, models[engine], f"models.{engine}")

    if result.get("worker_model"):
        engine = result.get("worker_engine") or "claude"
        result["worker_model"] = newer(engine, result["worker_model"], "worker_model")

    documents = [("worker_fallback", result.get("worker_fallback"))]
    profiles = result.get("model_profiles")
    if isinstance(profiles, dict):
        documents += [(f"model_profiles.{name}", doc) for name, doc in profiles.items()]
    for where, doc in documents:
        rows = doc.get("models") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            continue
        kept, pairs = [], set()
        for row in rows:
            if isinstance(row, dict):
                row["model"] = newer(row.get("engine"), row.get("model"), where)
                # Two versions of one family collapse into one entry.
                pair = (row.get("engine"), str(row.get("model")).removeprefix("claude-"))
                if pair in pairs:
                    continue
                pairs.add(pair)
            kept.append(row)
        doc["models"] = kept

    new_seen = dict(seen)
    for key, (version, _model) in latest.items():
        if version > tuple(new_seen.get(key) or ()):
            new_seen[key] = list(version)
    return result, new_seen, changes
