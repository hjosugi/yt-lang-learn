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

from . import __version__, review
from .ai import AIError
from .db import Store, now
from .engine import Engine
from .export import TEXT_FORMATS, default_folder, make_video, safe_name
from .youtube import VIDEO_ID, YouTubeError

HOST, PORT = "127.0.0.1", 4820
EXTENSION = "chrome-extension://elkcooikkihlebjenpklclfkbahikdkh"  # fixed by "key" in extension/manifest.json
MAX_JSON = 256 * 1024
MAX_AUDIO = 16000 * 2 * 40  # 40 seconds
PAGES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src https://i.ytimg.com data:; frame-src https://www.youtube-nocookie.com; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


class BadRequest(ValueError):
    pass


class App:
    def __init__(self, store: Store, engine: Engine) -> None:
        self.store, self.engine = store, engine
        self.exports: list[dict] = []
        self._export_lock = threading.Lock()  # one at a time: they are heavy on disk and network
        self._ids = 0

    def start_export(self, video: dict, options: dict) -> dict:
        self._ids += 1
        job = {"id": self._ids, "video_id": video["id"], "title": video["title"], "state": "waiting",
               "message": "順番を待っています", "path": "", "at": now()}  # fmt: skip
        self.exports.insert(0, job)
        del self.exports[30:]

        def work() -> None:
            with self._export_lock:
                job["state"] = "running"
                try:
                    cues = self.store.cues(video["id"], self.engine.target(video))
                    path = make_video(
                        video, cues, default_folder(), say=lambda m: job.update(message=m), **options
                    )
                    job.update(state="done", message="できました", path=str(path))
                except Exception as error:
                    job.update(state="failed", message=str(error))

        threading.Thread(target=work, daemon=True).start()
        return job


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
                body = resources.files(__package__).joinpath("web", name).read_bytes()
                return self._send(HTTPStatus.OK, body, kind)
            if self.headers.get("Origin") not in {None, EXTENSION, *own} or not self.headers.get("X-YTLL"):
                return self._refuse()
            for wanted, pattern, route in ROUTES:
                found = pattern.fullmatch(url.path)
                if found and wanted == method:
                    return self._json(route(self, **found.groupdict()))
            self._fail(HTTPStatus.NOT_FOUND, "そのような操作はありません")
        except (BadRequest, YouTubeError, AIError, ValueError) as error:
            self._fail(HTTPStatus.BAD_REQUEST, str(error))
        except (BrokenPipeError, ConnectionError):
            self.close_connection = True
        except Exception as error:
            self._fail(HTTPStatus.INTERNAL_SERVER_ERROR, f"予期しないエラー: {error}")

    def _refuse(self) -> None:
        self._fail(HTTPStatus.FORBIDDEN, "forbidden")

    def _fail(self, status: int, message: str) -> None:
        self.close_connection = True  # the request body may not have been read
        self._send(status, json.dumps({"error": message}, ensure_ascii=False).encode(), "application/json")

    def _json(self, value) -> None:
        self._send(HTTPStatus.OK, json.dumps(value, ensure_ascii=False).encode(), "application/json")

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
        return self.rfile.read(length)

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

    def ping(self) -> dict:
        settings = self.store.settings()
        return {
            "app": "ytll",
            "version": __version__,
            "settings": settings,
            "ai": self.engine.ai.candidates(settings["ai"]),
        }

    def watch(self, video: str) -> dict:
        body = self._body()
        self.engine.report(
            video,
            whole(body.get("pos")),
            min(whole(body.get("watched")), 60_000),
            str(body.get("title") or "")[:300],
            str(body.get("channel") or "")[:200],
            whole(body.get("duration")),
            bool(body.get("playing")),
        )
        return self.state(video)

    def state(self, video: str) -> dict:
        """Status, and the subtitles only when they changed since revision `rev`."""
        found = self._video(video)
        target = self.engine.target(found)
        answer = {
            "rev": found["rev"],
            "target": target,
            "video": {k: found[k] for k in ("id", "title", "channel", "duration", "lang", "live", "source")},
            "status": self.engine.status.get(video, {}),
        }
        if self.query.get("rev") != str(found["rev"]):
            answer["cues"] = self.store.cues(video, target)
        return answer

    def hear(self, video: str) -> dict:
        try:
            start, rate = int(self.query["start"]), float(self.query.get("rate", "1"))
        except (KeyError, ValueError) as error:
            raise BadRequest("start と rate が必要です") from error
        if start < 0 or not 0.25 <= rate <= 4:
            raise BadRequest("start か rate が範囲外です")
        self.engine.hear(video, start, rate, self._read(MAX_AUDIO))
        return {"ok": True}

    def complete(self, video: str) -> dict:
        self._body()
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
        self.store.run("DELETE FROM videos WHERE id=?", video)
        return {"ok": True}

    def find_phrases(self, video: str) -> dict:
        self._body()
        return {"added": self.engine.find_phrases(video)}

    def text_file(self, video: str) -> dict:
        found, kind = self._video(video), self.query.get("format", "srt")
        lines = self.query.get("lines", "both")
        if kind not in TEXT_FORMATS or lines not in ("both", "source", "target"):
            raise BadRequest("その形式では書き出せません")
        text = TEXT_FORMATS[kind](self.store.cues(video, self.engine.target(found)), lines)
        return {"name": f"{safe_name(found['title'], video)}.{kind}", "text": text}

    def export(self, video: str) -> dict:
        body, found = self._body(), self._video(video)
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

    def export_list(self) -> list:
        return self.app.exports

    # ---- history, phrases, review ----------------------------------------------------

    def history(self) -> list:
        return self.store.history(self.query.get("q", ""), offset=whole(self.query.get("offset")))

    def phrases(self) -> list:
        sql = "SELECT p.*, v.title FROM phrases p LEFT JOIN videos v ON v.id=p.video_id WHERE 1=1"
        args: list = []
        if self.query.get("video"):
            sql, args = sql + " AND p.video_id=?", [*args, self.query["video"]]
        if self.query.get("learning") in ("0", "1"):
            sql, args = sql + " AND p.learning=?", [*args, int(self.query["learning"])]
        return self.store.rows(sql + " ORDER BY p.created_at DESC, p.id DESC LIMIT 1000", *args)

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

    def due(self) -> dict:
        count = self.store.row("SELECT COUNT(*) AS n FROM phrases WHERE learning=1 AND due_at<=?", now())
        after = self.store.row("SELECT MIN(due_at) AS at FROM phrases WHERE learning=1 AND due_at>?", now())
        return {"count": count["n"], "next_at": after["at"], "cards": review.due(self.store)}

    def answer(self, phrase: str) -> dict:
        return review.answer(self.store, int(phrase), whole(self._body().get("grade"), -1))

    def save_settings(self) -> dict:
        return self.store.update_settings(self._body())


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
        ("GET", r"/api/ping", Handler.ping),
        ("GET", V, Handler.state),
        ("POST", V + "/watch", Handler.watch),
        ("POST", V + "/audio", Handler.hear),
        ("POST", V + "/complete", Handler.complete),
        ("POST", V + "/refresh", Handler.refresh),
        ("POST", V + "/remove", Handler.remove),
        ("POST", V + "/phrases", Handler.find_phrases),
        ("GET", V + "/text", Handler.text_file),
        ("POST", V + "/export", Handler.export),
        ("GET", r"/api/exports", Handler.export_list),
        ("GET", r"/api/history", Handler.history),
        ("GET", r"/api/phrases", Handler.phrases),
        ("POST", r"/api/phrases", Handler.add_phrase),
        ("POST", r"/api/phrases/(?P<phrase>\d{1,12})", Handler.edit_phrase),
        ("GET", r"/api/review", Handler.due),
        ("POST", r"/api/review/(?P<phrase>\d{1,12})", Handler.answer),
        ("POST", r"/api/settings", Handler.save_settings),
    )
)


def serve(port: int = PORT) -> None:
    store = Store()
    engine = Engine(store)
    server = Server(App(store, engine), port)
    engine.start()
    print(f"yt-lang-learn: http://{HOST}:{port}/  (データ: {Path(store.path).parent})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        engine.close()
