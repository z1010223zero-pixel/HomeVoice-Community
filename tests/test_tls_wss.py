import json
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from homevoice.brains import create_brain
from homevoice.executors import MockHomeExecutor
from homevoice.gadget_hub import (
    AUDIO_PREFIX_DOWNLINK,
    AUDIO_PREFIX_UPLINK,
    GadgetHub,
    connect_websocket,
    decode_audio_frame,
    encode_audio_frame,
)
from homevoice.gadget_hub.ws_transport import OPCODE_BINARY, WebSocketError
from homevoice.gateway_server import build_tls_context, create_server
from homevoice.jarvis import JarvisOrchestrator
from homevoice.security import load_jarvis_config


def _https_json(
    method: str,
    url: str,
    *,
    ctx: ssl.SSLContext,
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = dict(headers or {})
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))


@unittest.skipUnless(shutil.which("openssl"), "openssl binary not available")
class NativeTlsWssTests(unittest.TestCase):
    def test_build_tls_context_validation(self):
        self.assertIsNone(build_tls_context(None, None))
        with tempfile.TemporaryDirectory() as tmp:
            cert = Path(tmp) / "cert.pem"
            key = Path(tmp) / "key.pem"
            cert.write_text("dummy", encoding="utf-8")
            with self.assertRaises(ValueError):
                build_tls_context(cert, None)
            with self.assertRaises(ValueError):
                build_tls_context(None, key)
            with self.assertRaises(ValueError):
                build_tls_context(cert, Path(tmp) / "missing.pem")

    def test_https_and_wss_end_to_end_with_verified_self_signed_cert(self):
        with tempfile.TemporaryDirectory() as tmp:
            cert_path = Path(tmp) / "cert.pem"
            key_path = Path(tmp) / "key.pem"
            subprocess.run(
                [
                    "openssl",
                    "req",
                    "-x509",
                    "-newkey",
                    "rsa:2048",
                    "-nodes",
                    "-keyout",
                    str(key_path),
                    "-out",
                    str(cert_path),
                    "-days",
                    "1",
                    "-subj",
                    "/CN=127.0.0.1",
                    "-addext",
                    "subjectAltName=IP:127.0.0.1",
                ],
                check=True,
                capture_output=True,
                timeout=15,
            )

            token = "tls-test-token"
            headers = {"Authorization": f"Bearer {token}"}
            client_ctx = ssl.create_default_context(cafile=str(cert_path))

            config = load_jarvis_config(Path("examples/jarvis.example.json"))
            executor = MockHomeExecutor(config.devices)
            orchestrator = JarvisOrchestrator(config, executor, create_brain("mock"))
            hub = GadgetHub(
                orchestrator,
                urgent_push_agents={"pager"},
                audio_handler=lambda gadget, chunk: chunk,
            )
            server = create_server(
                orchestrator,
                host="127.0.0.1",
                port=0,
                api_token=token,
                executor_name="mock",
                gadget_hub=hub,
                tls_cert=cert_path,
                tls_key=key_path,
            )
            port = server.server_address[1]
            base = f"https://127.0.0.1:{port}"
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                # 1. Plaintext HTTP probe against TLS port must fail cleanly without hurting server.
                with socket.create_connection(("127.0.0.1", port), timeout=2) as plain:
                    plain.sendall(b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
                    try:
                        self.assertEqual(plain.recv(64), b"")
                    except ConnectionResetError:
                        pass

                # 2. HTTPS /health still responds cleanly.
                st, health = _https_json("GET", f"{base}/health", ctx=client_ctx)
                self.assertEqual(st, 200)
                self.assertTrue(health["ok"])

                # 3. WSS without token is rejected with 401.
                with self.assertRaises(WebSocketError) as ctx_err:
                    connect_websocket(
                        "127.0.0.1",
                        port,
                        "/v1/gadget/ws",
                        use_tls=True,
                        ssl_context=client_ctx,
                    )
                self.assertIn("401", str(ctx_err.exception))

                # 4. Full android_kiosk lifecycle over verified WSS + HTTPS push + Tier-2 confirm.
                ws = connect_websocket(
                    "127.0.0.1",
                    port,
                    "/v1/gadget/ws",
                    headers=headers,
                    use_tls=True,
                    ssl_context=client_ctx,
                )
                try:
                    ws.send_text(json.dumps({
                        "v": 1,
                        "type": "hello",
                        "device_id": "android-wss-01",
                        "device_type": "android_kiosk",
                        "room": "desk",
                        "audio": {"codec": "pcm_s16le", "sample_rate": 16000, "channels": 1, "frame_ms": 20},
                        "capabilities": {
                            "audio_in": True,
                            "audio_out": True,
                            "hardware_aec": True,
                            "screen": True,
                            "camera": False,
                            "ir_blaster": False,
                            "local_mcp_tools": [],
                            "proactive_push": True,
                            "battery_monitor": True,
                        },
                        "fw_version": "0.1",
                    }))
                    welcome = json.loads(ws.recv_frame()[1].decode("utf-8"))
                    self.assertEqual(welcome["type"], "welcome")
                    self.assertEqual(welcome["accepted_codec"], "pcm_s16le")
                    self.assertEqual(welcome["urgent_sources"], ["pager"])

                    ws.send_text(json.dumps({"v": 1, "type": "wake_detected", "session_id": "s1", "turn_id": "t1"}))
                    self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["state"], "listening")

                    pcm = b"\x00\x01" * 320
                    ws.send_binary(encode_audio_frame(AUDIO_PREFIX_UPLINK, pcm))
                    op_b, raw_b = ws.recv_frame()
                    self.assertEqual(op_b, OPCODE_BINARY)
                    self.assertEqual(decode_audio_frame(raw_b), (AUDIO_PREFIX_DOWNLINK, pcm))

                    ws.send_text(json.dumps({"v": 1, "type": "barge_in", "session_id": "s1", "turn_id": "t1"}))
                    self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["type"], "tts_stop")
                    self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["type"], "avatar_state")

                    st_p, _ = _https_json(
                        "POST",
                        f"{base}/v1/devices/android-wss-01/push",
                        ctx=client_ctx,
                        payload={"source_agent": "wf", "speak_text": "over tls"},
                        headers=headers,
                    )
                    self.assertEqual(st_p, 200)
                    self.assertEqual(json.loads(ws.recv_frame()[1].decode("utf-8"))["type"], "proactive_push")

                    t2 = orchestrator.execute_action(
                        actor="brain:mock",
                        action="ha.control",
                        params={"entity_id": "switch.aquarium_heater", "service": "turn_on"},
                    )
                    self.assertTrue(t2["pending_confirm"])
                    self.assertTrue(
                        hub.send_tier2_confirm_card(
                            "android-wss-01",
                            card_id="c-wss",
                            confirm_id=t2["confirm_id"],
                            title="Confirm over WSS",
                            body="Confirm heater",
                        )["ok"]
                    )
                    card = json.loads(ws.recv_frame()[1].decode("utf-8"))
                    self.assertEqual(card["confirm_id"], t2["confirm_id"])
                    ws.send_text(json.dumps({
                        "v": 1,
                        "type": "ui_action",
                        "card_id": "c-wss",
                        "confirm_id": t2["confirm_id"],
                        "action": "tier2_confirm",
                        "approve": True,
                        "code": t2["code"],
                    }))
                    res_card = json.loads(ws.recv_frame()[1].decode("utf-8"))
                    self.assertIn("已执行", res_card["title"])
                    self.assertEqual(executor.get_state("switch.aquarium_heater")["state"], "on")
                finally:
                    ws.close()

                # 5. open-xiaoai and xiaozhi WSS endpoints also work over TLS.
                ws_ox = connect_websocket(
                    "127.0.0.1", port, "/v1/open-xiaoai/ws", headers=headers, use_tls=True, ssl_context=client_ctx
                )
                try:
                    ws_ox.send_text(json.dumps({"type": "hello", "room": "living"}))
                    self.assertEqual(json.loads(ws_ox.recv_frame()[1].decode("utf-8"))["status"], "ok")
                finally:
                    ws_ox.close()

                ws_xz = connect_websocket(
                    "127.0.0.1", port, "/v1/xiaozhi/ws", headers=headers, use_tls=True, ssl_context=client_ctx
                )
                try:
                    ws_xz.send_text(json.dumps({"type": "hello", "transport": "websocket"}))
                    self.assertEqual(json.loads(ws_xz.recv_frame()[1].decode("utf-8"))["transport"], "websocket")
                finally:
                    ws_xz.close()

                # 6. Server enforces TLS 1.2 minimum and certificate hostname verification.
                self.assertEqual(server.tls_context.minimum_version, ssl.TLSVersion.TLSv1_2)
                with self.assertRaises(ssl.SSLCertVerificationError):
                    connect_websocket(
                        "127.0.0.1",
                        port,
                        "/v1/gadget/ws",
                        headers=headers,
                        use_tls=True,
                        ssl_context=client_ctx,
                        server_hostname="localhost",
                    )

                downgrade_ctx = ssl.create_default_context(cafile=str(cert_path))
                try:
                    downgrade_ctx.maximum_version = ssl.TLSVersion.TLSv1_1
                except (ValueError, ssl.SSLError):
                    downgrade_ctx = None
                if downgrade_ctx is not None:
                    with socket.create_connection(("127.0.0.1", port), timeout=2) as raw_sock:
                        with self.assertRaises((ssl.SSLError, ConnectionResetError, OSError)):
                            with downgrade_ctx.wrap_socket(raw_sock, server_hostname="127.0.0.1"):
                                pass
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=3)


if __name__ == "__main__":
    unittest.main()
