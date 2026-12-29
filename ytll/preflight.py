"""Check the actual translator with one fixed subtitle before enabling it."""

import json
import shutil
import subprocess
import threading

from . import ai, allowance, localmt, models
from .db import now
from .text import Unit

# The test only sends a built-in line in the selected learning language.
SAMPLES = {
    "en": "I left my umbrella on the train.",
    "ja": "電車に傘を忘れました。",
    "ko": "기차에 우산을 두고 내렸어요.",
    "zh-Hans": "我把伞忘在火车上了。",
    "zh-Hant": "我把傘忘在火車上了。",
    "es": "Me dejé el paraguas en el tren.",
    "fr": "J’ai oublié mon parapluie dans le train.",
    "de": "Ich habe meinen Regenschirm im Zug vergessen.",
    "it": "Ho dimenticato l’ombrello sul treno.",
    "pt": "Esqueci meu guarda-chuva no trem.",
    "ru": "Я забыл зонт в поезде.",
    "id": "Payung saya tertinggal di kereta.",
    "th": "ฉันลืมร่มไว้บนรถไฟ",
    "vi": "Tôi để quên ô trên tàu.",
    "ar": "نسيت مظلتي في القطار.",
    "hi": "मैं अपनी छतरी ट्रेन में भूल गया।",
}


def readiness(name: str) -> str:
    """No model calls here. Installation and login alone don't prove inference works."""
    if name == "local":
        return "installed" if localmt.installed() else "missing"
    if not shutil.which(name):
        return "missing"
    commands = {"codex": ["codex", "login", "status"], "claude": ["claude", "auth", "status", "--json"]}
    if name not in commands:
        return "installed"
    try:
        check = subprocess.run(
            commands[name],
            env=allowance.environment(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
        if name == "claude":
            signed_in = json.loads(check.stdout).get("loggedIn")
        else:
            signed_in = check.returncode == 0
        return "signed_in" if signed_in else "login"
    except (OSError, ValueError, subprocess.TimeoutExpired, AttributeError):
        return "unknown"


def selection(body: dict, current: dict) -> dict:
    name = body.get("ai")
    if not isinstance(name, str) or name not in (*models.OPTIONS, "local", "auto"):
        raise ValueError("翻訳方法を選んでください。")
    if name == "local" and {current["learning"], current["native"]} != {"en", "ja"}:
        raise ValueError("端末内翻訳には英語と日本語を選んでください。")
    values = {"ai": name}
    for provider in providers(name):
        if provider in models.OPTIONS:
            for suffix in ("model", "effort"):
                key = f"{provider}_{suffix}"
                values[key] = body.get(key, current[key])
    models.validate(values, current)
    return values


def providers(choice):
    return ai.ORDER if choice == "auto" else (choice,)


class Preflight:
    def __init__(self, engine):
        self.engine = engine
        self._busy = threading.Lock()
        self.last = None

    def confirmed(self, settings):
        last = self.last
        if not last or last["languages"] != [settings["native"], settings["learning"]]:
            return None
        if any(settings[k] != v for k, v in last["values"].items()):
            return None
        return {"provider": last["provider"], "at": last["at"]}

    def status(self, body):
        current = self.engine.store.settings()
        values = selection(body, current)
        state = {p: readiness(p) for p in providers(values["ai"])}
        last = self.last
        paused = [
            p
            for p, check in state.items()
            if check in ("installed", "signed_in") and p not in self.engine.ai.candidates(values["ai"])
        ]
        active = (
            last
            and last["provider"] not in paused
            and last["values"] == values
            and last["languages"] == [current["native"], current["learning"]]
        )
        return {
            "state": state,
            "paused": paused,
            "issues": {name: self.engine.ai.issue(name) for name in paused},
            "last": last if active and state[last["provider"]] in ("installed", "signed_in") else None,
        }

    def apply(self, body):
        if not self._busy.acquire(blocking=False):
            raise ValueError("翻訳テスト中です。終了後にもう一度試してください。")
        try:
            return self._apply(body)
        finally:
            self._busy.release()

    def _apply(self, body):
        store = self.engine.store
        before = store.settings()
        values = selection(body, before)
        settings = before | values
        # A failed switch must not erase the proof for the unchanged active settings.
        if self.last and self.last["values"] == values:
            self.last = None
        local = values["ai"] == "local"
        target = "ja" if local else settings["native"]
        source = "en" if local else settings["learning"]
        if source not in SAMPLES or target == source:
            source = "ja" if target == "en" else "en"
        sample = SAMPLES[source]
        batch = [Unit(0, 2000, sample)]
        if local:
            if not localmt.installed():
                raise ValueError("英日モデルをダウンロードしてください。")
            provider = "local"
            result = self.engine.japanese.translate(batch)
        else:
            prompt = ai.cue_prompt(batch, [], [], source, target)
            errors = []
            for provider in providers(values["ai"]):
                if not shutil.which(provider):
                    errors.append(f"{provider} が見つかりません。")
                    continue
                try:
                    answer = ai.run_cli(
                        provider, prompt, settings["ai_quality"], timeout=60, settings=settings
                    )
                    result = ai.read_cues(ai.read_json(answer), batch)
                    break
                except ai.AIError as error:
                    errors.append(f"{provider}　{ai.failure_hint(provider, str(error))}")
            else:
                raise ValueError(" ".join(errors))
        if not result or not result[0][1].strip() or result[0][1].strip() == sample:
            raise ValueError("見本の訳が空か原文と同じです。翻訳設定を確認してください。")
        with store.transaction():
            current = store.settings()
            if any(current[k] != before[k] for k in (*values, "native", "learning")):
                raise ValueError("テスト中に設定が変わりました。画面を更新してください。")
            saved = store.update_settings(values)
        self.engine.translator_ready(provider)
        self.last = {
            "values": values,
            "languages": [saved["native"], saved["learning"]],
            "sample": sample,
            "translation": result[0][1][:300],
            "provider": provider,
            "at": now(),
        }
        return {"settings": saved, "last": self.last}
