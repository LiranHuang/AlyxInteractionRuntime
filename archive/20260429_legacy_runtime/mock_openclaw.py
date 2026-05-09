from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pathlib import Path
import json
from datetime import datetime, timezone

app = FastAPI(title="Mock OpenClaw Inbound")
log_path = Path("/home/leon/OpenClawWorkspaces/message_bridge/logs/mock_openclaw.jsonl")
log_path.parent.mkdir(parents=True, exist_ok=True)


def write_log(event_type: str, payload):
    with log_path.open("a", encoding="utf-8") as f:
        f.write(json.dumps({
            "logged_at": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "payload": payload,
        }, ensure_ascii=False) + "\n")


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/plugins/webhooks/bridge-inbound")
async def bridge_inbound(request: Request):
    body = await request.json()
    write_log("bridge_inbound", body)
    content = body.get("content", "")
    reply = "pong" if str(content).strip().lower() == "ping" else "accepted"
    return JSONResponse({"status": "ok", "reply": reply, "received": body})
