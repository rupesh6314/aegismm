from __future__ import annotations

from contextlib import asynccontextmanager
import hmac
import json
import os
from typing import Any, AsyncIterator, Dict, Optional

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware

from .engine import QuantSimulationEngine
from .models import ChaosConfig, MarketShockRequest, PolicyFeedback
from .postmortem import PostMortemAnalyst

engine = QuantSimulationEngine()
analyst = PostMortemAnalyst()


def _extract_bearer_or_header_token(
    x_token: Optional[str],
    auth_header: Optional[str],
    query_token: Optional[str] = None,
) -> str:
    if x_token and x_token.strip():
        return x_token.strip()
    if auth_header and auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    if query_token and query_token.strip():
        return query_token.strip()
    return ""


def _is_valid_admin_token(provided: str) -> bool:
    expected = os.getenv("AEGIS_ADMIN_TOKEN", "").strip()
    if not expected:
        # Fail closed when AEGIS_ADMIN_TOKEN is not configured
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def require_admin_auth(request: Request) -> None:
    provided = _extract_bearer_or_header_token(
        request.headers.get("x-aegis-admin-token"),
        request.headers.get("authorization"),
    )
    if not _is_valid_admin_token(provided):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: valid AEGIS_ADMIN_TOKEN required (fail-closed).",
        )


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    print(f"[QuantCore] ConfigHash sha256={engine.config.config_hash}", flush=True)
    await engine.start()
    try:
        yield
    finally:
        await engine.stop()


app = FastAPI(title="Yubi Quant Engine", version="1.0.0", lifespan=lifespan)

_allowed_origins = [
    o.strip()
    for o in os.getenv("AEGIS_ALLOWED_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if o.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization", "x-aegis-admin-token"],
)


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "config_hash": engine.config.config_hash,
        "strategy_profile": engine.strategy_profile,
        "seq": engine.seq,
        "halted": engine.policy.halted,
        "redis_connected": engine.redis_bridge.connected,
        "stream_backlog": engine.redis_bridge.last_stream_len,
        "chaos": engine.chaos.config.model_dump(),
        "queue_depth": engine.chaos.queue_depth(),
    }


@app.get("/api/state")
def get_state() -> Dict[str, Any]:
    return {
        "seq": engine.seq,
        "strategy_profile": engine.strategy_profile,
        "inventories": engine.inventories,
        "chaos": engine.chaos.config.model_dump(),
        "policy": engine.policy.model_dump(),
        "predator": {
            "total_snipes": engine.predator.total_snipes,
            "avg_edge_bps": round(
                engine.predator.cumulative_edge_bps / max(1, engine.predator.total_snipes), 3
            ),
        },
        "phase3_state": (
            engine.phase3_strategy.get_dashboard_telemetry()
            if engine.strategy_profile == "phase3_adaptive"
            else None
        ),
        "last_tick": engine.last_envelope.model_dump() if engine.last_envelope else None,
    }


@app.post("/api/strategy/profile", dependencies=[Depends(require_admin_auth)])
def set_strategy_profile(payload: Dict[str, str]) -> Dict[str, Any]:
    profile = payload.get("strategy_profile", "")
    try:
        active = engine.set_strategy_profile(profile)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "strategy_profile": active}


@app.post("/api/chaos", dependencies=[Depends(require_admin_auth)])
def set_chaos(cfg: ChaosConfig) -> Dict[str, Any]:
    engine.apply_chaos(cfg)
    return {"ok": True, "chaos": engine.chaos.config.model_dump()}


@app.post("/api/shock", dependencies=[Depends(require_admin_auth)])
def trigger_shock(req: MarketShockRequest) -> Dict[str, Any]:
    new_fv = engine.inject_shock(req)
    if new_fv is None:
        raise HTTPException(status_code=404, detail=f"Unknown symbol: {req.symbol}")
    return {"ok": True, "symbol": req.symbol, "fair_value": round(new_fv, 6)}


@app.post("/api/policy", dependencies=[Depends(require_admin_auth)])
def set_policy(fb: PolicyFeedback) -> Dict[str, Any]:
    engine.apply_policy_feedback(fb)
    return {"ok": True, "policy": engine.policy.model_dump(), "inventories": engine.inventories}


@app.post("/api/reset", dependencies=[Depends(require_admin_auth)])
def reset_engine() -> Dict[str, Any]:
    engine.reset()
    return {"ok": True, "seq": engine.seq}


@app.post("/api/postmortem", dependencies=[Depends(require_admin_auth)])
async def run_postmortem(payload: Dict[str, Any]) -> Dict[str, Any]:
    return await analyst.analyze(payload)


@app.websocket("/ws/stream")
async def stream_ws(ws: WebSocket) -> None:
    provided = _extract_bearer_or_header_token(
        ws.headers.get("x-aegis-admin-token"),
        ws.headers.get("authorization"),
        ws.query_params.get("token"),
    )
    if not _is_valid_admin_token(provided):
        await ws.close(code=1008)
        return
    await ws.accept()
    engine.register_client(ws)
    try:
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            mtype = msg.get("type")
            if mtype == "SET_CHAOS":
                engine.apply_chaos(ChaosConfig(**msg["payload"]))
            elif mtype == "POLICY_FEEDBACK":
                engine.apply_policy_feedback(PolicyFeedback(**msg["payload"]))
            elif mtype == "FORCE_SHOCK":
                engine.inject_shock(MarketShockRequest(**msg["payload"]))
            elif mtype == "RESET":
                engine.reset()
    except WebSocketDisconnect:
        engine.unregister_client(ws)
    except Exception:
        engine.unregister_client(ws)
