"""Tell voices apart on this machine, without sending any sound elsewhere.

A video is heard in slots of a minute, from the playhead on. Inside a slot, a segmentation model
finds who speaks when. The voice itself, turned into a vector, then links a speaker to the ones
known from earlier slots, so results are kept and work can go on later from any position.

The library keeps Python from doing anything else while it computes, and the server must go on
answering. So it runs in a process of its own, which ends when it has had nothing to do for a while.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import threading
from collections import Counter
from pathlib import Path

from .ai import AIError
from .asr import RATE
from .db import Store, data_dir
from .errors import log
from .localmt import download

SLOT_MS = 60_000
IDLE = 120  # seconds before the process is ended
THREADS = 3
SAME = 0.5  # cosine similarity: the same person scores 0.5-0.9 across slots, others mostly below 0.4
STRONG = 0.8  # until the specified people are found, merge long samples only on a strong match
CLOSE = 0.35  # enough for a few words, which describe a voice less exactly
NEW_MS = 2_500  # a voice has to say this much in a slot to become a new speaker
LIMIT = 24

FILES = {
    # MIT, CNRS: pyannote/segmentation-3.0 converted for sherpa-onnx.
    "segmentation.onnx": (
        "https://huggingface.co/csukuangfj/sherpa-onnx-pyannote-segmentation-3-0/resolve/"
        "9403a6902bb58e3d5ae8c7e77c3422de279db2e0/model.onnx",
        "220ad67ca923bef2fa91f2390c786097bf305bceb5e261d4af67b38e938e1079",
    ),
    # CC BY 4.0: WeSpeaker ResNet34-LM trained on VoxCeleb.
    "voice.onnx": (
        "https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
        "wespeaker_en_voxceleb_resnet34_LM.onnx",
        "ce2c5db3fb2c438f1d58de35577c951bc27ea0d41ef74968de4a480a1a59e39b",
    ),
}


def install() -> Path:
    folder = data_dir() / "models" / "speakers"
    for name, (url, digest) in FILES.items():
        download(url, folder / name, digest)
    return folder


# ---- the process that computes ----------------------------------------------------------------


def _load(folder: Path):
    import sherpa_onnx as so

    voice = so.SpeakerEmbeddingExtractorConfig(model=str(folder / "voice.onnx"), num_threads=THREADS)
    model = so.OfflineSpeakerSegmentationPyannoteModelConfig(
        model=str(folder / "segmentation.onnx"), window_shift_ratio=0.25
    )
    config = so.OfflineSpeakerDiarizationConfig(
        segmentation=so.OfflineSpeakerSegmentationModelConfig(pyannote=model, num_threads=THREADS),
        embedding=voice,
        clustering=so.FastClusteringConfig(num_clusters=-1, threshold=0.6),
        min_duration_on=0.3,
        min_duration_off=0.5,
    )
    return so.OfflineSpeakerDiarization(config), so.SpeakerEmbeddingExtractor(voice)


def _solo(segments):
    """Only learn a voice or assign its name where just that person was heard."""
    edges = []
    for start, end, speaker in segments:
        if start < end:
            edges.extend(((start, speaker, 1), (end, speaker, -1)))
    active = Counter()
    previous = 0
    clean = []
    for at, speaker, change in sorted(edges):
        if at > previous and len(active) == 1:
            only = next(iter(active))
            if clean and clean[-1][1:] == [previous, only]:
                clean[-1][1] = at
            else:
                clean.append([previous, at, only])
        active[speaker] += change
        if not active[speaker]:
            del active[speaker]
        previous = at
    return clean


def analyse(models, samples) -> dict:
    """{"segments": [[start_ms, end_ms, local speaker]], "prints": {local speaker: vector}}"""
    import numpy as np

    diarizer, extractor = models
    found = diarizer.process(samples).sort_by_start_time() if len(samples) >= RATE // 2 else []
    segments = _solo((round(s.start * 1000), round(s.end * 1000), int(s.speaker)) for s in found)
    prints = {}
    for speaker in {s[2] for s in segments}:
        # Long stretches first: they carry one voice more often than short ones do.
        parts = sorted((s for s in segments if s[2] == speaker), key=lambda s: s[0] - s[1])
        sound = np.concatenate([samples[a * RATE // 1000 : b * RATE // 1000] for a, b, _ in parts])[
            : 20 * RATE
        ]
        if len(sound) < RATE * 0.6:
            continue
        stream = extractor.create_stream()
        stream.accept_waveform(RATE, sound)
        stream.input_finished()
        prints[speaker] = np.asarray(extractor.compute(stream), dtype="<f4")
    return {"segments": segments, "prints": prints}


def _serve(folder: Path) -> None:
    import numpy as np

    source, sink = sys.stdin.buffer, sys.stdout.buffer
    models = _load(folder)
    while line := source.readline():
        samples = np.frombuffer(source.read(int(line)), dtype="<f4")
        try:
            answer = analyse(models, samples)
            answer["prints"] = {
                k: base64.b64encode(v.tobytes()).decode() for k, v in answer["prints"].items()
            }
        except Exception as error:
            answer = {"error": f"{type(error).__name__}: {error}"}
        sink.write(json.dumps(answer).encode() + b"\n")
        sink.flush()


class Voices:
    """The other end of the pipe."""

    def __init__(self) -> None:
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def analyse(self, samples) -> dict:
        import numpy as np

        with self._lock:
            if self._timer:
                self._timer.cancel()
            try:
                if self._process is None or self._process.poll() is not None:
                    self._process = subprocess.Popen(
                        [sys.executable, "-m", "ytll.speakers", str(install())],
                        stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        cwd=Path(__file__).resolve().parent.parent,
                    )
                raw = np.ascontiguousarray(samples, dtype="<f4").tobytes()
                self._process.stdin.write(f"{len(raw)}\n".encode() + raw)
                self._process.stdin.flush()
                line = self._process.stdout.readline()
            except OSError as error:
                self._end()
                log("話者の判定", error)
                raise AIError("話者を聞き分けられませんでした。字幕はそのまま使えます。") from error
            if not line:
                self._end()
                raise AIError("話者を聞き分けられませんでした。字幕はそのまま使えます。")
            self._timer = threading.Timer(IDLE, self.close)
            self._timer.daemon = True
            self._timer.start()
        answer = json.loads(line)
        if "error" in answer:
            log("話者の判定", RuntimeError(answer["error"]))
            raise AIError("話者を聞き分けられませんでした。字幕はそのまま使えます。")
        answer["prints"] = {
            int(k): np.frombuffer(base64.b64decode(v), dtype="<f4") for k, v in answer["prints"].items()
        }
        return answer

    def _end(self) -> None:
        process, self._process = self._process, None
        if process:
            process.stdin.close()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            process.stdout.close()

    def close(self) -> None:
        with self._lock:
            if self._timer:
                self._timer.cancel()
                self._timer = None
            self._end()


# ---- the same person across slots -------------------------------------------------------------


def link(store: Store, video_id: str, offset: int, found: dict, slot: int | None = None) -> None:
    """Store who speaks when. `offset` is where the analysed sound began in the video."""
    import numpy as np

    def unit(vector):
        return vector / (np.linalg.norm(vector) or 1)

    with store.transaction():
        count = store.video(video_id)["speaker_count"]
        if count == 1:
            return
        known = {
            row["id"]: [np.frombuffer(row["print"], dtype="<f4"), row["heard_ms"]]
            for row in store.rows("SELECT id,print,heard_ms FROM speakers WHERE video_id=?", video_id)
        }
        spoken: dict[int, int] = {}
        for start, end, speaker in found["segments"]:
            spoken[speaker] = spoken.get(speaker, 0) + end - start
        chosen: dict[int, int] = {}
        # Whoever spoke longest is recognised most surely, so they choose first.
        for local in sorted(found["prints"], key=lambda k: -spoken.get(k, 0)):
            voice, length = unit(found["prints"][local]), spoken.get(local, 0)
            scores = {number: float(voice @ unit(print_)) for number, (print_, _) in known.items()}
            # A known cast can distinguish two locally distinct voices that
            # otherwise match the same global speaker.
            threshold = SAME if length >= NEW_MS else CLOSE
            if len(known) < count and length >= NEW_MS:
                threshold = STRONG
                scores = {k: value for k, value in scores.items() if k not in chosen.values()}
            best = max(scores, key=scores.get, default=None)
            if best is not None and scores[best] >= threshold:
                print_, heard = known[best]
                # The average drifts slowly towards how the voice sounds over the whole video.
                known[best] = [unit(unit(print_) * min(heard, 120_000) + voice * length), heard + length]
            elif length >= NEW_MS and len(known) < LIMIT:
                best = max(known, default=0) + 1
                known[best] = [voice, length]
            elif count and best is not None and len(known) >= count:
                # A brief reply (or a full automatic roster) still belongs
                # to the closest voice. Do not drift its reference print.
                chosen[local] = best
                continue
            else:
                continue
            chosen[local] = best
            store.run(
                "INSERT INTO speakers(video_id,id,print,heard_ms) VALUES(?,?,?,?) ON CONFLICT(video_id,id)"
                " DO UPDATE SET print=excluded.print, heard_ms=excluded.heard_ms",
                video_id,
                best,
                known[best][0].astype("<f4").tobytes(),
                known[best][1],
            )
        store.many(
            [
                ("INSERT OR REPLACE INTO voices VALUES(?,?,?,?)", video_id, a + offset, b + offset, chosen[k])
                for a, b, k in found["segments"]
                if k in chosen
            ]
        )
        if slot is not None:
            store.run("INSERT OR IGNORE INTO voiced VALUES(?,?)", video_id, slot)
        if chosen:
            store.bump(video_id)


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
