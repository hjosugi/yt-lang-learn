"""Decides what to do next: fetch subtitles, listen, and correct/translate, near the playhead first."""

from __future__ import annotations

import queue
import threading
import time
from dataclasses import dataclass

from . import ai as ai_module
from .ai import AI, AIError
from .asr import EXACT, FAST, MARGIN_MS, SLOT_MS, Listener, choose_model, from_s16, read_pcm
from .db import Store, data_dir, now
from .text import Word, base_lang, overlay, to_units
from .youtube import Look, YouTubeError, download_audio

WATCHING = 90  # seconds after the last report that a video still counts as being watched
RECHECK = 12 * 3600  # look again for subtitles of a video that had none
BEHIND_MS = 45_000  # what was just said is still worth translating: people jump back a little
MAX_TRIES = 2


@dataclass
class Viewing:
    pos: int = 0
    seen: float = 0.0
    everything: bool = False  # the user asked for the whole video, not just what is ahead


class Engine:
    def __init__(
        self, store: Store, ai: AI | None = None, listener: Listener | None = None, look=Look
    ) -> None:
        self.store = store
        self.ai = ai or AI()
        self.listener = listener or Listener()
        self._look = look
        self.views: dict[str, Viewing] = {}
        self.status: dict[str, dict[str, str]] = {}
        self._fetching: set[str] = set()
        self._tries: dict[tuple, int] = {}
        self._first_pending: dict[str, float] = {}
        self._audio: queue.Queue = queue.Queue(maxsize=30)
        self._lock = threading.RLock()
        self._wake = threading.Condition()
        self.stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for loop in (self._listen_loop, self._ai_loop):
            thread = threading.Thread(target=loop, daemon=True, name=loop.__name__)
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        """Let the piece being recognised finish: ending Python in the middle of it aborts."""
        self.stop.set()
        self.wake()
        if self._threads:
            self._threads[0].join(timeout=60)

    # ---- what the browser tells us ---------------------------------------------------

    def report(
        self, video_id: str, pos: int, watched: int, title="", channel="", duration=0, playing: bool = False
    ) -> None:
        """Called every few seconds during playback."""
        self.store.touch_video(video_id, title, channel, duration)
        if watched > 0 or playing:  # even a few seconds belong in the history
            self.store.record_watch(video_id, pos, watched)
        with self._lock:
            view = self.views.setdefault(video_id, Viewing())
            view.pos, view.seen = pos, time.monotonic()
        video = self.store.video(video_id)
        if not video["checked_at"] or (not video["source"] and now() - video["checked_at"] > RECHECK):
            self.fetch(video_id)
        self.wake()

    def want_all(self, video_id: str) -> None:
        self.store.touch_video(video_id)
        with self._lock:
            self.views.setdefault(video_id, Viewing()).everything = True
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
        if not self.store.video(video_id)["checked_at"]:
            self.fetch(video_id)
        self.wake()

    def refresh(self, video_id: str) -> None:
        """Throw the subtitles away and start again."""
        self.store.drop_subtitles(video_id)
        self.status.pop(video_id, None)
        with self._lock:
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
        self.fetch(video_id)

    def hear(self, video_id: str, start: int, rate: float, pcm: bytes) -> None:
        """Sound captured from the tab: 16 kHz mono s16le that began at `start` in the video."""
        if self._audio.full():
            self._say(video_id, "asr", "音声認識が追いつかないため、一部を飛ばしました")
            try:
                self._audio.get_nowait()
            except queue.Empty:
                pass
        self._audio.put((video_id, start, rate, pcm))
        self.wake()

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def _pause(self) -> None:
        with self._wake:
            self._wake.wait(1.0)

    def _say(self, video_id: str, topic: str, message: str) -> None:
        current = self.status.setdefault(video_id, {})
        if current.get(topic) != message:
            current[topic] = message
            self.store.bump(video_id)

    def target(self, video: dict) -> str:
        """The second subtitle line: your language, or the one you learn if the video is in yours."""
        settings = self.store.settings()
        same = base_lang(video["lang"]) == base_lang(settings["native"])
        return settings["learning"] if same else settings["native"]

    # ---- subtitles from YouTube ------------------------------------------------------

    def fetch(self, video_id: str, wait: bool = False) -> None:
        with self._lock:
            if video_id in self._fetching:
                return
            self._fetching.add(video_id)
        if wait:
            return self._fetch(video_id)
        threading.Thread(target=self._fetch, args=(video_id,), daemon=True).start()

    def _fetch(self, video_id: str) -> None:
        try:
            self._say(video_id, "subs", "YouTube の字幕を確認しています")
            look = self._look(video_id)
            info = look.info
            self.store.touch_video(
                video_id,
                str(info.get("title") or ""),
                str(info.get("channel") or info.get("uploader") or ""),
                int(info.get("duration") or 0),
            )
            tracks = {"manual": sorted(look.manual), "auto": bool(look.auto), "chat": look.has_chat}
            self.store.set_video(video_id, live=look.live, tracks=tracks, checked_at=now())
            if look.lang:
                self.store.set_video(video_id, lang=look.lang)
            video = self.store.video(video_id)
            if video["source"]:
                return
            spoken = look.spoken_track()
            if not spoken or not spoken[1]:
                self._say(video_id, "subs", "YouTube に字幕がありません")
                return
            source, units = spoken
            self.store.add_units(video_id, units)
            self.store.set_video(video_id, source=source)
            target = self.target(video)
            human = look.human_track(target)
            if human:
                cues = [(cue, tr) for cue, tr in overlay(units, human[1], look.lang, target) if tr]
                self.store.add_cues(video_id, target, cues, "youtube")
            kind = "投稿者の字幕" if source.startswith("manual") else "YouTube の自動字幕"
            self._say(video_id, "subs", f"{kind} ({source.split(':')[1]})")
        except YouTubeError as error:
            self.store.set_video(video_id, checked_at=now())
            self._say(video_id, "subs", str(error))
        except Exception as error:
            self._say(video_id, "subs", f"字幕の取得で予期しないエラー: {error}")
        finally:
            with self._lock:
                self._fetching.discard(video_id)
            self.wake()

    # ---- listening -------------------------------------------------------------------

    def _watched(self) -> list[tuple[str, Viewing]]:
        """Most recently reported first, so the tab in front wins."""
        with self._lock:
            views = [
                (video_id, Viewing(v.pos, v.seen, v.everything))
                for video_id, v in self.views.items()
                if v.everything or time.monotonic() - v.seen < WATCHING
            ]
        return sorted(views, key=lambda item: -item[1].seen)

    def next_slot(self, video: dict, view: Viewing, settings: dict) -> int | None:
        """The next 30 seconds to listen to: from the playhead on, then the rest if wanted."""
        if video["live"] in ("is_live", "is_upcoming", "post_live") or not video["checked_at"]:
            return None
        if video["source"] and not video["source"].startswith("asr"):
            return None
        if not video["duration"] or (settings["asr"] == "off" and not view.everything):
            return None
        heard = self.store.heard(video["id"])
        total = -(-video["duration"] * 1000 // SLOT_MS)
        here = min(view.pos // SLOT_MS, total - 1)
        ahead = (view.pos + settings["asr_ahead_min"] * 60_000) // SLOT_MS
        order = range(here, total if view.everything else min(total, ahead + 1))
        slot = next((s for s in order if s not in heard), None)
        if slot is None and view.everything:
            slot = next((s for s in range(total) if s not in heard), None)
        return slot

    def _listen_loop(self) -> None:
        while not self.stop.is_set():
            try:
                video_id, start, rate, pcm = self._audio.get_nowait()
            except queue.Empty:
                if not self._listen_ahead():
                    self._pause()
                continue
            try:
                self.listen_live(video_id, start, rate, pcm)
            except Exception as error:
                self._say(video_id, "asr", f"音声認識のエラー: {error}")

    def listen_live(self, video_id: str, start: int, rate: float, pcm: bytes) -> None:
        import numpy as np

        samples = from_s16(np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2"))
        length = int(len(samples) / 16 * rate)
        if self.store.has_units(video_id, start + 800, start + length - 800):
            return  # rewound: this part already has subtitles
        settings = self.store.settings()
        video = self.store.touch_video(video_id)
        model = settings["asr_model"]
        if model == "auto":
            model = EXACT if self._audio.empty() else FAST
        words, lang, sure = self.listener.words(samples, model, video["lang"], rate)
        if not video["lang"] and sure > 0.7 and len(words) >= 5:
            self.store.set_video(video_id, lang=lang)
        shifted = [Word(w.start + start, w.end + start, w.text) for w in words]
        units = to_units(shifted, lang)
        if units:
            self.store.add_units(video_id, units)
        if not video["source"]:
            self.store.set_video(video_id, source="live")
        self._say(video_id, "asr", "再生中の音声から字幕を作っています")

    def _listen_ahead(self) -> bool:
        settings = self.store.settings()
        for video_id, view in self._watched():
            video = self.store.video(video_id)
            slot = self.next_slot(video, view, settings) if video else None
            if slot is None or self._tries.get((video_id, "asr", slot), 0) >= MAX_TRIES:
                continue
            try:
                audio = self._sound_of(video_id)
                with self._lock:  # playback went on while the sound was being downloaded
                    view = self.views.get(video_id, view)
                    view = Viewing(view.pos, view.seen, view.everything)
                slot = self.next_slot(video, view, settings)
                if slot is not None:
                    lead = slot * SLOT_MS - view.pos if slot * SLOT_MS + SLOT_MS > view.pos else 1 << 60
                    self.listen_slot(video, slot, audio, choose_model(settings["asr_model"], lead))
            except Exception as error:
                key = (video_id, "asr", slot)
                self._tries[key] = self._tries.get(key, 0) + 1
                self._say(video_id, "asr", f"音声認識のエラー: {error}")
            return True
        return False

    def _sound_of(self, video_id: str):
        def progress(part: float) -> None:
            self._say(video_id, "asr", f"音声を取得しています ({int(part * 10) * 10}%)")

        return download_audio(video_id, data_dir() / "audio", progress)

    def listen_slot(self, video: dict, slot: int, audio, model: str) -> None:
        video_id = video["id"]
        begin = slot * SLOT_MS
        lead = min(begin, MARGIN_MS)
        samples = read_pcm(audio, begin - lead, lead + SLOT_MS + MARGIN_MS)
        words, lang, sure = self.listener.words(samples, model, video["lang"])
        if not video["lang"] and sure > 0.7 and len(words) >= 5:
            self.store.set_video(video_id, lang=lang)
        shifted = [Word(w.start + begin - lead, w.end + begin - lead, w.text) for w in words]
        # A word belongs to the slot its middle falls in, so the margins never repeat it.
        units = to_units([w for w in shifted if begin <= (w.start + w.end) // 2 < begin + SLOT_MS], lang)
        self.store.add_units(video_id, units)
        self.store.mark_heard(video_id, slot)
        if not video["source"]:
            self.store.set_video(video_id, source="asr")
        total = -(-video["duration"] * 1000 // SLOT_MS)
        heard = len(self.store.heard(video_id))
        if heard >= total:
            audio.unlink(missing_ok=True)
            self._say(video_id, "asr", "音声認識で全体の字幕ができました")
        else:
            self._say(
                video_id,
                "asr",
                f"音声認識で字幕を作成: {heard * SLOT_MS // 60_000} / {total * SLOT_MS // 60_000} 分",
            )

    # ---- correcting and translating --------------------------------------------------

    def next_batch(self, video: dict, view: Viewing, settings: dict, size: int) -> list | None:
        """Consecutive units without a finished cue, or None while it is better to wait."""
        video_id, target = video["id"], self.target(video)
        ahead = settings["ai_ahead_min"] * 60_000
        begin = max(0, view.pos - BEHIND_MS)
        # Start when half the lead is used up, then take a full batch: a few large calls
        # instead of one call for every line that comes into range.
        near = self.store.pending_units(video_id, target, begin, view.pos + ahead // 2)
        near = [u for u in near if self._tries.get((video_id, target, u.start), 0) < MAX_TRIES]
        if not near and view.everything:
            near = self.store.pending_units(video_id, target, 0, 1 << 60)
            near = [u for u in near if self._tries.get((video_id, target, u.start), 0) < MAX_TRIES]
        if not near:
            self._first_pending.pop(video_id, None)
            return None
        waiting = {u.start for u in self.store.pending_units(video_id, target, near[0].start, 1 << 60)}
        batch = []
        for unit in self.store.units(video_id, near[0].start):
            if unit.start not in waiting or len(batch) >= size:
                break
            batch.append(unit)
        growing = video["source"].startswith("live") or self.next_slot(video, view, settings) is not None
        if growing and len(batch) < min(size, 30):
            # More is on its way. Wait a little for whole sentences, less when we are already late.
            since = self._first_pending.setdefault(video_id, time.monotonic())
            patience = 6 if video["source"].startswith("live") or batch[0].start < view.pos + 20_000 else 40
            if time.monotonic() - since < patience:
                return None
        self._first_pending.pop(video_id, None)
        return batch

    def _ai_loop(self) -> None:
        while not self.stop.is_set():
            try:
                if not self._translate_next():
                    self._pause()
            except Exception as error:  # keep the loop alive whatever a video contains
                print(f"ytll: ai loop: {error}", flush=True)
                time.sleep(2)

    def _translate_next(self) -> bool:
        settings = self.store.settings()
        names = self.ai.candidates(settings["ai"])
        if not names:
            return False
        for video_id, view in self._watched():
            video = self.store.video(video_id)
            if not video or not video["source"] or not video["lang"]:
                continue
            batch = self.next_batch(video, view, settings, ai_module.BATCH[names[0]])
            if batch:
                self.translate(video, batch, settings["ai"])
                return True
        return False

    def translate(self, video: dict, batch: list, choice: str) -> None:
        video_id, target = video["id"], self.target(video)
        before = [u.text for u in self.store.units(video_id, batch[0].start - 20_000, batch[0].start)][-4:]
        after = [u.text for u in self.store.units(video_id, batch[-1].start + 1, batch[-1].start + 15_000)][
            :3
        ]
        self._say(video_id, "ai", "字幕を整えて翻訳しています")
        try:
            provider, cues = self.ai.ask(
                choice,
                lambda _provider: ai_module.cue_prompt(
                    batch, before, after, video["lang"], target, open_end=bool(after) and len(batch) >= 8
                ),
                lambda value: ai_module.read_cues(value, batch),
            )
        except AIError as error:
            for unit in batch:
                key = (video_id, target, unit.start)
                self._tries[key] = self._tries.get(key, 0) + 1
            self._say(video_id, "ai", str(error))
            return
        self.store.add_cues(video_id, target, cues, provider)
        done = {u.start for u in self.store.pending_units(video_id, target, batch[0].start, batch[-1].end)}
        for start in done:
            key = (video_id, target, start)
            self._tries[key] = self._tries.get(key, 0) + 1
        self._say(video_id, "ai", f"{provider} で整えた字幕を表示しています")

    # ---- phrases ---------------------------------------------------------------------

    def find_phrases(self, video_id: str, per_part: int = 12) -> int:
        """Read the whole transcript and suggest phrases. Suggestions wait for approval."""
        video, settings = self.store.video(video_id), self.store.settings()
        if not video:
            raise ValueError("その動画はまだ開いていません")
        lines = self.store.cues(video_id, self.target(video))
        if not lines:
            raise ValueError("字幕がまだありません")
        native = base_lang(settings["native"])
        explain = settings["native"] if base_lang(video["lang"]) != native else settings["learning"]
        saved = 0
        self._say(video_id, "phrases", "全文からフレーズを選んでいます")
        for at in range(0, len(lines), 300):
            part = lines[at : at + 300]
            known = [
                r["text"] for r in self.store.rows("SELECT text FROM phrases ORDER BY id DESC LIMIT 150")
            ]
            _, found = self.ai.ask(
                settings["ai"],
                lambda _p, part=part, known=known: ai_module.phrase_prompt(
                    part, video["lang"], explain, settings["level"], per_part, known
                ),
                lambda value, part=part: ai_module.read_phrases(value, part),
            )
            for item in found:
                line = item["line"]
                saved += self.save_phrase(
                    video_id, line["start"], line["end"], item["text"], item["tr"],
                    context=line["text"], note=item["note"], origin="ai", learning=False,
                ) is not None  # fmt: skip
        self._say(video_id, "phrases", f"フレーズの候補を {saved} 件追加しました")
        return saved

    def save_phrase(
        self, video_id: str | None, start: int, end: int, text: str, tr: str,
        context: str = "", note: str = "", origin: str = "user", learning: bool = True,
    ) -> int | None:  # fmt: skip
        text = " ".join(text.split())[:500]
        if not text:
            raise ValueError("保存する文がありません")
        lang = (self.store.video(video_id) or {}).get("lang", "") if video_id else ""
        found = self.store.row(
            "SELECT id, learning FROM phrases WHERE video_id IS ? AND start=? AND text=?",
            video_id,
            start,
            text,
        )
        if found:
            if learning and not found["learning"]:
                self.store.run("UPDATE phrases SET learning=1, due_at=? WHERE id=?", now(), found["id"])
                return found["id"]
            return None
        return self.store.run(
            "INSERT INTO phrases(video_id,start,end,lang,text,tr,context,note,origin,learning,created_at,due_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            video_id, start, end, lang, text, tr.strip()[:500], context[:1000], note[:500], origin,
            int(learning), now(), now(),
        )  # fmt: skip
