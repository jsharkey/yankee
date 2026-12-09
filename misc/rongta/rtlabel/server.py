"""Web UI / JSON API (Starlette + uvicorn)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Optional

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, models
from .symbols import catalog as symbol_catalog
from . import protocol as P
from .printer import Printer, PrinterError
from .bulk import join_rasters, render_list, split_entries
from .render import font_choices, png_b64, printable_mm, render_label
from .tape import layout as tape_layout
from .transport import TransportError, make_transport, scan

log = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"


class Hub:
    """Holds the single active printer connection."""

    def __init__(self) -> None:
        self.printer: Optional[Printer] = None
        self.lock = asyncio.Lock()      # one job / connection change at a time
        self.last_target: dict = {}
        self.model_id: str = "auto"
        self.job: dict = {"running": False}   # progress of the current / last print run
        self.stop_requested = False

    @property
    def model(self) -> models.Model:
        if self.printer and self.printer.connected:
            return self.printer.model
        return models.get(self.model_id) if self.model_id != "auto" else models.DEFAULT

    def apply_limits(self, spec: dict) -> dict:
        spec = dict(spec)
        spec.setdefault("min_length_mm", self.model.min_length_mm)
        spec.setdefault("max_length_mm", self.model.max_length_mm)
        return spec

    @property
    def head_dots(self) -> int:
        return self.printer.head_dots if self.printer and self.printer.connected else self.model.head_dots

    def require(self) -> Printer:
        if not self.printer or not self.printer.connected:
            raise PrinterError("printer is not connected")
        return self.printer


hub = Hub()


def ok(**kw) -> JSONResponse:
    return JSONResponse({"ok": True, **kw})


def fail(msg: str, status: int = 400) -> JSONResponse:
    return JSONResponse({"ok": False, "error": msg}, status_code=status)


async def body(request: Request) -> dict:
    try:
        return await request.json()
    except (json.JSONDecodeError, ValueError):
        return {}


def api(fn):
    async def wrapper(request: Request):
        try:
            return await fn(request)
        except (PrinterError, TransportError, ValueError) as e:
            return fail(str(e))
        except Exception as e:  # pragma: no cover - surfaced to the UI
            log.exception("API error")
            return fail(f"{type(e).__name__}: {e}", 500)
    return wrapper


# --- routes ----------------------------------------------------------------------

INSTALL_PATH = str(Path(__file__).resolve().parent)
NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}


class FreshStatic(StaticFiles):
    """Static files that the browser always revalidates (avoids a stale UI after upgrades)."""

    def file_response(self, *args, **kwargs):
        resp = super().file_response(*args, **kwargs)
        resp.headers.update(NO_CACHE)
        return resp


async def index(_request: Request):
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    html = html.replace("{{VERSION}}", __version__).replace("{{INSTALL_PATH}}", INSTALL_PATH)
    return HTMLResponse(html, headers=NO_CACHE)


@api
async def get_version(_request: Request):
    return ok(version=__version__, path=INSTALL_PATH)


@api
async def get_symbols(_request: Request):
    return ok(**symbol_catalog())


@api
async def get_state(_request: Request):
    p = hub.printer
    state = p.state() if p else {"connected": False}
    state["last_target"] = hub.last_target
    state["job"] = hub.job
    return ok(state=state)


@api
async def get_models(_request: Request):
    return ok(models=[m.to_dict() for m in models.MODELS.values()], selected=hub.model_id)


@api
async def get_fonts(_request: Request):
    return ok(fonts=font_choices())


@api
async def post_scan(request: Request):
    timeout = float((await body(request)).get("timeout", 6))
    return ok(devices=await scan(timeout))


@api
async def post_connect(request: Request):
    b = await body(request)
    kind, address = b.get("transport", "rfcomm"), (b.get("address") or "").strip()
    if not address:
        raise ValueError("address is required")
    async with hub.lock:
        if hub.printer:
            await hub.printer.disconnect()
        hub.model_id = (b.get("model") or "auto")
        printer = Printer(make_transport(kind, address, int(b.get("channel") or 1)),
                          model=None if hub.model_id == "auto" else hub.model_id,
                          max_frame=int(b["max_frame"]) if b.get("max_frame") else None)
        hub.printer = printer
        hub.last_target = {"transport": kind, "address": address, "channel": b.get("channel") or 1,
                           "model": hub.model_id}
        state = await printer.connect(timeout=float(b.get("timeout", 6)))
        try:
            await printer.get_cutting()
            state = printer.state()
        except PrinterError:
            pass
    return ok(state=state)


@api
async def post_disconnect(_request: Request):
    async with hub.lock:
        if hub.printer:
            await hub.printer.disconnect()
    return ok()


@api
async def post_refresh(_request: Request):
    return ok(state=await hub.require().refresh())


def render_request(b: dict, head_dots: int):
    """Render the label(s) a preview/print request describes.

    Returns (renders, entries): one render for a single label, or one per entry when the
    request has ``list: {text, lines, split, same_length}``."""
    spec = hub.apply_limits(b.get("label", {}))
    lst = b.get("list")
    if lst:
        entries = split_entries(lst.get("text", ""), int(lst.get("lines") or 2), lst.get("split") or "lines")
        if not entries:
            raise ValueError("The list is empty: type one entry per line.")
        return render_list(spec, entries, head_dots, bool(lst.get("same_length", True))), entries
    return [render_label(spec, head_dots)], None


def parse_density(density):
    if isinstance(density, str) and density in P.DENSITY_PRESETS:
        return P.DENSITY_PRESETS[density]
    if isinstance(density, (int, float)):
        return (8, int(density))
    return None


@api
async def post_preview(request: Request):
    b = await body(request)
    spec = hub.apply_limits(b.get("label", {}))
    renders, entries = render_request(b, hub.head_dots)
    r = renders[0]
    p = hub.printer if hub.printer and hub.printer.connected else None
    cutting = b.get("cutting")
    if cutting is None:
        cutting = bool(p.info.get("cutting")) if p else False
    joined = bool(entries is not None and (b.get("list") or {}).get("join"))
    tape = tape_layout([x.length_mm for x in renders], int(b.get("copies", 1) or 1), b.get("margin", "medium"),
                       bool(cutting), cut_chain=bool(b.get("cut_chain", True)), joined=joined)
    items = [{"text": e, "design": png_b64(x.design), "printed": png_b64(x.printed), "length_mm": x.length_mm,
              "warnings": x.warnings} for e, x in zip(entries or [None], renders)]
    warnings = list(dict.fromkeys(w for x in renders for w in x.warnings))
    if joined and tape.total_mm - 24 > hub.model.max_length_mm:
        warnings.append(f"the strip is about {tape.total_mm - 24:.0f} mm long; the app never sends more than "
                        f"{hub.model.max_length_mm:.0f} mm in one job, so very long strips are untested")
    return ok(design=png_b64(r.design), raster=png_b64(r.raster), length_mm=r.length_mm,
              tape_px=r.tape_px, band=r.band, raster_size=[r.width, r.height],
              printable_mm=printable_mm(spec.get("tape_mm", 12)), warnings=warnings,
              model=hub.model.to_dict(), tape=tape.to_dict(), items=items, is_list=entries is not None)


@api
async def post_print(request: Request):
    b = await body(request)
    printer = hub.require()
    if hub.job.get("running"):
        raise ValueError("A print is already running.")
    renders, entries = render_request(b, printer.head_dots)
    copies = max(1, int(b.get("copies", 1) or 1))
    texts = entries or [None]
    rasters = [(x.raster_bytes(), x.width, x.height) for x in renders]
    if entries is not None and b["list"].get("join"):
        rasters, copies, texts = [join_rasters(renders, copies)], 1, [f"{len(renders)} labels as one strip"]
    hub.stop_requested = False
    hub.job = {"running": True, "waiting": False, "current": 0, "done": 0, "total": len(rasters) * copies, "text": None, "error": None,
               "started": time.time()}

    def progress(n: int, total: int, index: int) -> None:
        hub.job.update(done=n - 1, current=n, total=total, text=texts[index])

    # Wait up to 10 minutes per label: with Cutting on, the printer waits for you to cut.
    timeout = 600.0

    def waiting(on: bool) -> None:
        hub.job["waiting"] = on
    try:
        async with hub.lock:
            result = await printer.print_rasters(rasters,
                                                 copies=copies, density=parse_density(b.get("density")),
                                                 feed_dots=int(float(b.get("feed_mm", 0)) * 8), timeout=timeout,
                                                 progress=progress, stop=lambda: hub.stop_requested,
                                                 waiting=waiting)
        hub.job.update(running=False, waiting=False, done=result["labels"], current=None,
                       stopped=result["stopped"])
    except Exception as e:
        hub.job.update(running=False, waiting=False, error=str(e), current=None)
        raise
    warnings = list(dict.fromkeys(w for x in renders for w in x.warnings))
    return ok(result=result, warnings=warnings)


@api
async def post_stop(_request: Request):
    """Stop a running print after the current label."""
    hub.stop_requested = True
    return ok(job=hub.job)


@api
async def get_job(_request: Request):
    return ok(job=hub.job)


@api
async def post_feed(request: Request):
    b = await body(request)
    await hub.require().feed(int(float(b.get("mm", 5)) * 8), int(b.get("direction", 1)))
    return ok()


@api
async def post_density(request: Request):
    b = await body(request)
    value = b.get("value")
    await hub.require().set_density(int(b.get("level", 8)), None if value is None else int(value))
    return ok()


@api
async def get_settings(_request: Request):
    return ok(settings=await hub.require().read_settings())


@api
async def post_cutting(request: Request):
    b = await body(request)
    res = await hub.require().set_cutting(bool(b.get("enabled")))
    if not res["accepted"]:
        return fail("The printer refused. Check the printer's own Label margin setting: "
                    "cutting does not work with Chain margins.")
    return ok(**res)


@api
async def post_raw(request: Request):
    """Send an arbitrary command — handy for exploring the firmware."""
    b = await body(request)
    data = bytes.fromhex((b.get("hex") or "").replace(" ", ""))
    frame = await hub.require().raw(int(str(b.get("group", 1)), 0), int(str(b.get("sub", 0)), 0), data,
                                    float(b.get("wait", 2)))
    return ok(reply=frame.describe() if frame else None)


@api
async def get_log(request: Request):
    since = float(request.query_params.get("since", 0))
    entries = [e for e in (hub.printer.log if hub.printer else []) if e["t"] > since]
    return ok(log=entries[-300:])


async def events(_request: Request):
    """Server-sent events: frame log entries as they happen."""
    async def stream():
        p = hub.printer
        if not p:
            yield "event: idle\ndata: {}\n\n"
            return
        q = p.subscribe()
        try:
            while True:
                try:
                    entry = await asyncio.wait_for(q.get(), 15)
                    yield f"data: {json.dumps(entry)}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            p.unsubscribe(q)
    return StreamingResponse(stream(), media_type="text/event-stream")


def create_app() -> Starlette:
    routes = [
        Route("/", index),
        Route("/api/state", get_state),
        Route("/api/version", get_version),
        Route("/api/symbols", get_symbols),
        Route("/api/fonts", get_fonts),
        Route("/api/models", get_models),
        Route("/api/scan", post_scan, methods=["POST"]),
        Route("/api/connect", post_connect, methods=["POST"]),
        Route("/api/disconnect", post_disconnect, methods=["POST"]),
        Route("/api/refresh", post_refresh, methods=["POST"]),
        Route("/api/preview", post_preview, methods=["POST"]),
        Route("/api/print", post_print, methods=["POST"]),
        Route("/api/print/stop", post_stop, methods=["POST"]),
        Route("/api/job", get_job),
        Route("/api/feed", post_feed, methods=["POST"]),
        Route("/api/density", post_density, methods=["POST"]),
        Route("/api/raw", post_raw, methods=["POST"]),
        Route("/api/settings", get_settings),
        Route("/api/cutting", post_cutting, methods=["POST"]),
        Route("/api/log", get_log),
        Route("/api/events", events),
        Mount("/static", FreshStatic(directory=STATIC), name="static"),
    ]
    return Starlette(routes=routes)


app = create_app()


def run(host: str = "127.0.0.1", port: int = 8095) -> None:
    import uvicorn
    print(f"rtlabel {__version__} running from {INSTALL_PATH}")
    uvicorn.run(app, host=host, port=port, log_level="info")
