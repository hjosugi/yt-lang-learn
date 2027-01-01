"""Read answer text only. The tools' progress, usage and reasoning events are never subtitles."""

from __future__ import annotations

import codecs
import json
import os
import selectors
import subprocess
import tempfile
import time
from functools import lru_cache

from . import allowance


@lru_cache(maxsize=4)
def _flags(provider):
    if provider == "hermes":  # -z prints the final answer on stdout.
        return []
    subcommand = ["exec"] if provider in ("muse", "codex") else []
    try:
        with tempfile.TemporaryDirectory(prefix="ytll-help-") as cwd:
            help_text = subprocess.run(
                [provider, *subcommand, "--help"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=5,
                text=True,
                errors="replace",
                cwd=cwd,
                env=allowance.environment(),
            ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    if provider == "claude":
        if "--include-partial-messages" in help_text and "stream-json" in help_text:
            return ["--output-format", "stream-json", "--verbose", "--include-partial-messages"]
        return []
    return ["--json"] if "--json" in help_text else []


class Answer:
    def __init__(self, provider, publish):
        self.provider = provider
        self.publish = publish
        self.text = ""
        self.final = None
        self.failed = False

    def feed(self, line):
        if not self.provider:
            self.append(line)
            return
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            return
        if not isinstance(event, dict):
            return
        kind = event.get("type")
        if self.provider == "claude":
            if kind == "stream_event" and isinstance(event.get("event"), dict):
                delta = event["event"].get("delta")
                if isinstance(delta, dict) and delta.get("type") == "text_delta":
                    self.append(delta.get("text"))
            elif kind == "result":
                self.final = event.get("result")
                self.failed = bool(event.get("is_error"))
        elif self.provider == "codex":
            item = event.get("item")
            if kind == "item.completed" and isinstance(item, dict) and item.get("type") == "agent_message":
                self.text = ""
                self.append(item.get("text"))
            elif kind == "turn.failed":
                self.failed = True
        elif self.provider == "muse":
            payload = event.get("payload")
            if event.get("payload_type") == "run.output.delta" and isinstance(payload, dict):
                self.append(payload.get("text"))
            elif event.get("payload_type") == "run.terminal.failed":
                self.failed = True

    def append(self, text):
        if isinstance(text, str) and text:
            self.text += text
            if "]" in text:
                self.publish(self.text)


def run(provider, args, stdin, cwd, env, timeout, publish):
    """A single invocation. Fall back to ordinary stdout on CLIs without event output."""
    flags = _flags(provider)
    if flags:
        at = 1 if provider == "claude" else 2
        args = [*args[:at], *flags, *args[at:]]
    answer = Answer(provider if flags else None, publish)
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as errors:
        if stdin:
            source.write(stdin.encode())
            source.seek(0)
        with (
            subprocess.Popen(
                args, stdin=source, stdout=subprocess.PIPE, stderr=errors, cwd=cwd, env=env
            ) as process,
            selectors.DefaultSelector() as selector,
        ):
            deadline = time.monotonic() + timeout
            selector.register(process.stdout, selectors.EVENT_READ)
            pending = ""
            decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
            try:
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise subprocess.TimeoutExpired(args, timeout)
                    block = os.read(process.stdout.fileno(), 65536)
                    chunk = decoder.decode(block, final=not block)
                    if flags:
                        lines = (pending + chunk).split("\n")
                        pending = lines.pop()
                        for line in lines:
                            answer.feed(line)
                    else:
                        answer.feed(chunk)
                    if not block:
                        if pending:
                            answer.feed(pending)
                        break
                code = process.wait(timeout=max(0, deadline - time.monotonic()))
            finally:
                if process.poll() is None:
                    process.kill()
            errors.seek(max(0, errors.tell() - 8000))
            detail = errors.read().decode(errors="replace")
    if answer.provider == "claude" and not isinstance(answer.final, str):
        answer.failed = True  # The pipe closed before the mandatory result event.
    output = answer.final if isinstance(answer.final, str) else answer.text
    return subprocess.CompletedProcess(args, code or int(answer.failed), output, detail)
