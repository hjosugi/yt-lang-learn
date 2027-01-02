"""The local HTTP server used by the extension and by the history / review page.

It listens on 127.0.0.1 only. Any web page can send requests there, so each one must name us in
its Host header (stops DNS rebinding), and every /api request must carry the X-YTLL header: a
page on another site can only add it after a CORS preflight, which is never granted.
"""

from __future__ import annotations

import json
import re
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import (
    __version__,
    ai,
    allowance,
    coach,
    drive,
    hermes,
    history,
    listening,
    localmt,
    models,
    muse,
    notes,
    picker,
    playback,
    preflight,
    reader,
    review,
    search,
    speakers,
    speech,
    speech_usage,
    textindex,
    timing,
    translations,
    turns,
    usage,
    video_usage,
)
from .ai import AIError
from .archive import Archive
from .asr import PCM_BYTES_PER_SECOND, SAMPLE_BYTES
from .db import Store, now
from .engine import Engine
from .errors import RESTRICTIONS, RETRY_NOTE, tab_notice, tab_part, user_message
from .export import TEXT_FORMATS, default_folder, make_video, safe_name, save_subtitles
from .launch import extension_path
from .youtube import VIDEO_ID, YouTubeError, tab_restriction
from .youtube import warm as warm_youtube

HOST, PORT = "127.0.0.1", 4820
EXTENSION = "chrome-extension://elkcooikkihlebjenpklclfkbahikdkh"  # fixed by "key" in extension/manifest.json
MAX_JSON = 256 * 1024
MAX_AUDIO = PCM_BYTES_PER_SECOND * 40  # 40 seconds
PAGES = {
    "/icon.png": ("icons/32.png", "image/png"),
    "/bootstrap.min.css": ("bootstrap.min.css", "text/css; charset=utf-8"),
    "/bootstrap.LICENSE": ("bootstrap.LICENSE", "text/plain; charset=utf-8"),
    "/theme.css": ("theme.css", "text/css; charset=utf-8"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8"),
    "/connection.js": ("connection.js", "text/javascript; charset=utf-8"),
    "/errors.js": ("errors.js", "text/javascript; charset=utf-8"),
    "/recognition.js": ("recognition.js", "text/javascript; charset=utf-8"),
    "/voices.js": ("voices.js", "text/javascript; charset=utf-8"),
    "/timing.js": ("timing.js", "text/javascript; charset=utf-8"),
    "/scenes.js": ("scenes.js", "text/javascript; charset=utf-8"),
    "/player.js": ("player.js", "text/javascript; charset=utf-8"),
    "/reader.js": ("reader.js", "text/javascript; charset=utf-8"),
    "/phrases.js": ("phrases.js", "text/javascript; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/listen.js": ("listen.js", "text/javascript; charset=utf-8"),
    "/storage.js": ("storage.js", "text/javascript; charset=utf-8"),
    "/usage.js": ("usage.js", "text/javascript; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/videos.js": ("videos.js", "text/javascript; charset=utf-8"),
    "/bootstrap.bundle.min.js": ("bootstrap.bundle.min.js", "text/javascript; charset=utf-8"),
}
# The pages and the extension look the same because they load the same files.
SHARED = {
    "bootstrap.min.css",
    "bootstrap.LICENSE",
    "icons/32.png",
    "theme.css",
    "theme.js",
    "connection.js",
    "errors.js",
    "timing.js",
    "voices.js",
    "recognition.js",
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' https://i.ytimg.com data:; media-src blob:; frame-src https://www.youtube-nocookie.com; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class BadRequest(ValueError):
    user_facing = True


class App:
    def __init__(self, store: Store, engine: Engine) -> None:
        self.store, self.engine = store, engine
        self.exports: list[dict] = []
        self._export_lock = threading.Lock()  # one at a time: they are heavy on disk and network
        self._jobs = threading.Lock()
        self._ids = 0
        self.archive = Archive(engine)
        self.coach_lock = threading.Lock()
        self.notes = notes.Recorder(store)
        self.drive = drive.Worker(store)
        self.preflight = preflight.Preflight(engine)

    def start_export(self, video: dict, options: dict) -> dict:
        settings = self.store.settings()
        folder = default_folder(settings["video_dir"])
        with self._jobs:
            self._ids += 1
            job = {"id": self._ids, "video_id": video["id"], "title": video["title"], "state": "waiting",
                   "message": "順番を待っています", "path": "", "at": now()}  # fmt: skip
            self.exports.insert(0, job)
            self.exports[:] = [
                item
                for i, item in enumerate(self.exports)
                if i < 30 or item["state"] in ("waiting", "running", "cancelling", "saving")
            ]

        def progress(message=None, *, saving=False):
            with self._jobs:
                if job["state"] in ("cancelling", "cancelled"):
                    raise InterruptedError("キャンセルしました")
                if saving:
                    job.update(state="saving", message="保存しています")
                elif message:
                    job.update(state="running", message=message)

        def work() -> None:
            with self._export_lock:
                try:
                    progress("字幕を確認しています")
                    cues = self.store.cues(video["id"], self.engine.target(video))
                    path = make_video(video, cues, folder, say=progress, check=progress, **options)
                    progress(saving=True)
                    if not options["section"]:
                        self.store.remember_media(video["id"], path)
                    if settings["video_drive"] == "on" and self.store.settings()["video_drive"] == "on":
                        drive.enqueue(self.store, video["id"], path)
                        self.drive.wake.set()
                    with self._jobs:
                        job.update(state="done", message="", path=str(path))
                except Exception as error:
                    with self._jobs:
                        if job["state"] in ("cancelling", "cancelled"):
                            job.update(state="cancelled", message="")
                        else:
                            job.update(state="failed", message=user_message(error, "動画の保存"))

        threading.Thread(target=work, daemon=True).start()
        return job.copy()

    def cancel_export(self, job_id: int, dismiss: bool) -> None:
        with self._jobs:
            for job in self.exports:
                if job["id"] != job_id:
                    continue
                if dismiss and job["state"] in ("failed", "cancelled", "done"):
                    self.exports.remove(job)
                    return
                if not dismiss and job["state"] in ("waiting", "running"):
                    state = "cancelled" if job["state"] == "waiting" else "cancelling"
                    job.update(state=state, message="")
                    return
        raise BadRequest("作成状況が変わりました。一覧を更新してください。")


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, app: App, port: int = PORT) -> None:
        self.app = app
        super().__init__((HOST, port), Handler)

    def server_bind(self) -> None:
        self.allow_reuse_address = True
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    server_version = "ytll"
    sys_version = ""

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - name set by the base class
        pass

    def handle_one_request(self) -> None:
        # Browsers drop idle keep-alive sockets when closing a tab. The next
        # request line is read by the base class, outside _dispatch.
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    # ---- plumbing --------------------------------------------------------------------

    def _dispatch(self, method: str) -> None:
        self.app, self.store, self.engine = self.server.app, self.server.app.store, self.server.app.engine
        url = urlsplit(self.path)
        self.query = {key: values[0] for key, values in parse_qs(url.query).items()}
        port = self.server.server_address[1]
        own = {f"http://{name}:{port}" for name in (HOST, "localhost")}
        try:
            if f"http://{self.headers.get('Host', '')}" not in own:
                return self._refuse()
            if method == "GET" and url.path in PAGES:
                name, kind = PAGES[url.path]
                base = extension_path() if name in SHARED else resources.files(__package__).joinpath("web")
                body = base.joinpath(name).read_bytes()
                if name == "index.html":  # known before the first paint, so the page never flashes
                    theme = self.store.settings()["theme"].encode()
                    body = body.replace(b'data-theme="auto"', b'data-theme="' + theme + b'"', 1)
                return self._send(HTTPStatus.OK, body, kind)
            if self.headers.get("Origin") not in {None, EXTENSION, *own} or not self.headers.get("X-YTLL"):
                return self._refuse()
            for wanted, pattern, route in ROUTES:
                found = pattern.fullmatch(url.path)
                if found and wanted == method:
                    result = route(self, **found.groupdict())
                    if isinstance(result, bytes):
                        return self._send(HTTPStatus.OK, result, "audio/wav")
                    return self._json(result)
            self._fail(HTTPStatus.NOT_FOUND, "そのような操作はありません")
        except (BadRequest, YouTubeError, AIError, ValueError) as error:
            self._fail(HTTPStatus.BAD_REQUEST, user_message(error, "操作"))
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True
        except Exception as error:
            self._fail(HTTPStatus.INTERNAL_SERVER_ERROR, user_message(error, "操作"))

    def _refuse(self) -> None:
        self._fail(HTTPStatus.FORBIDDEN, "forbidden")

    def _fail(self, status: int, message: str) -> None:
        self.close_connection = True  # the request body may not have been read
        self._send(status, json.dumps({"error": message}, ensure_ascii=False).encode(), "application/json")

    def _json(self, value) -> None:
        self._send(
            HTTPStatus.OK,
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(),
            "application/json",
        )

    def _send(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")  # the YouTube player needs one
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read(self, limit: int) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError as error:
            raise BadRequest("Content-Length が不正です") from error
        if not 0 <= length <= limit:
            raise BadRequest("送られたデータが大きすぎます")
        data = self.rfile.read(length)
        if len(data) != length:
            # EOF before Content-Length. Close without acknowledging a partial upload.
            raise ConnectionError("送信中に接続が切れました。")
        return data

    def _body(self) -> dict:
        try:
            value = json.loads(self._read(MAX_JSON) or b"{}")
        except ValueError as error:
            raise BadRequest("JSON として読めません") from error
        if not isinstance(value, dict):
            raise BadRequest("JSON のオブジェクトが必要です")
        return value

    def _video(self, video: str) -> dict:
        found = self.store.video(video)
        if not found:
            raise BadRequest("その動画はまだ開いていません")
        return found

    # ---- playback --------------------------------------------------------------------

    def health(self) -> dict:
        """A visible page can check the server without checking the translation providers."""
        return {"app": "ytll", "version": __version__}

    def ping(self) -> dict:
        settings = self.store.settings()
        available = self.engine.ai.candidates(settings["ai"])
        if settings["ai"] == "local" and not localmt.installed():
            available = []
        check = self.app.preflight.confirmed(settings)
        return {
            **self.health(),
            "speech_api": speech.registered(),
            "speech_hour_usd": speech_usage.cost(3600),
            "settings": settings,
            "default_folder": str(default_folder()),
            "drive_folder": drive.DESTINATION,
            "ai": available,
            "translation_check": check if check and check["provider"] in available else None,
        }

    def watch(self, video: str) -> dict:
        body = self._body()
        keep = self.store.keeps_history(self.store.video(video))
        if "session" in body:
            if keep:
                history.snapshot(self.store, video, body)
            body["watched"] = 0
            body["playing"] = False
        self.engine.report(
            video,
            whole(body.get("pos")),
            min(whole(body.get("watched")), 60_000),
            str(body.get("title") or "")[:300],
            str(body.get("channel") or "")[:200],
            whole(body.get("duration")),
            bool(body.get("playing")),
            visible=whole(body.get("visible", 1)),
        )
        if keep and (body.get("session") or body.get("playing") or body.get("watched")):
            self.app.archive.enqueue(video)
        return {"ok": True} if self.query.get("ack") == "1" else self.state(video)

    def add_video(self) -> dict:
        raw = str(self._body().get("url") or "")
        if not VIDEO_ID.fullmatch(raw) and not history.takeout_id(raw):
            raise BadRequest("YouTube の動画の URL を貼ってください")
        video = raw if VIDEO_ID.fullmatch(raw) else history.takeout_id(raw)
        self.store.touch_video(video)
        self.store.save_video(video)
        self.app.archive.enqueue(video)
        return {"id": video}

    def import_history(self) -> dict:
        body = self._body()
        result = history.import_entries(
            self.store, body.get("entries"), captions=body.get("captions") is True
        )
        if result.get("queued"):
            self.app.archive.wake.set()
        return result

    def sync(self, video: str) -> dict:
        body = self._body()
        if not self.store.keeps_history(self.store.video(video)):
            return {"accepted": False}
        accepted = history.snapshot(self.store, video, body)
        self.app.archive.enqueue(video)  # Also repair missing jobs on a retried snapshot.
        return {"accepted": accepted}

    def recognition(self, video: str) -> dict:
        rebuild = self.command == "POST" and self.engine.configure_recognition(video, self._body())
        if rebuild:
            self.app.archive.retry(video)
        found = self._video(video)
        settings = self.store.settings()
        return {
            **{
                k: found[k]
                for k in ("rev", "lang", "automatic_lang", "fixed_lang", "speaker_count", "live", "source")
            },
            "languages": list(ai.NAMES),
            "limit": speakers.LIMIT,
            "voices": settings["speakers"] == "on",
            "asr": settings["asr"] != "off",
            "rebuilding": rebuild,
        }

    def retry(self, video: str) -> dict:
        self._body()
        self._video(video)
        self.app.archive.retry(video)
        return {"ok": True}

    def miss(self, video: str) -> dict:
        body = self._body()
        pos = whole(body.get("pos"), -1)
        if not 0 <= pos < 1 << 48:
            raise BadRequest("再生位置が必要です")
        end = whole(body["end"]) if "end" in body else None
        return {"id": listening.mark(self.store, video, pos, end)}

    def muse_usage(self) -> dict:
        self._body()
        return allowance.check()

    def lesson(self) -> dict:
        data = listening.review_day(self.store, self._body().get("date"))
        for card in data["cards"]:
            card["offline"] = bool(card["video_id"] and self.store.media(card["video_id"]))
            timing.scene(self.store, card)
        return data if "date" in data else data | {"muse": muse.packet(data)}

    def explain_lesson(self) -> dict:
        body = self._body()
        video = body.get("video")
        if video is not None:
            if not isinstance(video, str) or not VIDEO_ID.fullmatch(video):
                raise BadRequest("動画 ID を確認してください")
            self._video(video)
        if not self.app.coach_lock.acquire(blocking=False):
            raise BadRequest("別の解説を作成中です。しばらくお待ちください")
        try:
            return {"prepared": coach.run(self.store, self.engine.ai, video, self.store.settings()["daily"])}
        finally:
            self.app.coach_lock.release()

    def update_translation(self, video: str):
        body = self._body()
        return translations.edit(self.store, video, body.get("target"), body.get("changes"))

    def explain_passage(self, video: str):
        body = self._body()
        if not self.app.coach_lock.acquire(blocking=False):
            raise BadRequest("別の解説を作成中です。しばらくお待ちください")
        try:
            return coach.for_passage(
                self.store,
                self.engine.ai,
                video,
                whole(body.get("start"), -1),
                whole(body.get("end"), -1),
                body.get("phrase", ""),
                body.get("context"),
            )
        finally:
            self.app.coach_lock.release()

    def grade_lesson(self) -> dict:
        due = muse.record_scores(self.store, self._body().get("answers"))
        return {"recorded": len(due), "due_at": due[0] if len(due) == 1 else None}

    def practice(self, video: str) -> dict:
        found = self._video(video)
        # The reader and the viewing log need the video header, not a new lesson.
        view = self.query.get("view")
        at = whole(self.query["at"]) if "at" in self.query else None
        cards = [] if view in {"read", "visits"} else listening.video_lesson(self.store, video, at)
        for card in cards:
            timing.scene(self.store, card)
        return {
            "video": found,
            "previous_captions": bool(
                self.store.row(
                    "SELECT 1 FROM caption_versions WHERE video_id=? AND lang=?",
                    video,
                    found["automatic_lang"],
                )
            ),
            "usage": video_usage.report(self.store, video) if view == "visits" else None,
            "offline": bool(self.store.media(video)),
            "cards": cards,
            "muse": muse.packet(muse.for_video(self.store, video, cards)) if cards else "",
            "caption_job": self.app.archive.describe(
                self.store.row("SELECT state,message FROM archive_jobs WHERE video_id=?", video), found
            ),
            "trouble": self.engine.reason(found),
            "blocked": bool(tab_restriction(found)) or self.engine.is_final(video),
            "has_captions": bool(self.store.row("SELECT 1 FROM units WHERE video_id=? LIMIT 1", video)),
            "visits": self.store.row("SELECT COUNT(*) AS n FROM watches WHERE video_id=?", video)["n"],
            "sessions": self.store.rows(
                "SELECT started_at,last_at,first_pos,last_pos,watched_ms FROM watches WHERE video_id=? "
                "ORDER BY started_at DESC,id DESC LIMIT ? OFFSET ?",
                video,
                50 if view == "visits" else 1 if view in {"read", "practice"} else -1,
                whole(self.query.get("offset")) if view == "visits" else 0,
            ),
        }

    def reader(self, video: str):
        found = self._video(video)
        return reader.window(
            self.store,
            found,
            self.engine.target(found),
            query=self.query.get("q", ""),
            at=whole(self.query.get("at")) if "at" in self.query else None,
            offset=whole(self.query.get("offset")) if "offset" in self.query else None,
            raw=self.query.get("mode") == "raw",
            whole_second=self.query.get("precision") == "second",
        )

    def clip(self, video: str) -> bytes:
        self._video(video)
        body = self._body()
        return playback.wav(self.store, video, whole(body.get("start")), whole(body.get("end")))

    def state(self, video: str) -> dict:
        """Status, and the subtitles only when they changed since revision `rev`."""
        found = self._video(video)
        target = self.engine.target(found)
        active = self.engine.meter.active
        answer = {
            "translating": bool(active and active[0] == video),
            "rev": found["rev"],
            "target": target,
            "video": {
                k: found[k]
                for k in (
                    "id",
                    "title",
                    "channel",
                    "duration",
                    "lang",
                    "live",
                    "source",
                    "fixed_lang",
                    "speaker_count",
                )
            },
            "status": self.engine.status.get(video, {}),
            "problem": (problem := self.engine.problem(video)),
            "problem_tab": tab_part(problem),
            "problem_retry": RETRY_NOTE in problem,
            "problem_final": bool(problem) and self.engine.is_final(video),
            "media": bool(self.store.media(video)),
        }
        if self.query.get("rev") != str(found["rev"]):
            # A large archive must not send the entire transcript on every refresh.
            start, end = 0, 1 << 60
            if "near" in self.query:
                near = min(1 << 48, whole(self.query["near"]))
                start, end = max(0, near - 90_000), near + 150_000
                answer["window"] = [start, end]
                # Also make the next utterance reachable from a long intro or silent break.
                # Keep the advertised window local so that a later seek still reloads it.
                later = self.store.row(
                    "SELECT start FROM units WHERE video_id=? AND start>=? ORDER BY start LIMIT 1",
                    video,
                    near,
                )
                if later and later["start"] >= end:
                    end = later["start"] + 30_000
                answer["total"] = self.store.row("SELECT count(*) AS n FROM units WHERE video_id=?", video)[
                    "n"
                ]
            cues = self.engine.player_cues(video, target, start, end)
            answer["cues"] = turns.annotate(self.store, video, timing.annotate(self.store, video, cues))
            answer["speakers"] = turns.names(self.store, video)
        return answer

    def speech_capture(self, video: str) -> dict:
        body = self._body()
        session, start = body.get("session"), body.get("start")
        if (
            self.headers.get("Origin") != EXTENSION
            or not isinstance(session, str)
            or not re.fullmatch(r"[a-f0-9-]{36}", session)
            or type(start) is not bool
        ):
            raise BadRequest("拡張メニューから音声取り込みを開始してください。")
        if start and not speech.registered():
            raise BadRequest("このPCで ytll openai-key を実行してください。")
        self.engine.api_capture(video, session, start)
        return {"ok": True}

    def hear(self, video: str) -> dict:
        try:
            start, rate = int(self.query["start"]), float(self.query.get("rate", "1"))
        except (KeyError, ValueError) as error:
            raise BadRequest("start と rate が必要です") from error
        if start < 0 or not 0.25 <= rate <= 4:
            raise BadRequest("start か rate が範囲外です")
        session = self.query.get("session", "") if self.headers.get("Origin") == EXTENSION else ""
        pcm = self._read(MAX_AUDIO)
        if not pcm or len(pcm) % SAMPLE_BYTES:
            raise BadRequest("音声データが空か、途中で切れています。")
        delivery = self.query.get("delivery", "")
        if delivery and not re.fullmatch(r"[a-f0-9-]{36}", delivery):
            raise BadRequest("音声の送信番号が不正です。")
        self.engine.hear(video, start, rate, pcm, session, delivery)
        return {"ok": True}

    def complete(self, video: str) -> dict:
        self._body()
        self.store.touch_video(video)
        found = self._video(video)
        if reason := self.engine.restricted(found):
            raise BadRequest(tab_notice(reason))
        if not found["source"] and (why := self.engine.reason(found)):
            raise BadRequest(why)  # it would start, then vanish without a word
        self.store.save_video(video)
        self.engine.want_all(video)
        return {"ok": True}

    def refresh(self, video: str) -> dict:
        self._body()
        self._video(video)
        self.engine.refresh(video)
        return {"ok": True}

    def remove(self, video: str) -> dict:
        """Forget a video and its history. Saved phrases stay."""
        self._body()
        self._video(video)
        self.engine.forget(video)
        return {"ok": True}

    def name_speaker(self, video: str) -> dict:
        body = self._body()
        self._video(video)
        return {
            "speakers": turns.rename(self.store, video, whole(body.get("id")), str(body.get("name") or ""))
        }

    def find_phrases(self, video: str) -> dict:
        self._body()
        return {"added": self.engine.find_phrases(video)}

    def text_file(self, video: str) -> dict:
        found, kind = self._video(video), self.query.get("format", "srt")
        lines = self.query.get("lines", "both")
        if kind not in TEXT_FORMATS or lines not in ("both", "source", "target"):
            raise BadRequest("その形式では書き出せません")
        cues = self.store.cues(video, self.engine.target(found))
        name = f"{safe_name(found['title'], video)}.{kind}"
        text = TEXT_FORMATS[kind](cues, lines)
        if self.command == "GET":
            return {"name": name, "text": text}
        body = self._body()
        folder = default_folder(self.store.settings()["subtitle_dir"])
        if body.get("folder", str(folder)) != str(folder):
            raise BadRequest("保存先が変わりました。保存画面を開き直してください。")
        path = save_subtitles(folder, name, text)
        return {"name": path.name, "path": str(path)}

    def drive_status(self) -> list:
        return drive.status(self.store)

    def export(self, video: str) -> dict:
        body, found = self._body(), self._video(video)
        if reason := self.engine.restricted(found):
            raise BadRequest(f"{RESTRICTIONS[reason][1]}なので、このアプリでは保存できません。")
        settings = self.store.settings()
        if (
            ("folder" in body and body["folder"] != str(default_folder(settings["video_dir"])))
            or ("drive" in body and body["drive"] != settings["video_drive"])
            or ("days" in body and body["days"] != settings["video_keep_days"])
        ):
            raise BadRequest("保存先が変わりました。保存画面を開き直してください。")
        quality = str(body.get("quality") or "720")
        if quality not in ("360", "480", "720", "1080"):
            raise BadRequest("その画質は選べません")
        section = None
        if body.get("end"):
            section = (whole(body.get("start")), whole(body.get("end")))
            if section[1] - section[0] < 1000:
                raise BadRequest("終わりは始まりより後にしてください")
        elif found["live"] == "is_live":
            raise BadRequest("配信が終わってから保存してください")
        options = {
            "burn": bool(body.get("burn")),
            "comments": bool(body.get("comments")),
            "quality": quality,
            "section": section,
        }
        return self.app.start_export(found, options)

    def export_list(self) -> list | dict:
        with self.app._jobs:
            jobs = [job.copy() for job in self.app.exports]
        full = []
        for vid, view in self.engine._watched():
            if view.everything:
                video = self.store.video(vid)
                if video:
                    full.append(
                        {
                            "mode": "full",
                            "state": "running",
                            "video_id": vid,
                            "title": video["title"],
                            "message": "最後まで字幕と訳を作っています",
                            "usage": video_usage.report(self.store, vid, view.job),
                        }
                    )
        jobs += full + self.app.archive.active()
        if self.query.get("view") == "usage":
            return {
                "jobs": jobs,
                "recent": video_usage.recent(self.store),
                "pending": self.engine.meter.pending(),
            }
        return jobs

    def cancel_export(self, job: str) -> dict:
        self.app.cancel_export(int(job), self._body().get("dismiss") is True)
        return {"ok": True}

    def cancel_captions(self, video: str) -> dict:
        body = self._body()
        if body.get("mode") == "full":
            self.engine.cancel_full(video)
        else:
            self.app.archive.cancel(video, dismiss=body.get("dismiss") is True)
        return {"ok": True}

    # ---- history, phrases, review ----------------------------------------------------

    def history(self) -> list:
        return self.store.history(self.query.get("q", ""), offset=whole(self.query.get("offset")))

    def library(self):
        items = self.store.history(
            self.query.get("q", ""),
            limit=min(200, max(1, whole(self.query.get("limit"), 30))),
            offset=whole(self.query.get("offset")),
            scope=self.query.get("scope", "all"),
            storage=self.query.get("storage", "all"),
            missed=self.query.get("missed") == "1",
            order=self.query.get("order", "recent"),
        )
        for item in items:
            if item["units"] or not item["job"]:
                continue
            if self.engine.restricted(self.store.video(item["id"])):
                item["job"] = "tab"
            elif self.engine.is_final(item["id"]):
                item["job"] = "final"
        return {
            "items": items,
            "total": items[0]["matches"] if items else 0,
            "summary": self.store.library_summary(),
            "history_skip": self.store.settings()["history_skip"],
        }

    def scenes(self) -> dict:
        body = self._body()
        page = search.scenes(self.store, str(body.get("query") or ""), whole(body.get("offset")))
        for result in page["scenes"]:
            timing.scene(self.store, result)
        return page

    def phrases(self) -> list | dict:
        if self.query.get("view") == "page":
            page = self.store.phrase_page(
                self.query.get("scope", ""), self.query.get("q", ""), whole(self.query.get("offset"))
            )
            for item in page["items"]:
                timing.scene(self.store, item)
            return page
        if self.query.get("view") == "marks" and self.query.get("video"):
            marks = self.store.rows(
                "SELECT start, text, learning, COALESCE(NULLIF(context,''),text) AS source "
                "FROM phrases WHERE video_id=?",
                self.query["video"],
            )
            if self.query.get("include") == "misses":
                pending = self.store.rows(
                    "SELECT m.pos FROM misses m LEFT JOIN resolved_misses r ON r.miss_id=m.id "
                    "WHERE m.video_id=? AND r.miss_id IS NULL",
                    self.query["video"],
                )
                return {"phrases": marks, "misses": [row["pos"] for row in pending]}
            return marks
        sql = "SELECT p.*, v.title FROM phrases p LEFT JOIN videos v ON v.id=p.video_id WHERE 1=1"
        args: list = []
        if self.query.get("video"):
            sql, args = sql + " AND p.video_id=?", [*args, self.query["video"]]
        if self.query.get("learning") in ("0", "1"):
            sql, args = sql + " AND p.learning=?", [*args, int(self.query["learning"])]
        if self.query.get("view") == "panel":
            offset = whole(self.query.get("offset"))
            count = self.store.row("SELECT count(*) AS n FROM (" + sql + ")", *args)["n"]
            size = 50
            items = self.store.rows(
                sql + " ORDER BY p.created_at DESC, p.id DESC LIMIT ? OFFSET ?", *args, size, offset
            )
            return {"count": count, "offset": offset, "size": size, "items": items}
        return self.store.rows(
            sql + " ORDER BY p.created_at DESC, p.id DESC LIMIT 200 OFFSET ?",
            *args,
            whole(self.query.get("offset")),
        )

    def add_phrase(self) -> dict:
        body = self._body()
        video = body.get("video_id")
        if video is not None and not (isinstance(video, str) and self.store.video(video)):
            raise BadRequest("その動画はまだ開いていません")
        made = self.engine.save_phrase(
            video, whole(body.get("start")), whole(body.get("end")), str(body.get("text") or ""),
            str(body.get("tr") or ""), str(body.get("context") or ""), str(body.get("note") or ""),
        )  # fmt: skip
        return {"id": made, "new": made is not None}

    def edit_phrase(self, phrase: str) -> dict:
        body = self._body()
        if not self.store.row("SELECT id FROM phrases WHERE id=?", int(phrase)):
            raise BadRequest("そのフレーズはありません")
        if body.get("delete"):
            self.store.run("DELETE FROM phrases WHERE id=?", int(phrase))
            return {"ok": True}
        for name in ("text", "tr", "note"):
            if isinstance(body.get(name), str):
                self.store.run(
                    f"UPDATE phrases SET {name}=? WHERE id=?", body[name].strip()[:500], int(phrase)
                )
        if "learning" in body:
            on = int(bool(body["learning"]))
            self.store.run(
                "UPDATE phrases SET learning=?, due_at=MAX(due_at, ?) WHERE id=?", on, now(), int(phrase)
            )
        return {"ok": True}

    def preview_phrases(self) -> dict:
        rows = hermes.pick(self.store, self._body().get("ids"))
        settings = self.store.settings()
        return {
            "message": hermes.message(rows),
            "count": len(rows),
            "hermes_to": settings["hermes_to"],
            "hermes_host": settings["hermes_host"],
        }

    def send_phrases(self) -> dict:
        request = self._body()
        rows = hermes.pick(self.store, request.get("ids"))
        settings = self.store.settings()
        if any(key in request and request[key] != settings[key] for key in ("hermes_host", "hermes_to")):
            raise BadRequest("送信先が変更されました。もう一度確認してください。")
        if "message" in request and request["message"] != hermes.message(rows):
            raise BadRequest("フレーズが変更されました。送信内容を確認し直してください。")
        return {"sent": hermes.send(rows, settings["hermes_to"], settings["hermes_host"])}

    def connections(self) -> dict:
        """What can be connected from this machine, for the settings page."""
        try:
            git = notes.state(self.store)
        except ValueError as error:
            git = {"ready": False, "error": user_message(error, "Git の確認")}
        if self.app.notes.error:
            git["error"] = self.app.notes.error
        return {
            "git": git,
            "hermes": bool(self.store.settings()["hermes_host"]) or hermes.installed(),
            "models": models.OPTIONS,
            "local_installed": localmt.installed(),
        }

    def translator_status(self) -> dict:
        return self.app.preflight.status(self._body())

    def plan_services(self) -> dict:
        settings = self.store.settings()
        fields = ("ai", "native", "learning", *models.FIELDS)
        return {"translation": {name: settings[name] for name in fields}, "installed": usage.installed()}

    def speech_usage(self) -> dict:
        return {**speech_usage.usage(self.store), "registered": speech.registered()}

    def plan_usage(self) -> dict:
        return usage.read(self._body().get("provider"))

    def test_translation(self) -> dict:
        return self.app.preflight.apply(self._body())

    def install_local_model(self) -> dict:
        self._body()
        try:
            localmt.install()
        except OSError as error:
            raise ValueError(
                "英日モデルを取得できませんでした。接続と空き容量を確認してください。"
            ) from error
        return {"installed": localmt.installed()}

    def choose_folder(self) -> dict:
        body = self._body()
        for key, title in [("subtitle_dir", "字幕の保存先"), ("video_dir", "動画の保存先")]:
            if key in body:
                return {"folder": picker.choose(body[key], title)}
        return {"folder": picker.choose(body.get("git_dir", ""))}

    def inspect_folder(self) -> dict:
        return notes.inspect_folder(self._body())

    def record_notes(self) -> dict:
        done = notes.sync(self.store, self._body())
        self.app.notes.error = ""
        return done

    def due(self) -> dict:
        count = self.store.row("SELECT COUNT(*) AS n FROM phrases WHERE learning=1 AND due_at<=?", now())
        after = self.store.row("SELECT MIN(due_at) AS at FROM phrases WHERE learning=1 AND due_at>?", now())
        return {"count": count["n"], "next_at": after["at"], "cards": review.due(self.store)}

    def answer(self, phrase: str) -> dict:
        return review.answer(self.store, int(phrase), whole(self._body().get("grade"), -1))

    def save_settings(self) -> dict:
        body = self._body()
        if body.get("capture_provider") == "openai" and not speech.registered():
            raise BadRequest("このPCで ytll openai-key を実行してから選んでください。")
        settings = self.store.update_settings(body)
        if "video_drive" in body or "video_keep_days" in body:
            self.app.drive.wake.set()
        self.app.archive.wake.set()
        self.engine.wake()
        return settings


def whole(value, default: int = 0) -> int:
    """A non-negative whole number from JSON or a query string."""
    if value in (None, ""):
        return default
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError) as error:
        raise BadRequest("数値が必要です") from error


V = rf"/api/videos/(?P<video>{VIDEO_ID.pattern})"
ROUTES = tuple(
    (method, re.compile(pattern), route)
    for method, pattern, route in (
        ("GET", r"/api/health", Handler.health),
        ("GET", r"/api/ping", Handler.ping),
        ("GET", V, Handler.state),
        ("GET", r"/api/library", Handler.library),
        ("POST", r"/api/library", Handler.add_video),
        ("POST", r"/api/history/import", Handler.import_history),
        ("POST", V + "/watch", Handler.watch),
        ("POST", V + "/sync", Handler.sync),
        ("POST", V + "/miss", Handler.miss),
        ("GET", V + "/practice", Handler.practice),
        ("GET", V + "/reader", Handler.reader),
        ("POST", V + "/translation", Handler.update_translation),
        ("POST", V + "/explain", Handler.explain_passage),
        ("POST", V + "/clip", Handler.clip),
        ("POST", r"/api/lesson", Handler.lesson),
        ("POST", r"/api/lesson/grade", Handler.grade_lesson),
        ("POST", r"/api/muse/usage", Handler.muse_usage),
        ("POST", r"/api/lesson/explain", Handler.explain_lesson),
        ("POST", V + "/audio", Handler.hear),
        ("POST", V + "/speech", Handler.speech_capture),
        ("POST", V + "/complete", Handler.complete),
        ("POST", V + "/refresh", Handler.refresh),
        ("POST", V + "/remove", Handler.remove),
        ("POST", V + "/speakers", Handler.name_speaker),
        ("POST", V + "/phrases", Handler.find_phrases),
        ("GET", V + "/text", Handler.text_file),
        ("POST", V + "/text", Handler.text_file),
        ("GET", r"/api/exports/drive", Handler.drive_status),
        ("POST", r"/api/exports/choose", Handler.choose_folder),
        ("POST", V + "/export", Handler.export),
        ("GET", V + "/recognition", Handler.recognition),
        ("POST", V + "/recognition", Handler.recognition),
        ("POST", V + "/retry", Handler.retry),
        ("POST", V + "/cancel", Handler.cancel_captions),
        ("POST", r"/api/exports/(?P<job>\d{1,12})/cancel", Handler.cancel_export),
        ("GET", r"/api/exports", Handler.export_list),
        ("GET", r"/api/history", Handler.history),
        ("POST", r"/api/scenes", Handler.scenes),
        ("GET", r"/api/phrases", Handler.phrases),
        ("POST", r"/api/phrases", Handler.add_phrase),
        ("POST", r"/api/phrases/(?P<phrase>\d{1,12})", Handler.edit_phrase),
        ("GET", r"/api/review", Handler.due),
        ("POST", r"/api/review/(?P<phrase>\d{1,12})", Handler.answer),
        ("POST", r"/api/settings", Handler.save_settings),
        ("POST", r"/api/translation/status", Handler.translator_status),
        ("POST", r"/api/translation/test", Handler.test_translation),
        ("POST", r"/api/models/local", Handler.install_local_model),
        ("GET", r"/api/connections", Handler.connections),
        ("GET", r"/api/usage", Handler.plan_services),
        ("GET", r"/api/usage/speech", Handler.speech_usage),
        ("POST", r"/api/usage", Handler.plan_usage),
        ("POST", r"/api/git/inspect", Handler.inspect_folder),
        ("POST", r"/api/git/choose", Handler.choose_folder),
        ("POST", r"/api/git/sync", Handler.record_notes),
        ("POST", r"/api/hermes/preview", Handler.preview_phrases),
        ("POST", r"/api/hermes/send", Handler.send_phrases),
    )
)


def serve(port: int = PORT) -> None:
    store = Store()
    engine = Engine(store)
    server = Server(App(store, engine), port)
    engine.start()
    server.app.archive.start()
    server.app.notes.start()
    server.app.drive.thread.start()
    keeper = textindex.Keeper(store)
    keeper.start()
    threading.Thread(target=warm_youtube, daemon=True, name="yt-dlp").start()
    print(f"yt-lang-learn: http://{HOST}:{port}/  (データ: {Path(store.path).parent})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.stop.set()
        server.app.archive.wake.set()
        keeper.close()
        server.app.notes.close()
        server.app.drive.close()
        engine.close()
        server.app.archive.thread.join(timeout=8)
