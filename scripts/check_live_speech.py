"""Evaluate the extension's packetizer and local captions using public recordings. No playback."""

import argparse
import os
import re
import struct
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

from ytll.asr import RATE, from_s16, read_pcm
from ytll.db import Store, data_dir
from ytll.engine import Engine
from ytll.speech_usage import usage

if __package__:
    from .check_speech import REPORT, alternate_names, distance, normalize, read_recordings, tokens
else:
    from check_speech import REPORT, alternate_names, distance, normalize, read_recordings, tokens


RESPONSES = {"yes", "yeah", "yep", "okay", "oh", "right", "no"}


def packets(samples):
    padded = np.pad(samples, (0, -len(samples) % 800))
    output = subprocess.check_output(
        ["node", str(Path(__file__).with_name("packetize.cjs"))], input=padded.astype("<f4").tobytes()
    )
    at = 0
    while at < len(output):
        start, count = struct.unpack_from("<II", output, at)
        at += 8
        pcm = output[at : at + count]
        if len(pcm) != count or not 2 * RATE <= count <= 8 * RATE:
            raise ValueError("Invalid capture length")
        yield start, pcm
        at += count


def replay(engine, samples, lang):
    db = engine.store
    vid = f"{db.tuples('SELECT count(*) FROM videos')[0][0]:011d}"
    db.touch_video(vid)
    db.set_video(vid, live="is_live", lang=lang)
    elapsed = []
    for start, pcm in packets(samples):
        then = time.perf_counter()
        engine.listen_live(vid, start, 1, pcm)
        elapsed.append(time.perf_counter() - then)
    text = " ".join(r[0] for r in db.tuples("SELECT text FROM units WHERE video_id=? ORDER BY start", vid))
    words = db.tuples("SELECT start,end,token,source FROM word_times WHERE video_id=? ORDER BY start", vid)
    return tokens(text, lang), words, elapsed


def annotated(archive, meeting, start, duration):
    words = []
    for channel in "ABCD":
        root = ET.fromstring(archive.read(f"words/{meeting}.{channel}.words.xml"))
        for word in root.iter("w"):
            if word.get("punc") or not word.text:
                continue
            a, b = (round(float(word.attrib[k]) * 1000) - start for k in ("starttime", "endtime"))
            if 0 <= (a + b) / 2 < duration and b > a:
                words.extend((a, b, channel, t) for t in tokens(word.text, "en"))
    return sorted(words)


def match_words(ref, hyp, tolerance=750):
    """One-to-one, nearest equal token within the time window, including both voices."""
    by_text = defaultdict(list)
    for i, (start, end, token, _) in enumerate(hyp):
        for j, t in enumerate(tokens(token, "en")):
            by_text[t].append(((start + end) / 2, i, j))
    candidates = []
    for k, (a, b, _, token) in enumerate(ref):
        for mid, i, j in by_text[token]:
            delta = abs(mid - (a + b) / 2)
            if delta <= tolerance:
                candidates.append((delta, k, i, j))
    matched = set()
    used = set()
    for _, k, i, j in sorted(candidates):
        if k not in matched and (i, j) not in used:
            matched.add(k)
            used.add((i, j))
    return matched


def conversation(folder, engine):
    start = 120_000
    duration = 240_000
    totals = Counter()
    with ZipFile(folder / "ami.zip") as z:
        for meeting in ("ES2004a", "EN2002a"):
            samples = read_pcm(folder / (meeting + ".wav"), start, duration)
            if len(samples) != duration * RATE // 1000:
                raise ValueError("Incomplete meeting")
            ref = annotated(z, meeting, start, duration)
            hyp, words, elapsed = replay(engine, samples, "en")
            counts = Counter()
            matched = match_words(ref, words)
            for k, (a, b, speaker, token) in enumerate(ref):
                overlap = any(s != speaker and min(b, y) - max(a, x) >= 50 for x, y, s, _ in ref)
                categories = ["overlap" if overlap else "single"]
                if token in RESPONSES:
                    categories.append("response")
                for name in categories:
                    counts[name] += 1
                    counts[name + "_hit"] += k in matched
            counts.update(
                errors=distance([w[3] for w in ref], hyp),
                reference=len(ref),
                output=len(hyp),
                packets=len(elapsed),
                slow=sum(t > 4 for t in elapsed),
            )
            print(
                meeting,
                dict(counts),
                "p50/p95 seconds",
                np.round(np.percentile(elapsed, [50, 95]), 3),
                Counter(w[3] for w in words),
                flush=True,
            )
            totals.update(counts)
    print("total", dict(totals), flush=True)


def new_recordings(folder, lang):
    """Ten per gender label, excluding the sentence IDs of both earlier trials."""
    rows = [line.split("\t") for line in (folder / (lang + ".tsv")).read_text().splitlines()]
    used = {n + ".wav" for n in re.findall(rf"^\| {lang} \| (\d+) \|", REPORT.read_text(), re.M)}
    if len(used) != 10:
        raise ValueError("Missing original test IDs")
    used.update(alternate_names(rows, used))
    if len(used) != 20:
        raise ValueError("Missing second test IDs")
    seen = {r[0] for r in rows if r[1] in used}
    selected = {"FEMALE": [], "MALE": []}
    for row in rows:
        group = selected.get(row[6])
        if (
            group is None
            or len(group) == 10
            or row[0] in seen
            or not 9.1 * RATE <= int(row[5]) <= 11.7 * RATE
        ):
            continue
        group.append(row[1])
        seen.add(row[0])
    names = [name for pair in zip(*selected.values(), strict=True) for name in pair]
    if len(names) != 20:
        raise ValueError("Expected 20 new recordings")
    return read_recordings(folder, lang, rows, names)


def music_tracks(folder):
    """Keep the same 20 excerpts for both languages and all recognizers."""
    tracks = []
    with ZipFile(folder / "stems.zip") as archive, tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "clip.mp4"
        for name in sorted(n for n in archive.namelist() if n.startswith("test/") and n.endswith(".mp4")):
            path.write_bytes(archive.read(name))
            # MUSDB streams are the complete song, drums, bass, other, and vocals.
            output = []
            for i in range(5):
                pcm = subprocess.check_output(
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-nostdin",
                        "-i",
                        str(path),
                        "-map",
                        f"0:a:{i}",
                        "-vn",
                        "-ac",
                        "1",
                        "-ar",
                        str(RATE),
                        "-f",
                        "f32le",
                        "-",
                    ]
                )
                output.append(np.frombuffer(pcm, dtype="<f4"))
            mix, drums, bass, other, vocals = output
            if np.mean(vocals**2) >= 0.04 * np.mean(mix**2) > 0:
                tracks.append((drums + bass + other, mix))
            if len(tracks) == 20:
                return tracks
    raise ValueError("Not enough songs with vocals")


def music_trials(folder, engine, lang):
    recordings = new_recordings(folder, lang)
    tracks = music_tracks(folder)
    for case in ["clean", "band", "song", "band_only", "song_only"]:
        errors, total, emitted, frames, sources = [], [], [], [], Counter()
        for (ref, samples), (band, song) in zip(recordings, tracks, strict=True):
            background = song if case.startswith("song") else band
            if case.endswith("_only"):
                mixed = 0.03 * normalize(background)
            else:
                mixed = 0.06 * normalize(samples)
                if case != "clean":
                    mixed += 0.03 * normalize(np.resize(background, len(samples)))
            hyp, words, elapsed = replay(engine, mixed, lang)
            truth = tokens(ref, lang)
            total.append(len(truth))
            errors.append(distance(truth, hyp))
            emitted.append(int(bool(hyp)))
            frames.extend(elapsed)
            sources.update(w[3] for w in words)
        score = (
            f"{sum(emitted)}/20 with captions"
            if case.endswith("_only")
            else f"{sum(errors)}/{sum(total)} ({sum(errors) / sum(total):.1%})"
        )
        print(
            lang,
            case,
            score,
            "blocks",
            len(frames),
            "p50/p95",
            np.round(np.percentile(frames, [50, 95]), 3),
            dict(sources),
            flush=True,
        )
        if not case.endswith("_only"):
            print("lengths", *total, flush=True)
            print("errors", *errors, flush=True)


def reply_samples(folder):
    """Short standalone words from the time after the conversation test."""
    with ZipFile(folder / "ami.zip") as archive:
        for meeting in ("ES2004a", "EN2002a"):
            words = annotated(archive, meeting, 0, 2_200_000)
            for start, end, _, token in words:
                if start <= 360_000 or not 120 <= end - start <= 1_000 or token not in RESPONSES:
                    continue
                if sum(y > start - 180 and x < end + 180 for x, y, _, _ in words) != 1:
                    continue
                sound = read_pcm(folder / (meeting + ".wav"), start - 180, end - start + 360)
                pad = np.zeros(4 * RATE, dtype="f")
                pad[RATE : RATE + len(sound)] = normalize(sound)
                yield token, pad


def replies(folder, engine):
    import faster_whisper.vad as vad

    clips = list(reply_samples(folder))
    tracks = music_tracks(folder)
    if not clips or len(clips) > len(tracks):
        raise ValueError("Unexpected number of short replies")
    for music in (False, True):
        counts = Counter()
        for index, (token, samples) in enumerate(clips):
            mixed = 0.06 * samples
            if music:
                band, _ = tracks[index]
                mixed += 0.03 * normalize(band[: len(samples)])
            hyp, _, _ = replay(engine, mixed, "en")
            emitted = list(packets(mixed))
            hit = token in hyp
            counts.update(total=1, hit=hit, exact=hyp == [token], empty=not hyp, no_packet=not emitted)
            # Count voices the automatic model could never recover after its initial gate.
            if engine.store.settings()["asr_model"] == "auto" and emitted:
                options = vad.VadOptions(speech_pad_ms=0, min_silence_duration_ms=200)
                if not any(
                    vad.get_speech_timestamps(from_s16(np.frombuffer(data, "<i2")), options)
                    for _, data in emitted
                ):
                    counts["no_speech"] += 1
        print("band" if music else "clean", dict(counts), flush=True)


def sensitivity(folder):
    """Repeat only the speech decision on identical PCM, including rejected packets."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    from ytll import sensevoice
    from ytll.text import to_units

    tracks = music_tracks(folder)
    clips = list(reply_samples(folder))
    model = sensevoice._load(sensevoice.install(), "en")
    for label in ("clean", "band", "band_only", "song_only"):
        counts = defaultdict(Counter)
        for i, (band, song) in enumerate(tracks):
            if label.endswith("_only"):
                mixed = 0.03 * normalize(song if label == "song_only" else band)
                token = None
            elif i < len(clips):
                token, sample = clips[i]
                mixed = sample * 0.06
                if label == "band":
                    mixed += 0.03 * normalize(band[: len(sample)])
            else:
                break
            candidates = list(packets(mixed))
            for threshold in (0.5, 0.3, 0.15):
                options = VadOptions(threshold=threshold, speech_pad_ms=0, min_silence_duration_ms=200)
                heard = []
                passed = False
                for _, pcm in candidates:
                    samples = from_s16(np.frombuffer(pcm, "<i2"))
                    spans = get_speech_timestamps(samples, options)
                    if not spans:
                        continue
                    passed = True
                    speech = sum(span["end"] - span["start"] for span in spans)
                    words = sensevoice._decode(model, samples, "en", speech)
                    if words is None:
                        raise ValueError("Unexpected fallback")
                    for unit in to_units(words, "en"):
                        heard.extend(tokens(unit.text, "en"))
                counts[threshold].update(
                    total=1, correct=token in heard, pass_vad=passed, emitted=bool(heard)
                )
        print(label, {t: dict(c) for t, c in counts.items()}, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("model", choices=["auto", "base"])
    parser.add_argument("task", choices=["conversation", "en", "ja", "replies", "sensitivity"])
    args = parser.parse_args()
    if args.task == "sensitivity":
        if args.model != "auto":
            parser.error("sensitivity tests the automatic model only")
        return sensitivity(args.folder)
    models = data_dir() / "models"
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"YTLL_HOME": tmp}):
        (Path(tmp) / "models").symlink_to(models, target_is_directory=True)
        with closing(Store()) as db:
            db.update_settings({"ai": "off", "speakers": "off", "asr_model": args.model})
            with closing(Engine(db)) as engine:
                if args.task == "conversation":
                    conversation(args.folder, engine)
                elif args.task == "replies":
                    replies(args.folder, engine)
                else:
                    music_trials(args.folder, engine, args.task)
            stats = usage(db)["today"]
            assert not stats["calls"] and not stats["api_seconds"]


if __name__ == "__main__":
    main()
