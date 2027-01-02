"""Decides what to do next: fetch subtitles, listen, and correct/translate, near the playhead first."""

from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass, replace

from . import ai as ai_module
from . import localmt, quality, speakers, speech, speech_usage, subtitle_context, timing, turns
from .ai import AI, AIError
from .asr import FAST, MARGIN_MS, SLOT_MS, Listener, cached_loop, choose_model, from_s16, read_pcm
from .db import Store, data_dir, now
from .errors import IF_PLAYS, NO_CAPTIONS, RETRY_NOTE, TAB_AUDIO, URGENT, tab_notice, user_message
from .live_audio import LiveQueue, Packet
from .text import SENTENCE_END, Unit, Word, base_lang, join_text, overlay, sentences, target_for, to_units
from .video_usage import Meter
from .youtube import (
    Look,
    YouTubeError,
    cached_audio,
    download_audio,
    restriction,
    tab_restriction,
)

WATCHING = 90  # seconds after the last report that a video still counts as being watched
RECHECK = 12 * 3600  # look again for subtitles of a video that had none
RETRY_AFTER = 5 * 60  # try again after a failure that may pass, while the video is being watched
BEHIND_MS = 45_000  # what was just said is still worth translating: people jump back a little
MAX_TRIES = 2
FIRST_LINES = 6  # translated on their own when there is nothing yet for what is being said
LIVE_INTERVAL = 8  # between starts, including the time spent waiting for the previous answer
FRAGMENT_WAIT = 2  # a single unfinished clause may still gain a few words


def _streaming(video):
    return video["source"].startswith("live") or video["live"] in ("is_live", "is_upcoming", "post_live")


@dataclass
class Viewing:
    pos: int = 0
    seen: float = 0.0
    everything: bool = False  # the user asked for the whole video, not just what is ahead
    local_text: bool = False  # finish existing captions locally, never consent to an agent call
    local_audio: bool = False
    job: int = 0  # start in milliseconds, or 0 for ordinary playback
    resume: int = 0  # first position after opening or seeking in an archive
    visible: int = 1


def again_at() -> str:
    return time.strftime("%H:%M", time.localtime(time.time() + RETRY_AFTER)) + " " + RETRY_NOTE


class Engine:
    def __init__(
        self, store: Store, ai: AI | None = None, listener: Listener | None = None, look=Look
    ) -> None:
        self.store = store
        self.ai = ai or AI()
        self.meter = Meter(store)
        self.listener = listener or Listener()
        self._look = look
        self.japanese = localmt.Japanese()
        self.voices = speakers.Voices()
        self._voice_audio: set[str] = set()  # sound kept only until the voices are told apart
        self._sound_locks: dict[str, threading.Lock] = {}
        self._heard_live: queue.Queue = queue.Queue(maxsize=8)
        self._model_retry = 0.0
        self._epoch: dict[str, int] = {}
        self.views: dict[str, Viewing] = {}
        self.status: dict[str, dict[str, str]] = {}
        self._fetching: set[str] = set()
        self._tries: dict[tuple, int] = {}
        self._gave_up: dict[tuple, float] = {}
        self._problems: dict[str, set[str]] = {}
        self._reasons: dict[str, str] = {}  # why the last look at YouTube failed
        # Videos whose sound YouTube would not give, and what it said. Asking again for every
        # next stretch of the video only makes YouTube refuse longer.
        self._refused: dict[str, tuple[float, YouTubeError]] = {}
        self._final: set[str] = set()  # and for which videos waiting will not change that
        self._first_pending: dict[str, float] = {}
        self._live_sent: dict[str, float] = {}
        self._scenes: dict[str, subtitle_context.Scene] = {}
        self._previews: dict[tuple[str, str], list] = {}
        self._recent_audio = deque(maxlen=128)
        self._speech_hint: dict[str, tuple[str, int]] = {}
        self._audio = LiveQueue()
        self._api_capture: tuple[str, str] | None = None
        self._captured_at = float("-inf")
        self._lock = threading.RLock()
        self._wake = threading.Condition()
        self.stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for loop in (self._listen_loop, self._live_loop, self._ai_loop, self._draft_loop, self._voice_loop):
            thread = threading.Thread(target=loop, daemon=True, name=loop.__name__)
            thread.start()
            self._threads.append(thread)

    def close(self) -> None:
        """Let the piece being recognised finish: ending Python in the middle of it aborts."""
        self.stop.set()
        self.wake()
        for thread in self._threads:
            thread.join(timeout=60)
        self.meter.close()
        self.voices.close()
        for video_id in list(self._voice_audio):
            self._voice_audio.discard(video_id)
            self._clear_audio(video_id)

    # ---- what the browser tells us ---------------------------------------------------

    def report(
        self,
        video_id: str,
        pos: int,
        watched: int,
        title="",
        channel="",
        duration=0,
        playing: bool = False,
        *,
        visible=1,
    ) -> None:
        """Called every few seconds during playback."""
        self.store.touch_video(video_id, title, channel, duration)
        if (watched > 0 or playing) and self.store.keeps_history(self.store.video(video_id)):
            # even a few seconds belong in the history
            self.store.record_watch(video_id, pos, watched)
        with self._lock:
            view = self.views.setdefault(video_id, Viewing())
            if not view.seen or pos < view.pos - 2000 or pos > view.pos + 25_000:
                view.resume = pos
            view.visible = min(3, max(1, visible))
            view.pos, view.seen = pos, time.monotonic()
        video = self.store.video(video_id)
        if self.needs_fetch(video):
            self.fetch(video_id)
        elif not video["source"] and self._tab_only(video):
            # The notice lives in memory: say it again after the server restarts.
            if not self.status.get(video_id, {}).get("capture"):
                self._say(video_id, "subs", tab_notice(tab_restriction(video)), problem=True)
        elif not video["source"] and video["tracks"] and not self.status.get(video_id):
            self._no_captions(video_id)
        self.wake()

    @staticmethod
    def needs_fetch(video: dict) -> bool:
        # Archives can receive proper captions long after their broadcast ends.
        age = now() - video["checked_at"]
        if video["live"] in ("is_live", "is_upcoming", "post_live"):
            return age >= 180
        if not video["checked_at"]:
            return True
        if not video["source"] and not video["tracks"]:
            return age >= RETRY_AFTER  # YouTube has never answered for this video
        return age >= RECHECK and (not video["source"] or video["source"].startswith(("asr", "live")))

    def _no_captions(self, video_id: str) -> None:
        """With automatic listening off nothing else will happen, so say what can be done."""
        video = self.store.video(video_id)
        if video and not video["source"] and self.store.settings()["asr"] == "off":
            self._say(video_id, "subs", NO_CAPTIONS + TAB_AUDIO, problem=True)

    def _sound_rests(self, video_id: str) -> bool:
        refused = self._refused.get(video_id)
        return bool(
            refused and time.monotonic() - refused[0] < RETRY_AFTER and not self.store.media(video_id)
        )

    def want_all(self, video_id: str) -> None:
        self._refused.pop(video_id, None)  # asked for by the viewer
        self.store.touch_video(video_id)
        with self._lock:
            view = self.views.setdefault(video_id, Viewing())
            if not view.everything:
                view.job = time.time_ns() // 1_000_000
                view.everything = True
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
        if self.needs_fetch(self.store.video(video_id)):
            self.fetch(video_id)
        self.wake()

    def finish_text(self, video_id: str, audio: bool = False) -> None:
        """Backfill the full transcript locally. Never expand the scope of paid inference."""
        with self._lock:
            view = self.views.setdefault(video_id, Viewing())
            view.local_text = True
            view.local_audio = audio
        self.wake()

    def asr_failed(self, video_id, slot):
        return self._tries.get((video_id, "asr", slot), 0) >= MAX_TRIES

    def cancel_full(self, video_id: str) -> None:
        with self._lock:
            view = self.views.get(video_id)
            if not view or not view.everything:
                raise ValueError("全編の作成はすでに終了しました。")
            view.everything = False
        self.wake()

    def cancel_backfill(self, video_id: str) -> None:
        """Stop scheduling further pieces. Playback and already saved captions stay intact."""
        with self._lock:
            view = self.views.get(video_id)
            if view:
                view.local_text = view.local_audio = False
                if not view.everything and (not view.seen or time.monotonic() - view.seen >= WATCHING):
                    del self.views[video_id]
        self.wake()

    def translator_ready(self, provider):
        """A manual test may have fixed an earlier auth failure mid-video."""
        self.ai.available_again(provider)
        with self._lock:
            self._tries = {k: v for k, v in self._tries.items() if k[1] == "asr"}
            for status in self.status.values():
                status.pop("ai", None)
        self.wake()

    def retry(self, video_id):
        self._refused.pop(video_id, None)
        with self._lock:
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
            self._model_retry = 0

    def configure_recognition(self, video_id: str, changes: dict) -> bool:
        """Override only this video. Keep the live timeline, which cannot be downloaded again."""
        if not changes or changes.keys() - {"fixed_lang", "speaker_count"}:
            raise ValueError("言語か話者数を指定してください")
        with self._lock, self.store.transaction():
            video = self.store.video(video_id)
            if not video:
                raise ValueError("その動画はまだ開いていません")
            lang = changes.get("fixed_lang", video["fixed_lang"])
            count = changes.get("speaker_count", video["speaker_count"])
            if not isinstance(lang, str) or (lang and lang not in ai_module.NAMES):
                raise ValueError("話している言語を選んでください")
            if type(count) is not int or not 0 <= count <= speakers.LIMIT:
                raise ValueError(f"話者数は自動または1〜{speakers.LIMIT}人です")
            changed = lang != video["fixed_lang"]
            if not changed and count == video["speaker_count"]:
                return False
            self.store.run(
                "INSERT OR REPLACE INTO recognition VALUES(?,?,?,?)",
                video_id,
                lang,
                video["automatic_lang"],
                count,
            )
            self.store.bump(video_id)
            if not changed:
                return False
            live = video["live"] in ("is_live", "is_upcoming", "post_live") or (
                video["source"] == "live" and not video["live"]
            )
            desired = lang or video["automatic_lang"]
            rebuild = False
            if live:
                self.store.set_video(video_id, lang=lang)
            elif desired != video["lang"]:
                rebuild = self.store.switch_captions(video, desired)
            self._epoch[video_id] = self._epoch.get(video_id, 0) + 1
            self._speech_hint.pop(video_id, None)
            self._first_pending.pop(video_id, None)
            self._forget_translation(video_id)
            self.status.pop(video_id, None)
            self.retry(video_id)
        self.wake()
        return rebuild

    def fetching(self, video_id: str) -> bool:
        with self._lock:
            return video_id in self._fetching

    def refresh(self, video_id: str) -> None:
        """Replace subtitles only after a new track has been retrieved."""
        self.status.pop(video_id, None)
        self._refused.pop(video_id, None)
        with self._lock:
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
        self.fetch(video_id)

    def forget(self, video_id: str) -> None:
        with self._lock:
            self._epoch[video_id] = self._epoch.get(video_id, 0) + 1
            self.views.pop(video_id, None)
            if self._api_capture and self._api_capture[0] == video_id:
                self._api_capture = None
            self._audio.discard(video_id)
            self.status.pop(video_id, None)
            self._first_pending.pop(video_id, None)
            self._forget_translation(video_id)
            self._speech_hint.pop(video_id, None)
            self._tries = {k: v for k, v in self._tries.items() if k[0] != video_id}
            self._clear_audio(video_id)
            self.store.remove_video(video_id)

    def api_capture(self, video_id, session, start):
        # An opt-in belongs only to this capture. A restart or a failed
        # request returns pending audio to the local recognizer.
        with self._lock:
            if start:
                self._api_capture = (video_id, session)
                self._say(video_id, "speech_api", "")
            elif self._api_capture == (video_id, session):
                self._api_capture = None

    def hear(
        self, video_id: str, start: int, rate: float, pcm: bytes, session: str = "", delivery: str = ""
    ) -> None:
        """Queue a tab's audio. A stale request must not change a newer capture's status."""
        with self._lock:
            self._captured_at = time.monotonic()
            if not self._api_capture:
                if not session:
                    self._say(video_id, "speech_api", "")
                elif not self.status.get(video_id, {}).get("speech_api"):
                    self._say(video_id, "speech_api", "APIへの送信を停止し、このPCで音声を認識しています。")
            if self._api_capture != (video_id, session):
                session = ""
            packet = Packet(video_id, start, rate, pcm, self._epoch.get(video_id, 0), session)
            dropped = self._audio.append(packet, delivery)
            if dropped:
                hours, rest = divmod(dropped.start // 1000, 3600)
                at = f"{hours}:{rest // 60:02}:{rest % 60:02}"
                self._say(dropped.video_id, "backlog", f"音声認識が追いつかず、{at} の音声を飛ばしました。")
        self.wake()

    def _next_live(self):
        with self._lock:
            return self._audio.take()

    def wake(self) -> None:
        with self._wake:
            self._wake.notify_all()

    def _pause(self) -> None:
        with self._wake:
            self._wake.wait(1.0)

    def _say(self, video_id: str, topic: str, message: str, problem: bool = False) -> None:
        """What the viewer should know now. Subtitles that simply work need no words: pass "".

        A `problem` stays on the screen until it is closed; progress comes and goes.
        """
        problems = self._problems.setdefault(video_id, set())
        problems.add(topic) if problem else problems.discard(topic)
        current = self.status.setdefault(video_id, {})
        if current.get(topic, "") != message:
            if message:
                current[topic] = message
            else:
                current.pop(topic, None)
            self.store.bump(video_id)

    def problem(self, video_id: str) -> str:
        """The current trouble with this video, if any."""
        current, problems = self.status.get(video_id, {}), self._problems.get(video_id, set())
        order = ("subs", "asr", "backlog", "speech_api", "ai")
        return next((current[t] for t in order if t in problems and current.get(t)), "")

    def reason(self, video: dict) -> str:
        """Why there are no subtitles, without what the player page says about trying again."""
        if self._tab_only(video):
            return tab_notice(tab_restriction(video))
        return "" if video["source"] else self._reasons.get(video["id"], "")

    def is_final(self, video_id: str) -> bool:
        return video_id in self._final

    def restricted(self, video: dict) -> str:
        """Why only the viewer's own tab can give this video's sound, or ""."""
        return tab_restriction(video) if self._tab_only(video) else ""

    def target(self, video: dict) -> str:
        """The second subtitle line: your language, or the one you learn if the video is in yours."""
        return target_for(self.store.settings(), video["lang"])

    # ---- subtitles from YouTube ------------------------------------------------------

    def fetch(self, video_id: str, wait: bool = False) -> None:
        with self._lock:
            if video_id in self._fetching:
                return
            self._fetching.add(video_id)
            epoch = self._epoch.get(video_id, 0)
        video = self.store.video(video_id)
        if (
            self.japanese.model is None
            and self.store.settings()["ai"] != "off"
            and (not video or not video["lang"] or localmt.supports(video["lang"], self.target(video)))
        ):
            threading.Thread(target=self.japanese.warm, daemon=True).start()
        if wait:
            return self._fetch(video_id, epoch)
        threading.Thread(target=self._fetch, args=(video_id, epoch), daemon=True).start()

    def _fetch(self, video_id: str, epoch: int) -> None:
        if self._take(video_id, epoch):
            # Nothing found the quick way. Listening can begin while everything is looked at again.
            self._take(video_id, epoch, thorough=True)

    def _take(self, video_id: str, epoch: int, thorough: bool = False) -> bool:
        """Store what YouTube has. True when it is worth looking again more thoroughly."""
        try:
            if epoch != self._epoch.get(video_id, 0) or self.stop.is_set():
                return False
            if thorough:
                look = self._look(video_id, thorough=True)
            else:
                self._say(video_id, "subs", "YouTube の字幕を確認しています")
                look = self._look(video_id)
            info = look.info
            with self._lock:
                if epoch != self._epoch.get(video_id, 0):
                    return False
                self.store.touch_video(
                    video_id,
                    str(info.get("title") or ""),
                    str(info.get("channel") or info.get("uploader") or ""),
                    int(info.get("duration") or 0),
                )
                tracks = {"manual": sorted(look.manual), "auto": bool(look.auto), "chat": look.has_chat}
                self.store.set_video(video_id, live=look.live, tracks=tracks, checked_at=now())
                video = self.store.video(video_id)
                if video["fixed_lang"]:
                    look.lang = video["fixed_lang"]
                if look.lang and not video["source"]:
                    self.store.set_video(video_id, lang=look.lang)
                if not video["lang"]:
                    self.store.drop_unwanted_views(video_id)
            spoken = look.spoken_track()
            if (
                spoken
                and video["fixed_lang"]
                and base_lang(spoken[0].partition(":")[2]) != video["fixed_lang"]
            ):
                spoken = None
            if not spoken or not spoken[1]:
                if epoch != self._epoch.get(video_id, 0):
                    return False
                again = (
                    not thorough
                    and getattr(look, "quick", False)
                    and not look.live.startswith(("is_", "post_"))
                )
                if not thorough:
                    self._say(video_id, "subs", "")
                if not again:
                    self._no_captions(video_id)
                return again
            source, units = spoken
            word_times = getattr(look, "last_words", [])
            begins = getattr(look, "last_turns", set())
            target = self.target(video | {"lang": look.lang})
            human, warning = None, ""
            try:
                if target and base_lang(target) != base_lang(look.lang):
                    human = look.human_track(target)
            except YouTubeError:
                warning = "投稿者の訳を取得できなかったため、原文から訳します"
            with self._lock, self.store.transaction():
                if epoch != self._epoch.get(video_id, 0) or not self.store.video(video_id):
                    return False
                if self.store.units(video_id) != units:
                    self._epoch[video_id] = epoch + 1
                    self._forget_translation(video_id)
                    self.store.drop_subtitles(video_id)
                    self.store.add_units(video_id, units)
                turns.save(self.store, video_id, begins)
                if word_times:
                    timing.save(self.store, video_id, word_times, "youtube", replace=True)
                self.store.set_video(video_id, source=source, lang=look.lang, checked_at=now())
                if human and human[1]:
                    cues = [(cue, tr) for cue, tr in overlay(units, human[1], look.lang, target) if tr]
                    if cues:
                        self.store.run("DELETE FROM cues WHERE video_id=? AND target=?", video_id, target)
                        self.store.add_cues(video_id, target, cues, "youtube")
                self._say(video_id, "subs", warning)
                self._reasons.pop(video_id, None)
                self._final.discard(video_id)
                self._say(video_id, "asr", "")
            self._clear_audio(video_id)
        except Exception as error:
            if reason := restriction(error):
                self._require_tab(video_id, epoch, reason)
                return False
            if not thorough and epoch == self._epoch.get(video_id, 0) and self.store.video(video_id):
                self.store.set_video(video_id, checked_at=now())
                message = self._reasons[video_id] = user_message(error, "字幕の取得", then="")
                video = self.store.video(video_id)
                tab = getattr(error, "tab", True)
                if getattr(error, "final", False):
                    self._final.add(video_id)
                    if tab:
                        message += IF_PLAYS + TAB_AUDIO
                else:
                    self._final.discard(video_id)
                    if not video["source"] and not video["tracks"]:  # see needs_fetch
                        message += again_at()
                    if tab:
                        message += URGENT + TAB_AUDIO
                self._say(video_id, "subs", message, problem=True)
        finally:
            if not thorough:
                with self._lock:
                    self._fetching.discard(video_id)
            self.wake()
        return False

    def _require_tab(self, video_id, epoch, reason):
        with self._lock:
            video = self.store.video(video_id)
            if video and epoch == self._epoch.get(video_id, 0):
                self.store.set_video(video_id, checked_at=now(), tracks=video["tracks"] | {reason: True})
                self._say(video_id, "asr", "")
                self._say(video_id, "subs", tab_notice(reason), problem=True)

    def _tab_only(self, video):
        return tab_restriction(video) and not self.store.media(video["id"])

    # ---- listening -------------------------------------------------------------------

    def _watched(self, for_audio: bool = False) -> list[tuple[str, Viewing]]:
        """Most recently reported first, so the tab in front wins."""
        with self._lock:
            views = [
                (video_id, replace(v))
                for video_id, v in self.views.items()
                if v.everything
                or v.local_audio
                or (v.local_text and not for_audio)
                or (v.seen and time.monotonic() - v.seen < WATCHING)
            ]
        return sorted(views, key=lambda item: -item[1].seen)

    def next_slot(self, video: dict, view: Viewing, settings: dict) -> int | None:
        """The next 30 seconds to listen to: from the playhead on, then the rest if wanted."""
        if (
            video["id"] in self._fetching
            or self._tab_only(video)
            or video["live"] in ("is_live", "is_upcoming", "post_live")
            or not video["checked_at"]
        ):
            return None
        if video["source"] and not video["source"].startswith(("asr", "live")):
            return None
        if not video["duration"] or (settings["asr"] == "off" and not view.everything):
            return None
        heard = self.store.heard(video["id"])
        total = -(-video["duration"] * 1000 // SLOT_MS)
        here = min(view.pos // SLOT_MS, total - 1)
        # Revisit old recognition only during playback, once per affected slot.
        vid = video["id"]
        if (
            view.seen
            and here in heard
            and video["source"] == "asr"
            and (vid, "repair", here) not in self._tries
        ):
            if self.store.memo(("loop", vid, video["rev"], here), lambda: self._repair_range(vid, here)):
                return here
        ahead = (view.pos + settings["asr_ahead_min"] * 60_000) // SLOT_MS
        whole = view.everything or view.local_audio
        order = range(here, total if whole else min(total, ahead + 1))
        slot = next((s for s in order if s not in heard), None)
        if slot is None and whole:
            slot = next((s for s in range(total) if s not in heard), None)
        return slot

    def _listen_loop(self) -> None:
        """A slow archive download must not block the captured sound of a live tab."""
        while not self.stop.is_set():
            # A background 30-second archive decode shares the listener's lock.
            # Leave it free between live packets, even when the queue briefly drains.
            if self._audio or time.monotonic() - self._captured_at < 5 or not self._listen_ahead():
                self._pause()

    def _live_loop(self) -> None:
        while not self.stop.is_set():
            packet = self._next_live()
            if not packet:
                self._pause()
                continue
            try:
                self._process_live(packet)
                with self._lock:
                    if packet.epoch != self._epoch.get(packet.video_id, 0):
                        continue
                    delay = self._audio.pending_seconds(packet)
                    self._say(
                        packet.video_id, "backlog", f"音声認識中（残り約{delay}秒分）" if delay >= 5 else ""
                    )
            except Exception as error:
                with self._lock:
                    if packet.epoch == self._epoch.get(packet.video_id, 0):
                        message = user_message(error, "音声認識")
                        self._say(packet.video_id, "backlog", message, problem=True)

    def _recognised_language(self, video, lang, sure, words):
        """Wait for a second agreeing speech segment when a short clip is inconclusive."""
        vid = video["id"]
        if video["lang"] or not lang or not words:
            return video["lang"]
        previous, count = self._speech_hint.get(vid, ("", 0))
        if sure >= 0.55 and len(words) >= 2:
            count = count + 1 if previous == lang else 1
            self._speech_hint[vid] = (lang, count)
        else:
            count = 0
        if sure > 0.9 or (sure > 0.7 and len(words) >= 5) or count >= 2:
            self._speech_hint.pop(vid, None)
            self.store.set_video(vid, lang=lang)
            self.store.drop_unwanted_views(vid)
            return lang
        return ""

    def _recognize(self, video, samples, model, rate=None):
        fixed = video["fixed_lang"]
        result = self.listener.words(
            samples, model, fixed or video["lang"], rate or 1.0, fixed=bool(fixed), live=rate is not None
        )
        if result is None:
            return None
        words, lang, sure = result
        speech_usage.local(self.store, samples)
        return words, fixed or lang, sure

    def _transcribe_live(self, packet: Packet, video, samples, model):
        def active():
            return (
                self._api_capture == (packet.video_id, packet.session)
                and self._epoch.get(packet.video_id, 0) == packet.epoch
                and not self.stop.is_set()
            )

        if packet.session and active():
            try:
                result = speech.transcribe(
                    self.store, packet.pcm, video["fixed_lang"], packet.rate, active=active
                )
                return result, None
            except ValueError as exc:
                with self._lock:
                    if active():
                        self._api_capture = None
                        reason = user_message(exc, "OpenAI API の音声認識", then="")
                        message = f"{reason} このPCでの認識に切り替えました。"
                        self._say(packet.video_id, "speech_api", message, problem=True)
        if model == "auto":
            if base_lang(video["fixed_lang"] or video["lang"]) in ("en", "ja"):
                result = self._recognize(video, samples, "sensevoice", packet.rate)
                if result is not None:
                    return result, "sensevoice"
            model = FAST
        return self._recognize(video, samples, model, packet.rate), "whisper"

    def listen_live(self, video_id: str, start: int, rate: float, pcm: bytes, session: str = "") -> None:
        """Recognize one block synchronously, with the same checks as the live queue."""
        self._process_live(Packet(video_id, start, rate, pcm, self._epoch.get(video_id, 0), session))

    def _process_live(self, packet: Packet) -> None:
        import numpy as np

        video_id, start, epoch = packet.video_id, packet.start, packet.epoch
        with self._lock:
            if epoch != self._epoch.get(video_id, 0):
                return
            segment = (video_id, epoch, start, int(packet.duration_ms))
            if segment in self._recent_audio:
                return
            settings = self.store.settings()
            video = self.store.touch_video(video_id)
            if video["tracks"].get(tab_restriction(video)) or self.problem(video_id):
                self._say(video_id, "subs", "")  # the sound is arriving: why it was missing is over
            if video["source"] and not video["source"].startswith(("asr", "live")):
                self._say(video_id, "capture", "取得済みの字幕を使っています。音声の取り込みは停止できます。")
                return
        samples = from_s16(np.frombuffer(packet.pcm, dtype="<i2"))
        (words, lang, sure), source = self._transcribe_live(packet, video, samples, settings["asr_model"])
        shifted = [Word(w.start + start, w.end + start, w.text) for w in words]
        with self._lock, self.store.transaction():
            current = self.store.video(video_id)
            if epoch != self._epoch.get(video_id, 0) or not current:
                return
            if current["source"] and not current["source"].startswith(("asr", "live")):
                return
            # A successful empty transcript also consumed audio time.
            self._recent_audio.append(segment)
            if not words:
                self._say(video_id, "capture", "音声は届いています。聞き取れる話し声を待っています。")
                return
            known = self._recognised_language(current, lang, sure, words)
            self._fill_gaps(video_id, shifted, lang, source=source)
            if not current["source"]:
                self.store.set_video(video_id, source="live")
            self._say(
                video_id,
                "capture",
                {"sensevoice": "SenseVoice", "whisper": "Whisper", None: "OpenAI API"}[source]
                + " で字幕を作っています"
                if known
                else "原文を表示中です。翻訳する言語を判定しています。",
            )
        if (
            settings["speakers"] == "on"
            and current["speaker_count"] != 1
            and 0.9 <= packet.rate <= 1.1
            and not self._heard_live.full()
        ):
            self._heard_live.put((video_id, epoch, start, samples))
        self.wake()

    def _fill_gaps(self, video_id, words, lang, *, source="whisper"):
        """Keep existing live captions when a longer archive or a replay overlaps them."""
        if not words:
            return
        spans = self.store.rows(
            "SELECT start,end FROM units WHERE video_id=? AND start<? AND end>? ORDER BY start",
            video_id,
            words[-1].end,
            words[0].start,
        )
        pending = []
        groups = []
        index = 0
        added = []
        previous_end = 0
        for word in words:
            # As with archive slots, assign a word by its middle. A few milliseconds
            # of recognition drift at a boundary must not discard an entire word.
            middle = (word.start + word.end) // 2
            while index < len(spans) and spans[index]["end"] <= middle:
                previous_end = max(previous_end, spans[index]["end"])
                index += 1
                if pending:
                    groups.extend(to_units(pending, lang))
                    pending = []
            if index == len(spans) or spans[index]["start"] > middle:
                start = max(word.start, previous_end)
                end = min(word.end, spans[index]["start"]) if index < len(spans) else word.end
                if start < end:
                    pending.append(Word(start, end, word.text))
                    added.append(pending[-1])
        groups.extend(to_units(pending, lang))
        if groups:
            self.store.add_units(video_id, groups)
            if source:
                timing.save(self.store, video_id, added, source)

    def _may_listen(self, key: tuple) -> bool:
        """A part that failed rests for a while, then gets another chance."""
        if self._tries.get(key, 0) < MAX_TRIES:
            return True
        if time.monotonic() - self._gave_up.get(key, time.monotonic()) < RETRY_AFTER:
            return False
        self._tries.pop(key, None)
        self._gave_up.pop(key, None)
        return True

    def _listen_ahead(self) -> bool:
        settings = self.store.settings()
        for video_id, view in self._watched(for_audio=True):
            video = self.store.video(video_id)
            slot = self.next_slot(video, view, settings) if video else None
            if slot is None or self._sound_rests(video_id) or not self._may_listen((video_id, "asr", slot)):
                continue
            try:
                heard = self.store.heard(video_id)
                if not heard:
                    first = choose_model(settings["asr_model"], 0)
                    threading.Thread(target=self.listener.warm, args=(first,), daemon=True).start()
                audio = self._sound_of(video_id)
                with self._lock:  # playback went on while the sound was being downloaded
                    view = self.views.get(video_id, view)
                    view = replace(view)
                video = self.store.video(video_id)
                if not video or (video["source"] and not video["source"].startswith(("asr", "live"))):
                    self._clear_audio(video_id)
                    continue
                # Follow the playhead for new subtitles. A repair belongs to
                # the broken line even if playback crossed a slot boundary.
                if slot not in heard:
                    slot = self.next_slot(video, view, settings)
                if slot is not None:
                    lead = slot * SLOT_MS - view.pos if slot * SLOT_MS + SLOT_MS > view.pos else 1 << 60
                    self.listen_slot(video, slot, audio, choose_model(settings["asr_model"], lead))
            except Exception as error:
                video = self.store.video(video_id)
                if restriction(error):
                    return True
                if not video or (video["source"] and not video["source"].startswith(("asr", "live"))):
                    continue  # subtitles arrived meanwhile, and the sound was no longer needed
                key = (video_id, "asr", slot)
                self._tries[key] = self._tries.get(key, 0) + 1
                gave_up = self._tries[key] >= MAX_TRIES
                if gave_up:
                    self._gave_up[key] = time.monotonic()
                    self._clear_audio(video_id)
                message = user_message(error, "音声認識", then="")
                if (gave_up or self._sound_rests(video_id)) and not getattr(error, "final", False):
                    message += again_at()
                self._say(video_id, "asr", message, problem=True)
            return True
        return False

    def _clear_audio(self, video_id):
        """A selected movie and unrelated files must survive completion or removal."""
        if video_id in self._voice_audio:
            return  # still being listened to for the speakers
        for item in cached_audio(video_id, data_dir() / "audio", include_partial=True):
            if self.store.row("SELECT 1 FROM media WHERE path=?", str(item.resolve())):
                continue
            try:
                item.unlink(missing_ok=True)
            except OSError:
                self._say(video_id, "asr", "音声の一時ファイルを削除できませんでした")

    def _sound_of(self, video_id: str, quiet: bool = False):
        # A completed offline video is already the best local source.
        if saved := self.store.media(video_id):
            return saved

        def progress(part: float) -> None:
            if not quiet:
                self._say(video_id, "asr", f"音声を取得しています ({int(part * 10) * 10}%)")

        with self._lock:
            lock = self._sound_locks.setdefault(video_id, threading.Lock())
            epoch = self._epoch.get(video_id, 0)
        with lock:  # recognition and speakers may want the same file at the same time
            if self._sound_rests(video_id):
                raise self._refused[video_id][1]
            try:
                return download_audio(video_id, data_dir() / "audio", progress)
            except YouTubeError as error:
                if reason := restriction(error):
                    self._require_tab(video_id, epoch, reason)
                self._refused[video_id] = (time.monotonic(), error)
                raise

    # ---- speakers --------------------------------------------------------------------

    def next_voice_slot(self, video: dict, view: Viewing, settings: dict) -> int | None:
        """The next minute in which voices are told apart: what is being said, then what follows."""
        if (
            video.get("speaker_count") == 1
            or self._tab_only(video)
            or not video["duration"]
            or not video["source"]
            or video["live"] in ("is_live", "is_upcoming", "post_live")
        ):
            return None
        done = {r["slot"] for r in self.store.rows("SELECT slot FROM voiced WHERE video_id=?", video["id"])}
        size = speakers.SLOT_MS
        total = -(-video["duration"] * 1000 // size)
        here = min(view.pos // size, total - 1)
        ahead = (view.pos + settings["ai_ahead_min"] * 60_000) // size
        order = range(here, total if view.everything else min(total, ahead + 1))
        slot = next((s for s in order if s not in done), None)
        if slot is None and view.everything:
            slot = next((s for s in range(total) if s not in done), None)
        return slot

    def _voice_loop(self) -> None:
        while not self.stop.is_set():
            try:
                if not self._voice_next():
                    self._pause()
            except Exception as error:  # subtitles matter more than labels: note it and go on
                print(f"ytll: speakers: {error}", flush=True)
                self.stop.wait(30)

    def _voice_next(self) -> bool:
        try:
            video_id, epoch, start, samples = self._heard_live.get_nowait()
        except queue.Empty:
            pass
        else:
            found = self.voices.analyse(samples)
            with self._lock:
                if epoch == self._epoch.get(video_id, 0) and self.store.video(video_id):
                    speakers.link(self.store, video_id, start, found)
            return True
        settings = self.store.settings()
        # Old videos that only get their text completed are nobody's to listen to now.
        watched = self._watched(for_audio=True)
        for video_id in self._voice_audio - {video_id for video_id, _ in watched}:
            self._voice_audio.discard(video_id)
            video = self.store.video(video_id)
            # Recognition clears the sound itself once it has heard everything.
            if not video or not video["source"].startswith(("asr", "live")):
                self._clear_audio(video_id)
        if settings["speakers"] == "off":
            return False
        for video_id, view in watched:
            video = self.store.video(video_id)
            if not video or video_id in self._fetching:
                continue
            slot = self.next_voice_slot(video, view, settings)
            key = (video_id, "voice", slot)
            if slot is None or self._tries.get(key, 0) >= MAX_TRIES or self._sound_rests(video_id):
                continue
            epoch = self._epoch.get(video_id, 0)
            try:
                self._voice_audio.add(video_id)
                audio = self._sound_of(video_id, quiet=True)
                found = self.voices.analyse(read_pcm(audio, slot * speakers.SLOT_MS, speakers.SLOT_MS))
            except Exception:
                self._tries[key] = self._tries.get(key, 0) + 1
                raise
            with self._lock:
                if epoch == self._epoch.get(video_id, 0) and self.store.video(video_id):
                    speakers.link(self.store, video_id, slot * speakers.SLOT_MS, found, slot)
            return True
        return False

    def _repair_range(self, vid, slot):
        span = cached_loop(self.store.units(vid, slot * SLOT_MS, (slot + 1) * SLOT_MS))
        if not span:
            return None
        start, end = span
        if self.store.row(
            "SELECT 1 FROM translation_edits WHERE video_id=?1 AND start<?3 AND end>?2"
            " UNION ALL SELECT 1 FROM phrases WHERE video_id=?1 AND start<?3 AND max(start+1,end)>?2"
            " UNION ALL SELECT 1 FROM cues WHERE video_id=?1 AND start<?3 AND end>?2"
            " AND engine IN ('edited','youtube') LIMIT 1",
            vid,
            start,
            end,
        ):
            return None
        return span

    def _repair_saved(self, vid, slot, words, lang):
        """Recheck edits inside the write transaction. Never clear a slot to retry it."""
        span = self._repair_range(vid, slot)
        if not span:
            return
        start, end = span
        fresh = [
            Word(max(start, w.start), min(end, w.end), w.text)
            for w in words
            if start <= (w.start + w.end) // 2 < end
        ]
        units = to_units(fresh, lang)
        if not units or units[-1].end - units[0].start < (end - start) // 2 or cached_loop(units):
            return
        self.store.run("DELETE FROM units WHERE video_id=? AND start>=? AND start<?", vid, start, end)
        self.store.run("DELETE FROM word_times WHERE video_id=? AND start>=? AND start<?", vid, start, end)
        self.store.run("DELETE FROM cues WHERE video_id=? AND start<? AND end>?", vid, end, start)
        self.store.run("DELETE FROM coaching WHERE video_id=? AND start>=? AND start<?", vid, start, end)
        self.store.add_units(vid, units)
        timing.save(self.store, vid, fresh, "whisper")
        self._epoch[vid] = self._epoch.get(vid, 0) + 1  # discard in-flight translations of the loop
        self._forget_translation(vid)

    def listen_slot(self, video: dict, slot: int, audio, model: str) -> None:
        video_id = video["id"]
        epoch = self._epoch.get(video_id, 0)
        video = self.store.video(video_id)
        if not video:
            return
        begin = slot * SLOT_MS
        lead = min(begin, MARGIN_MS)
        samples = read_pcm(audio, begin - lead, lead + SLOT_MS + MARGIN_MS)
        words, lang, sure = self._recognize(video, samples, model)
        shifted = [Word(w.start + begin - lead, w.end + begin - lead, w.text) for w in words]
        # A word belongs to the slot its middle falls in, so the margins never repeat it.
        inside = [w for w in shifted if begin <= (w.start + w.end) // 2 < begin + SLOT_MS]
        with self._lock, self.store.transaction():
            current = self.store.video(video_id)
            if epoch != self._epoch.get(video_id, 0) or not current:
                return
            if current["source"] and not current["source"].startswith(("asr", "live")):
                return
            if current["source"] == "asr" and slot in self.store.heard(video_id):
                self._repair_saved(video_id, slot, inside, lang)
                self._tries[video_id, "repair", slot] = 1
            else:
                self._recognised_language(current, lang, sure, inside)
                self._fill_gaps(video_id, inside, lang)
                self.store.mark_heard(video_id, slot)
            if current["source"] != "asr":
                self.store.set_video(video_id, source="asr")
            total = -(-current["duration"] * 1000 // SLOT_MS)
            heard = len(self.store.heard(video_id))
        # Let the translator read the committed captions immediately, as for live audio.
        self.wake()
        if heard >= total:
            self._clear_audio(video_id)
            self._say(video_id, "asr", "音声認識で全体の字幕ができました")
        else:
            self._say(
                video_id,
                "asr",
                f"音声認識で字幕を作成: {heard * SLOT_MS // 60_000} / {total * SLOT_MS // 60_000} 分",
            )

    # ---- correcting and translating --------------------------------------------------

    def next_batch(
        self, video: dict, view: Viewing, settings: dict, size: int, draft: bool = False
    ) -> list | None:
        """Consecutive units without a finished cue, or None while it is better to wait.

        A `draft` is made on this machine where nothing is translated yet, until the agent answers.
        """
        video_id, target = video["id"], self.target(video)
        local = draft or settings["ai"] == "local"
        below = 0 if draft else quality.wanted(settings)

        def untried(units: list) -> list:
            return [u for u in units if draft or self._tries.get((video_id, target, u.start), 0) < MAX_TRIES]

        ahead = settings["ai_ahead_min"] * 60_000
        begin = max(0, view.pos - BEHIND_MS)
        # Start when half the lead is used up, then take a full batch: a few large calls
        # instead of one call for every line that comes into range.
        near = untried(self.store.pending_units(video_id, target, begin, view.pos + ahead // 2, below))
        if not local and view.resume and not video["source"].startswith("live"):
            # After a seek the player may display the previous reply too. Include it
            # in this request only when adjacent, skipping the rest of the 45s backlog.
            anchor = min(view.resume, view.pos)
            at = next((i for i, u in enumerate(near) if u.end > anchor), len(near))
            for _ in range(min(view.visible, size) - 1):
                if not 0 < at < len(near) or near[at].start - near[at - 1].end > subtitle_context.GAP:
                    break
                if self.store.units(video_id, near[at - 1].start + 1, near[at].start):
                    break
                at -= 1
            near = near[at:]
        if local:  # small batches cost nothing extra here: begin with what is being said
            soon = (i for i, u in enumerate(near) if u.end > view.pos and u.start < view.pos + 20_000)
            at = next(soon, None)
            if at is not None:
                # After a jump into the middle of a sentence, go back to where it began.
                for before in reversed(near[max(0, at - 3) : at]):
                    if near[at].start - before.end >= 900 or SENTENCE_END.search(before.text):
                        break
                    at -= 1
                near, size = near[at:], FIRST_LINES
        whole = not draft and (view.everything or (view.local_text and settings["ai"] == "local"))
        if not near and whole:
            if not view.everything:
                below = 0  # catching up on a whole video never redoes what it already has
            near = untried(self.store.pending_units(video_id, target, 0, 1 << 60, below))
        if not near:
            # The draft worker usually runs out of work first. It must never reset the
            # agent's clock, or a live stream can stay on word-for-word drafts forever.
            if not draft:
                self._first_pending.pop(video_id, None)
            return None
        # Do not send a long transcript to an agent just because it fits in the batch.
        first = near[0].start
        end = (1 << 60) if whole else view.pos + ahead
        rows = self.store.rows(
            "SELECT start FROM units WHERE video_id=? AND start>=? AND start<? ORDER BY start LIMIT ?",
            video_id,
            first,
            end,
            size,
        )
        if not rows:
            return None
        waiting = {
            u.start: u
            for u in self.store.pending_units(video_id, target, first, rows[-1]["start"] + 1, below)
        }
        batch = []
        for row in rows:
            start = row["start"]
            if start not in waiting or not untried([waiting[start]]):
                break
            batch.append(waiting[start])
        if not batch:
            return None
        if local:
            return batch
        now = time.monotonic()
        watching = view.seen and now - view.seen < WATCHING
        live = _streaming(video)
        growing = (live and (watching or video["live"] in ("is_live", "is_upcoming", "post_live"))) or (
            self.next_slot(video, view, settings) is not None
        )
        urgent = watching and (live or batch[0].start <= view.pos + 6000)
        if growing and len(batch) < min(size, 30):
            since = self._first_pending.setdefault(video_id, now)
            if urgent:
                # Send the first complete sentence immediately. Don't add another
                # waiting period when the CLI has already spent it translating.
                if live and now - self._live_sent.get(video_id, -LIVE_INTERVAL) < LIVE_INTERVAL:
                    return None
                if not any(SENTENCE_END.search(u.text) for u in batch) and now - since < FRAGMENT_WAIT:
                    return None
            elif now - since < (6 if live or batch[0].start < view.pos + 20_000 else 40):
                return None
            # A live PCM block can end in mid-sentence. Translate the finished
            # sentences now and let the trailing clause meet the next block.
            # Always release a lone fragment, even when the stream stops.
            if live and not SENTENCE_END.search(batch[-1].text):
                for i in range(len(batch) - 1, 0, -1):
                    if SENTENCE_END.search(batch[i - 1].text) or batch[i].start - batch[i - 1].end >= 1000:
                        batch = batch[:i]
                        break
        if urgent and not live and len(batch) > 12:
            # A provider that only returns a complete message must not hold the
            # visible sentence behind up to 160 lines. Keep full batches for read-ahead.
            cut = next((i for i in range(8, 13) if SENTENCE_END.search(batch[i - 1].text)), 12)
            batch = batch[:cut]
        self._first_pending.pop(video_id, None)
        return batch

    def _ai_loop(self) -> None:
        while not self.stop.is_set():
            try:
                if not self._translate_next():
                    self.meter.finish()
                    self._pause()
            except Exception as error:  # keep the loop alive whatever a video contains
                self.meter.finish()
                print(f"ytll: ai loop: {error}", flush=True)
                time.sleep(2)

    def _draft_loop(self) -> None:
        """While an agent is working, a plain local translation is better than none."""
        while not self.stop.is_set():
            try:
                if not self._draft_next():
                    self._pause()
            except Exception as error:
                print(f"ytll: drafts: {error}", flush=True)
                self.stop.wait(30)

    def _draft_next(self) -> bool:
        settings = self.store.settings()
        if settings["ai"] in ("local", "off") or not localmt.installed():
            return False
        for video_id, view in self._watched():
            video = self.store.video(video_id)
            if not video or not video["source"] or video_id in self._fetching:
                continue
            if not localmt.supports(video["lang"], self.target(video)):
                continue
            if batch := self.next_batch(video, view, settings, ai_module.BATCH["local"], draft=True):
                self._translate_here(video, batch)
                return True
        return False

    def _retire(self, video_id, video, view, settings):
        if not (view.local_text or view.everything) or self.fetching(video_id):
            return
        # A batch is still forming. Do not abandon a requested full transcription.
        if video and (view.everything or view.local_audio):
            slot = self.next_slot(video, view, settings)
            if (slot is not None and not self.asr_failed(video_id, slot)) or video_id in self._first_pending:
                return
        with self._lock:
            current = self.views.get(video_id)
            if current and current.seen == view.seen and current.job == view.job:
                current.local_audio = current.local_text = current.everything = False
                if not current.seen or time.monotonic() - current.seen >= WATCHING:
                    del self.views[video_id]

    def _translate_next(self) -> bool:
        settings = self.store.settings()
        names = self.ai.candidates(settings["ai"])
        if settings["ai"] == "local" and time.monotonic() < self._model_retry:
            return False
        for video_id, view in self._watched():
            video = self.store.video(video_id)
            if video_id in self._fetching:
                continue
            if not video or not video["source"] or not video["lang"] or settings["ai"] == "off":
                self._retire(video_id, video, view, settings)
                continue
            if (
                view.local_text
                and settings["ai"] != "local"
                and not view.everything
                and (not view.seen or time.monotonic() - view.seen >= WATCHING)
            ):
                self._retire(video_id, video, view, settings)
                continue
            if not names:
                continue
            if settings["ai"] == "local" and not localmt.supports(video["lang"], self.target(video)):
                self._say(
                    video_id,
                    "ai",
                    "端末内翻訳は英語から日本語に対応しています。他の言語は設定で AI を選んでください。",
                )
                self._retire(video_id, video, view, settings)
                continue
            batch = self.next_batch(video, view, settings, ai_module.BATCH[names[0]])
            if batch:
                if settings["ai"] != "local" and _streaming(video):
                    self._live_sent[video_id] = time.monotonic()
                self.translate(video, batch, settings["ai"], job=view.job if view.everything else 0)
                return True
            self._retire(video_id, video, view, settings)
        return False

    def _forget_translation(self, video_id):
        self._live_sent.pop(video_id, None)
        self._scenes.pop(video_id, None)
        self.ai.forget(video_id)
        for key in list(self._previews):
            if key[0] == video_id:
                self._previews.pop(key, None)

    def player_cues(self, video_id, target, start, end):
        with self._lock:
            rows = self.store.cues(video_id, target, start, end)
            settings = self.store.settings()
            if settings["ai"] not in ("local", "off"):
                rows = subtitle_context.overlay(rows, self._previews.get((video_id, target)))
        return quality.mark_drafts(rows, settings)

    def translate(self, video: dict, batch: list, choice: str, *, job=0) -> None:
        if choice == "local":
            return self._translate_here(video, batch)
        video_id, target = video["id"], self.target(video)
        epoch = self._epoch.get(video_id, 0)
        settings = self.store.settings()
        before, after = subtitle_context.nearby(self.store, video_id, batch)
        languages = (video["lang"], target)
        scene = self._scenes.get(video_id)
        if scene and not scene.follows(languages, batch[0].start):
            scene = None
        changes = turns.starts(self.store, video_id, batch[0].start, batch[-1].end)
        # Mark long gaps in the same call. Sparse captions must not cost one request per line.
        breaks = {
            b.start for a, b in zip(batch, batch[1:], strict=False) if b.start - a.end > subtitle_context.GAP
        }
        changes.update(breaks)
        level = settings["ai_quality"]
        preview_key = (video_id, target)
        last_preview = float("-inf")

        def preview(text):
            nonlocal last_preview
            if text and time.monotonic() - last_preview < 0.15:
                return
            partial = ai_module.completed_prefix(text, batch, video["lang"], changes) if text else []
            if text and not partial:
                return
            with self._lock:
                if epoch != self._epoch.get(video_id, 0):
                    return
                if partial and self._previews.get(preview_key) != partial:
                    self._previews[preview_key] = partial
                    last_preview = time.monotonic()
                    self.store.bump(video_id)
                elif not text and self._previews.pop(preview_key, None):
                    self.store.bump(video_id)

        def parse(value):
            cues = ai_module.read_cues(value, batch, video["lang"], changes)
            hint = value.get("s")
            return cues, " ".join(hint.split())[:64] if isinstance(hint, str) else ""

        received = False
        try:
            provider, (cues, hint) = self.ai.ask(
                choice,
                lambda _provider: ai_module.cue_prompt(
                    batch,
                    before,
                    after,
                    video["lang"],
                    target,
                    open_end=bool(after) and len(batch) >= 8,
                    turns=changes,
                    about=" / ".join(filter(None, (video["title"][:88], video["channel"][:30]))),
                    scene=scene.hint if scene else "",
                ),
                parse,
                level,
                settings=settings,
                on_start=lambda provider: self.meter.start(video_id, job, provider),
                on_text=preview,
                cache_video=video_id,
                cache_if=lambda result: all(
                    any(c.start <= u.start < c.end for c, _ in result[0]) for u in batch
                ),
            )
            received = True
        except ai_module.MuseBusy as error:
            self._say(video_id, "ai", str(error), problem=True)
            return
        except AIError as error:
            for unit in batch:
                key = (video_id, target, unit.start)
                self._tries[key] = self._tries.get(key, 0) + 1
            self._say(video_id, "ai", str(error), problem=True)
            return
        finally:
            if not received:
                preview("")
        with self._lock, self.store.transaction():
            # Never show an old draft between the last streamed row and its final commit.
            preview("")
            if epoch != self._epoch.get(video_id, 0) or not self.store.video(video_id):
                self._forget_translation(video_id)
                return
            # New edits, a new subtitle track or a higher quality result can arrive mid-request.
            original = self.store.units(video_id, batch[0].start, batch[-1].start + 1)
            if original != batch:
                return
            protected = self.store.rows(
                "SELECT start,end,engine FROM cues WHERE video_id=? AND target=? AND end>? AND start<?",
                video_id,
                target,
                batch[0].start,
                batch[-1].end,
            )
            cues = [
                (u, tr)
                for u, tr in cues
                if not any(
                    r["start"] < u.end
                    and r["end"] > u.start
                    and quality.rank(r["engine"]) >= quality.wanted(settings)
                    for r in protected
                )
            ]
            if not cues:
                return
            self.store.add_cues(video_id, target, cues, quality.name(provider, level))
            if breaks and not hint:
                self._scenes.pop(video_id, None)
            elif hint or scene:
                self._scenes[video_id] = subtitle_context.Scene(
                    languages, batch[0].start if hint else scene.start, cues[-1][0].end, hint or scene.hint
                )
        rank = quality.wanted(settings)
        for unit in self.store.pending_units(video_id, target, batch[0].start, batch[-1].end, rank):
            key = (video_id, target, unit.start)
            self._tries[key] = self._tries.get(key, 0) + 1
        self._say(video_id, "ai", "")

    def _translate_here(self, video: dict, batch: list) -> None:
        """Translate on this machine, a sentence at a time."""
        video_id, target = video["id"], self.target(video)
        epoch = self._epoch.get(video_id, 0)
        if not localmt.supports(video["lang"], target):
            raise AIError("端末内翻訳は英語から日本語に対応しています")
        groups = sentences(batch, turns.starts(self.store, video_id, batch[0].start, batch[-1].end))
        tail = batch[-1]
        if len(groups) > 1 and not SENTENCE_END.search(tail.text):
            if self.store.units(video_id, tail.start + 1, tail.end + 900):
                groups.pop()  # its other half comes with the next batch
        whole = [Unit(g[0].start, g[-1].end, join_text([u.text for u in g], video["lang"])) for g in groups]
        # Publish the playing sentence(s) as soon as they finish, then fill the rest in bulk.
        cut = 2 if video_id in self.views else len(whole)
        for part in (whole[:cut], whole[cut:]):
            if not part:
                continue
            previous = self.store.units(video_id, max(0, part[0].start - 9000), part[0].start)
            try:
                result = self.japanese.nearby(part, previous[-1] if previous else None)
            except AIError as error:
                self._model_retry = time.monotonic() + 60
                self._say(video_id, "ai", str(error), problem=True)
                return
            with self._lock, self.store.transaction():
                if epoch != self._epoch.get(video_id, 0) or not self.store.video(video_id):
                    return
                # An agent or a person may have finished some of these lines meanwhile.
                rank = quality.rank(quality.LOCAL)
                waiting = set(self.store.pending_units(video_id, target, part[0].start, part[-1].end, rank))
                result = [
                    (cue, tr)
                    for cue, tr in result
                    if all(u in waiting for u in batch if cue.start <= u.start < cue.end)
                ]
                if result:
                    self.store.add_cues(video_id, target, result, quality.LOCAL)
                if self.store.settings()["ai"] == "local":
                    self._say(video_id, "ai", "")

    def prepare(self, video_id: str, say=print) -> None:
        """Run one foreground job. No polling of a worker that may have exhausted its retries."""
        video = self.store.video(video_id)
        if video["live"] in ("is_live", "is_upcoming", "post_live"):
            raise ValueError("配信中です。拡張機能で音声を取り込むか、配信終了後に再試行してください")
        self.store.save_video(video_id)
        settings = self.store.settings()
        view = Viewing(everything=True, job=time.time_ns() // 1_000_000)
        while (slot := self.next_slot(video, view, settings)) is not None:
            for attempt in range(MAX_TRIES):
                try:
                    audio = self._sound_of(video_id)
                    self.listen_slot(video, slot, audio, choose_model(settings["asr_model"], slot * SLOT_MS))
                    break
                except Exception as error:
                    if attempt + 1 == MAX_TRIES:
                        self._clear_audio(video_id)
                        reason = user_message(error, "音声認識", then="")
                        raise RuntimeError(
                            f"音声認識が {slot * SLOT_MS // 1000} 秒で停止しました。"
                            f"処理済みの区間は保存済みです。{reason}"
                        ) from error
            say(self.status.get(video_id, {}).get("asr", ""))
            video = self.store.video(video_id)
        if not self.store.units(video_id):
            raise ValueError(
                self.status.get(video_id, {}).get("subs")
                or "字幕がありません。音声と動画の情報を確認してください"
            )
        if settings["ai"] == "off":
            return
        if not video["lang"]:
            raise ValueError("原語を判定できませんでした。原文を保存しました")
        target = self.target(video)
        while True:
            names = self.ai.candidates(settings["ai"])
            if not names:
                if self.store.pending_units(video_id, target, 0, 1 << 60, quality.wanted(settings)):
                    raise AIError(
                        self.status.get(video_id, {}).get("ai")
                        or "原文を保存しました。設定した AI の利用状況を確認してください"
                    )
                break
            batch = self.next_batch(video, view, settings, ai_module.BATCH[names[0]])
            if not batch:
                break
            self.translate(video, batch, settings["ai"], job=view.job)
            if settings["ai"] == "local" and self._model_retry > time.monotonic():
                raise AIError(self.status[video_id]["ai"])
            say(f"翻訳中　{batch[-1].end // 1000} 秒まで")
        if left := self.store.pending_units(video_id, target, 0, 1 << 60):
            raise AIError(f"翻訳できなかった字幕が {len(left)} 件あります。処理済みの訳は保存済みです")

    # ---- phrases ---------------------------------------------------------------------

    def find_phrases(self, video_id: str, per_part: int = 12) -> int:
        """Read the whole transcript and suggest phrases. Suggestions wait for approval."""
        video, settings = self.store.video(video_id), self.store.settings()
        if not video:
            raise ValueError("その動画はまだ開いていません")
        lines = self.store.cues(video_id, self.target(video))
        if not lines:
            raise ValueError("字幕がまだありません")
        if settings["ai"] in ("off", "local"):
            from .listening import suggestions

            found = suggestions(self.store, video, lines, settings["daily"])
            return sum(
                self.save_phrase(
                    video_id,
                    c["start"],
                    c["end"],
                    c["text"],
                    c["tr"],
                    c["context"],
                    c["note"],
                    "pattern",
                    False,
                )
                is not None
                for c in found
            )
        explain = target_for(settings, video["lang"])
        saved = 0
        self._say(video_id, "phrases", "全文からフレーズを選んでいます")
        # Rank the entire transcript on the PC. For a multi-hour broadcast ask the selected
        # agent just once, with representative lines spread across the remaining timeline.
        from .listening import suggestions, video_lesson

        count = max(1, min(per_part, settings["daily"]))
        featured = video_lesson(self.store, video_id)[:count]
        featured += suggestions(self.store, video, lines, count * 4)
        starts = {card["start"] for card in featured}
        by_time = {line["start"]: line for line in lines if line["start"] in starts}
        n = min(80, len(lines))
        for i in range(n):
            item = lines[i * len(lines) // n]
            by_time.setdefault(item["start"], item)
        part = sorted(by_time.values(), key=lambda line: line["start"])
        known = [
            row["text"]
            for row in self.store.rows(
                "SELECT text FROM phrases WHERE video_id=? ORDER BY id DESC LIMIT 80", video_id
            )
        ]
        _, found = self.ai.ask(
            settings["ai"],
            lambda _p: ai_module.phrase_prompt(part, video["lang"], explain, settings["level"], count, known),
            lambda value: ai_module.read_phrases(value, part),
            settings=settings,
        )
        seen = {phrase.casefold() for phrase in known}
        for item in found:
            if saved >= count:
                break
            name = item["text"].casefold()
            if name in seen:
                continue
            seen.add(name)
            line = item["line"]
            saved += (
                self.save_phrase(
                    video_id,
                    line["start"],
                    line["end"],
                    item["text"],
                    item["tr"],
                    context=line["text"],
                    note=item["note"],
                    origin="ai",
                    learning=False,
                )
                is not None
            )
        self._say(video_id, "phrases", f"フレーズの候補を {saved} 件追加しました")
        return saved

    def save_phrase(self, *args, **kwargs) -> int | None:
        return self.store.save_phrase(*args, **kwargs)
