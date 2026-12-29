"""Jarvis fast/slow orchestrator combining local exact parsing, multi-brain plugins, and zero-trust execution."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from .brains.base import HOMEVOICE_TOOLS, ToolCall, VoiceBrain
from .executors import DeviceExecutor
from .parser import parse as parse_local_command
from .security import AuditLog, ConfirmationStore, JarvisConfig, SecurityPolicy, Tier

AlertSender = Callable[[dict[str, Any]], bool]


class JarvisOrchestrator:
    """Routes fast local commands directly and guards every Brain/MCP tool call."""

    def __init__(
        self,
        config: JarvisConfig,
        executor: DeviceExecutor,
        brain: VoiceBrain,
        *,
        audit_path: Path | None = None,
        alert_sender: AlertSender | None = None,
    ) -> None:
        self.config = config
        self.executor = executor
        self.brain = brain
        self.policy = SecurityPolicy(config.policy)
        self.confirms = ConfirmationStore()
        self.audit = AuditLog(audit_path)
        self.alert_sender = alert_sender
        self.alias_map = config.alias_map()
        self.brain_calls = 0
        self._lock = threading.Lock()

    def execute_action(self, *, actor: str, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = dict(params) if isinstance(params, dict) else {}
        if not self.policy.limiter.allow():
            self.audit.append(
                actor=actor,
                action=action,
                tier=Tier.TIER_X_FORBIDDEN,
                outcome="rate_limited",
                reason="rate limit exceeded",
                params=payload,
            )
            return {"ok": False, "status": 429, "tier": Tier.TIER_X_FORBIDDEN.value, "reason": "rate_limit_exceeded"}

        decision = self.policy.evaluate(action, payload)
        if not decision.allowed:
            self.audit.append(
                actor=actor,
                action=action,
                tier=decision.tier,
                outcome="denied",
                reason=decision.reason,
                params=payload,
            )
            return {"ok": False, "status": 403, "tier": decision.tier.value, "reason": decision.reason}

        if action == "devices.list":
            devices = self.executor.list_devices()
            readable = [d for d in devices if d.get("entity_id") in self.config.policy.read_entities]
            self.audit.append(
                actor=actor,
                action=action,
                tier=decision.tier,
                outcome="ok",
                reason=decision.reason,
                params={"count": len(readable)},
            )
            return {"ok": True, "status": 200, "tier": decision.tier.value, "devices": readable}

        if action == "ha.get_state":
            entity_id = str(payload["entity_id"])
            state = self.executor.get_state(entity_id)
            self.audit.append(
                actor=actor,
                action=action,
                tier=decision.tier,
                outcome="ok" if state is not None else "not_found",
                reason=decision.reason,
                params={"entity_id": entity_id},
            )
            if state is None:
                return {"ok": False, "status": 404, "tier": decision.tier.value, "reason": "entity_not_found"}
            return {"ok": True, "status": 200, "tier": decision.tier.value, "state": state}

        if decision.requires_confirm:
            pending = self.confirms.create(actor=actor, action=action, params=payload, ttl_sec=60.0)
            alert_payload = {
                "confirm_id": pending.confirm_id,
                "code": pending.code,
                "actor": actor,
                "action": action,
                "params": payload,
                "tier": decision.tier.value,
            }
            delivered = False
            if self.alert_sender is not None:
                try:
                    delivered = bool(self.alert_sender(alert_payload))
                except Exception:
                    delivered = False

            if not delivered and not self.config.policy.allow_inline_demo_confirm:
                # Fail closed: cancel immediately so unnotified actions cannot execute.
                self.confirms.consume(pending.confirm_id, approve=False, code=pending.code)
                self.audit.append(
                    actor=actor,
                    action=action,
                    tier=decision.tier,
                    outcome="alert_failed",
                    reason="confirmation alert delivery failed",
                    params=payload,
                )
                return {
                    "ok": False,
                    "status": 503,
                    "tier": decision.tier.value,
                    "error": "alert_delivery_failed",
                    "reason": "confirmation channel unavailable; failed closed",
                }

            self.audit.append(
                actor=actor,
                action=action,
                tier=decision.tier,
                outcome="pending_confirm",
                reason=decision.reason,
                params={"confirm_id": pending.confirm_id, **payload},
            )
            result: dict[str, Any] = {
                "ok": False,
                "status": 202,
                "pending_confirm": True,
                "tier": decision.tier.value,
                "confirm_id": pending.confirm_id,
                "reason": decision.reason,
            }
            if self.config.policy.allow_inline_demo_confirm:
                result["code"] = pending.code
            return result

        entity_id = str(payload["entity_id"])
        service = str(payload["service"])
        exec_res = self.executor.execute(entity_id, service, payload)
        ok = bool(exec_res.get("ok"))
        self.audit.append(
            actor=actor,
            action=action,
            tier=decision.tier,
            outcome="ok" if ok else "failed",
            reason=decision.reason if ok else str(exec_res.get("error", "execution_failed")),
            params=payload,
        )
        return {
            **exec_res,
            "ok": ok,
            "status": 200 if ok else 500,
            "tier": decision.tier.value,
            "reason": decision.reason,
        }

    def confirm_action(self, confirm_id: str, *, approve: Any, code: str, actor: str = "owner") -> dict[str, Any]:
        if type(approve) is not bool:
            return {"ok": False, "status": 400, "reason": "approve_must_be_boolean"}
        ok, item, reason = self.confirms.consume(confirm_id, approve=approve, code=code)
        if not ok or item is None:
            self.audit.append(
                actor=actor,
                action="confirm.resolve",
                tier=Tier.TIER_2_HIGH_RISK,
                outcome="rejected" if reason == "rejected_by_user" else "denied",
                reason=reason,
                params={"confirm_id": confirm_id},
            )
            return {"ok": False, "status": 400 if reason != "rejected_by_user" else 200, "reason": reason}

        entity_id = str(item.params["entity_id"])
        service = str(item.params["service"])
        exec_res = self.executor.execute(entity_id, service, item.params)
        exec_ok = bool(exec_res.get("ok"))
        self.audit.append(
            actor=actor,
            action=item.action,
            tier=Tier.TIER_2_HIGH_RISK,
            outcome="confirmed_ok" if exec_ok else "confirmed_failed",
            reason="approved by owner via confirmation code",
            params={"confirm_id": confirm_id, **item.params},
        )
        return {
            **exec_res,
            "ok": exec_ok,
            "status": 200 if exec_ok else 500,
            "tier": Tier.TIER_2_HIGH_RISK.value,
            "reason": "approved",
        }

    def run_tool_call(self, call: ToolCall, *, actor: str) -> dict[str, Any]:
        if call.name == "home_list_devices":
            return self.execute_action(actor=actor, action="devices.list", params={})
        if call.name == "home_get_state":
            return self.execute_action(actor=actor, action="ha.get_state", params=call.arguments)
        if call.name == "home_control_device":
            return self.execute_action(actor=actor, action="ha.control", params=call.arguments)
        self.audit.append(
            actor=actor,
            action=f"tool.{call.name}",
            tier=Tier.TIER_X_FORBIDDEN,
            outcome="denied",
            reason="unknown tool",
            params=call.arguments,
        )
        return {"ok": False, "status": 403, "tier": Tier.TIER_X_FORBIDDEN.value, "reason": "unknown_tool"}

    def handle_text(self, text: str, *, actor: str = "user", uncertain: bool = False) -> dict[str, Any]:
        started = time.monotonic()
        if not isinstance(text, str) or not text.strip():
            return {"ok": False, "route": "invalid", "reply": "请输入有效的中文指令或问题。", "brain_calls": 0}
        cleaned = text.strip()

        # Guard against missing speech onset (e.g. clipped negation).
        if uncertain:
            self.audit.append(
                actor=actor,
                action="voice.local",
                tier=Tier.TIER_0_READ,
                outcome="clarify",
                reason="uncertain onset; refused to execute or forward",
                params={},
            )
            return {
                "ok": True,
                "route": "clarify",
                "path": "local",
                "reply": "句首可能不完整，为避免误操作，请重新说一遍完整指令。",
                "brain_calls": 0,
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            }

        # Step 1: Fast local exact-match parser (zero LLM cost, sub-millisecond).
        route, target, action = parse_local_command(cleaned, self.alias_map)
        if route == "reject":
            self.audit.append(
                actor=actor,
                action="voice.local",
                tier=Tier.TIER_X_FORBIDDEN,
                outcome="rejected",
                reason="negation detected by local parser",
                params={},
            )
            return {
                "ok": True,
                "route": "reject",
                "path": "local",
                "reply": "检测到否定表达，已安全拦截，不会执行设备操作。",
                "brain_calls": 0,
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            }

        if route == "control" and target is not None and action in ("on", "off"):
            service = "turn_on" if action == "on" else "turn_off"
            res = self.execute_action(
                actor="local-fast",
                action="ha.control",
                params={"entity_id": target, "service": service},
            )
            if res.get("ok"):
                verb_zh = "打开" if action == "on" else "关闭"
                reply = f"已在本地快路径{verb_zh} {target}（回读：{res.get('readback')}）。"
            elif res.get("pending_confirm"):
                reply = (
                    f"{target} 属于高风险设备，需要二次确认。"
                    f"单号 {res.get('confirm_id')}，验证码 {res.get('code', '已发送')}。"
                )
            else:
                reply = f"本地快路径被安全策略拦截（{res.get('tier')}）：{res.get('reason')}。"
            return {
                "ok": bool(res.get("ok")),
                "route": "local_control",
                "path": "local",
                "action_result": res,
                "reply": reply,
                "brain_calls": 0,
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            }

        # Step 2: Slow Multi-Brain path (Doubao / DeepSeek / Qwen / Ollama / Mock).
        with self._lock:
            self.brain_calls += 1
        tools = HOMEVOICE_TOOLS if self.config.brain.allow_tools else []
        brain_actor = f"brain:{self.brain.name}"
        try:
            turn_result = self.brain.chat(
                [{"role": "user", "content": cleaned}],
                tools,
                lambda tc: self.run_tool_call(tc, actor=brain_actor),
            )
        except Exception as exc:
            self.audit.append(
                actor=brain_actor,
                action="brain.chat",
                tier=Tier.TIER_0_READ,
                outcome="error",
                reason=type(exc).__name__,
                params={"provider": self.brain.name},
            )
            return {
                "ok": False,
                "route": "brain_error",
                "path": "brain",
                "provider": self.brain.name,
                "reply": f"大脑调用失败：{exc}",
                "brain_calls": 1,
                "latency_ms": round((time.monotonic() - started) * 1000, 2),
            }

        return {
            "ok": True,
            "route": "brain",
            "path": "brain",
            "provider": turn_result.provider,
            "model": turn_result.model,
            "reply": turn_result.reply,
            "tool_calls": [
                {"name": tc.name, "arguments": tc.arguments} for tc in turn_result.tool_calls
            ],
            "tool_results": turn_result.tool_results,
            "brain_calls": 1,
            "latency_ms": round((time.monotonic() - started) * 1000, 2),
        }
