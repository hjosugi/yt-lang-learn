"""One catalogue for the settings page, validation and CLI arguments."""

import json
from pathlib import Path

CATALOGUE = json.loads(Path(__file__).with_name("models.json").read_text(encoding="utf-8"))
OPTIONS = {name: entry["models"] for name, entry in CATALOGUE.items()}
FIELDS = {f"{name}_{key}" for name in OPTIONS for key in ("model", "effort")}


def selection(provider: str, level: str, settings: dict | None = None) -> tuple[str, str]:
    """Old quality presets seed the controls until the user chooses a model directly."""
    options = OPTIONS[provider]
    model, effort = CATALOGUE[provider]["defaults"][level]
    values = settings or {}
    model = values.get(f"{provider}_model", model)
    if model not in options:  # a newer catalogue removed a model
        model = next(iter(options))
    effort = values.get(f"{provider}_effort", effort)
    return model, effort if effort in options[model] else options[model][0]


def defaults(saved: dict) -> dict:
    result = {}
    for name in OPTIONS:
        model, effort = selection(name, saved["ai_quality"], saved)
        result[f"{name}_model"] = model
        result[f"{name}_effort"] = effort
    return result


def validate(values: dict, current: dict) -> None:
    for name, options in OPTIONS.items():
        model, effort = f"{name}_model", f"{name}_effort"
        if model not in values and effort not in values:
            continue
        pick = values.get(model, current[model])
        if not isinstance(pick, str) or pick not in options:
            raise ValueError("一覧にあるモデルを選んでください")
        if effort in values and values[effort] not in options[pick]:
            raise ValueError("このモデルで使える推論の強さを選んでください")
        if current[effort] not in options[pick]:
            values.setdefault(effort, options[pick][0])
