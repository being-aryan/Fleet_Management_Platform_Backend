import asyncio
import contextlib
import time
from typing import Any, cast

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.core.exceptions import AuthenticationException
from app.database.redis import redis_client
from app.websocket.auth import (
    authenticate_websocket,
    authorized_channels,
    negotiated_websocket_subprotocol,
    validate_websocket_origin,
    websocket_bearer_token,
)

router = APIRouter()


@router.websocket("/ws")
async def websocket_notifications(websocket: WebSocket) -> None:
    try:
        validate_websocket_origin(websocket)
        principal = await authenticate_websocket(websocket_bearer_token(websocket))
    except AuthenticationException:
        await websocket.close(code=1008)
        return
    except Exception:
        await websocket.close(code=1011)
        return
    channels = authorized_channels(principal)
    accepted_protocol = negotiated_websocket_subprotocol(websocket)
    await websocket.accept(subprotocol=accepted_protocol)
    pubsub = redis_client.pubsub()
    try:
        await pubsub.subscribe(*channels)

        async def receive_heartbeats() -> None:
            while True:
                incoming = await websocket.receive_text()
                if incoming.strip().lower() != "ping":
                    await websocket.close(code=1008)
                    return
                await websocket.send_json({"type": "pong"})

        async def relay_messages() -> None:
            last_ping = time.monotonic()
            while True:
                message = await pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
                if message and message.get("type") == "message":
                    await websocket.send_text(str(message["data"]))
                if time.monotonic() - last_ping >= 30:
                    await websocket.send_json({"type": "ping"})
                    last_ping = time.monotonic()

        receive_task = asyncio.create_task(receive_heartbeats())
        relay_task = asyncio.create_task(relay_messages())
        done, pending = await asyncio.wait(
            {receive_task, relay_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        for task in pending:
            with contextlib.suppress(asyncio.CancelledError):
                await task
        for task in done:
            task.result()
    except WebSocketDisconnect:
        return
    finally:
        await pubsub.unsubscribe(*channels)
        await cast(Any, pubsub).aclose()
