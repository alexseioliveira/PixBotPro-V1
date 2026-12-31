import logging
from datetime import timedelta

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import WorkerHeartbeat, utcnow
from app.routes import admin, auth, checkout, panel, webhooks
from app.web import BASE, LoginRequired, go, page, same_origin

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)  # o log do httpx mostraria URLs com o token do bot

app = FastAPI(title="PixBot Pro", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")
for module in (auth, panel, admin, checkout, webhooks):
    app.include_router(module.router)

CSP = "default-src 'self'; img-src 'self' data: https:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.method not in ("GET", "HEAD") and not request.url.path.startswith("/webhooks/") and not same_origin(request):
        return PlainTextResponse("Origem do formulário não reconhecida. Recarregue a página.", 403)
    r = await call_next(request)
    r.headers["Content-Security-Policy"] = CSP
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "same-origin"
    if not request.url.path.startswith("/static/"):
        r.headers["Cache-Control"] = "no-store"
    return r


@app.exception_handler(LoginRequired)
def _login(_: Request, exc: LoginRequired):
    return go(exc.to)


@app.exception_handler(HTTPException)
def _http_error(request: Request, exc: HTTPException):
    text = "Página não encontrada." if exc.status_code == 404 else str(exc.detail)
    return page(request, "error.html", exc.status_code, message=text)


@app.get("/saude")
def health(db: Session = Depends(get_db)):
    """Para o monitor externo: 200 só se banco e worker estão vivos."""
    beat = db.get(WorkerHeartbeat, 1)
    ok = bool(beat and beat.at > utcnow() - timedelta(minutes=6))
    return JSONResponse({"banco": "ok", "worker": "ok" if ok else "parado"}, 200 if ok else 503)
