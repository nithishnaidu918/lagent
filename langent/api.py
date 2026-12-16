import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .store import Store
from .service import Service

STATIC = Path(__file__).parent / "static"


class Profile(BaseModel):
    profile: UUID


class Request(Profile):
    request_id: UUID
    text: str = Field(min_length=1, max_length=6000)
    allow_cloud: bool = False
    client_seq: int | None = Field(default=None, ge=1, le=9007199254740991)


class Stop(Profile):
    revision: int = Field(ge=0)


def create_app(db_path=None, gateway=None, action_delay=None):
    @asynccontextmanager
    async def lifespan(app):
        path = Path(db_path or os.getenv("LANGENT_DB", "data/langent.sqlite3"))
        path.parent.mkdir(parents=True, exist_ok=True)
        store = Store(path)
        store.recover()
        service = Service(store, gateway, action_delay if action_delay is not None
                          else float(os.getenv("LANGENT_ACTION_DELAY", "2.5")))
        app.state.store, app.state.service = store, service

        async def scheduler():
            while True:
                store.due()
                await asyncio.sleep(1)

        ticker = asyncio.create_task(scheduler())
        try:
            yield
        finally:
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)
            await service.shutdown()

    app = FastAPI(title="Langent", version="1.0.0", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/")
    async def home():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/config")
    async def config():
        gateway = app.state.service.gateway
        return {"simulation": gateway.demo, "cloud_configured": gateway.cloud_configured,
                "local_model": getattr(gateway, "local_model", "test adapter"),
                "cloud_model": getattr(gateway, "cloud_model", "test adapter"),
                "timezone": "Asia/Kolkata"}

    @app.post("/api/conversations")
    async def create(body: Profile):
        return {"conversation": app.state.store.create(str(body.profile))}

    @app.get("/api/conversations/{cid}")
    async def state(cid: UUID, profile: UUID):
        try:
            return app.state.store.state(str(cid), str(profile))
        except KeyError:
            raise HTTPException(404, "Conversation not found")

    @app.post("/api/conversations/{cid}/messages", status_code=202)
    async def message(cid: UUID, body: Request):
        if not body.text.strip():
            raise HTTPException(422, "Message cannot be blank")
        try:
            turn, fresh = app.state.service.submit(str(cid), str(body.profile), str(body.request_id),
                                                   body.text.strip(), body.allow_cloud, body.client_seq)
            return {"turn": turn, "replayed": not fresh}
        except KeyError:
            raise HTTPException(404, "Conversation not found")
        except ValueError as exc:
            raise HTTPException(409, str(exc))

    @app.post("/api/conversations/{cid}/stop")
    async def stop(cid: UUID, body: Stop):
        try:
            return {"stopped": app.state.service.stop(str(cid), str(body.profile), body.revision)}
        except KeyError:
            raise HTTPException(404, "Conversation not found")

    return app


app = create_app()
