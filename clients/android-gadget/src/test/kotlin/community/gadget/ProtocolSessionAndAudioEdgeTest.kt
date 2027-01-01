package community.gadget

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ProtocolSessionAndAudioEdgeTest {
    private val wire = Wire("desk", "study")
    private val audio = Audio(16000) { fail("unexpected audio failure") }

    private fun push() = obj("v" to 1, "type" to "proactive_push", "push_id" to "p",
        "source_agent" to "agent", "priority" to "urgent", "respect_dnd" to false,
        "speak_text" to "notice")

    private fun card() = obj("v" to 1, "type" to "ui_card", "kind" to "confirm_tier2",
        "card_id" to "c", "confirm_id" to "r", "title" to "Review", "body" to "Request",
        "ttl_s" to 10, "actions" to JSONArray().put(obj("id" to "approve", "confirm_id" to "r"))
            .put(obj("id" to "reject")))

    private fun invalid(frame: Any) {
        assertThrows(Exception::class.java) { wire.receive(frame.toString()) }
    }

    @Test fun malformedAndUnknownFramesLeaveTheTurnAlone() {
        wire.wake("manual")
        for (frame in listOf("", "{", "[]", "null", "{}", push().toString() + "{}",
            obj("v" to 1), push().put("v", "1"), push().put("type", false),
            wire.event("avatar_state").put("state", "invalid"),
            wire.event("avatar_state").put("state", 1),
            obj("v" to 1, "type" to "welcome", "accepted_codec" to "pcm_s16le",
                "urgent_sources" to JSONArray().put(1)))) invalid(frame)
        assertNull(wire.receive(wire.event("future").put("seq", 99).toString()))
        assertNotNull(wire.receive(wire.event("tts_stop").put("seq", 1).toString()))
        assertEquals(Face.LISTENING, wire.state)
    }

    @Test fun frameLimitCountsUtf8BytesIncludingTheEnvelope() {
        val frame = push().toString()
        val exact = frame.padEnd(1024 * 1024)
        assertNotNull(wire.receive(exact))
        invalid(exact + " ")
        invalid(push().put("speak_text", "界".repeat(350000)))
    }

    @Test fun pushRejectsCoercionAndEmbeddedConfirmationsBeforeDeduplication() {
        for (key in listOf("source_agent", "priority", "push_id", "respect_dnd", "speak_text")) {
            invalid(push().apply { remove(key) })
            invalid(push().put(key, 1))
        }
        invalid(push().put("push_id", " "))
        invalid(push().put("priority", "high"))
        invalid(push().put("respect_dnd", "false"))
        invalid(push().put("card", JSONArray()))
        invalid(push().put("card", card()))
        val info = obj("kind" to "info", "title" to "", "body" to "done",
            "card_id" to "c", "ttl_s" to 300)
        val valid = requireNotNull(wire.receive(push().put("card", info).toString()))
        assertEquals(false, wire.push(valid))
        wire.dnd = false
        assertNull(wire.push(valid))
        assertNull(wire.receive(valid.put("seq", 100).toString()))
        assertNotNull(wire.receive(push().put("push_id", "next").put("seq", 2).toString()))
    }

    @Test fun onlyAllowlistedExplicitUrgencyBypassesDnd() {
        wire.urgent = setOf("agent")
        for ((index, frame) in listOf(push().put("respect_dnd", true),
            push().put("priority", "normal"), push().put("source_agent", "other"), push()).withIndex()) {
            frame.put("push_id", "p$index")
            assertEquals(index == 3, wire.push(requireNotNull(wire.receive(frame.toString()))))
        }
        wire.dnd = false
        assertEquals(true, wire.push(push().put("priority", "low")))
    }

    @Test fun confirmationRequiresStrictBindingsAndUniqueActions() {
        for (key in listOf("card_id", "confirm_id", "title", "body", "kind", "actions", "ttl_s")) {
            invalid(card().apply { remove(key) })
            invalid(card().put(key, false))
        }
        for (ttl in listOf(0, -1, "10", 1.5, 86401)) invalid(card().put("ttl_s", ttl))
        for (action in listOf(obj("id" to "approve"), obj("id" to "other"),
            obj("id" to "reject", "confirm_id" to "stale"), obj("id" to 1))) {
            invalid(card().apply { getJSONArray("actions").put(1, action) })
        }
        assertNotNull(wire.receive(card().toString()))
        assertNull(wire.receive(card().toString()))
    }

    @Test fun uiActionIsBoundSingleUseAndExpiresAtTheDeadline() {
        val data = card().put("actions", JSONArray().put(obj("id" to "reject")))
        val c = Card(data, 100)
        assertThrows(IllegalArgumentException::class.java) { c.decide(true, "sample", 101) }
        assertThrows(IllegalArgumentException::class.java) { c.decide(false, " ", 101) }
        val decision = c.decide(false, "sample", 10099)
        assertEquals(1, decision.get("v"))
        assertEquals("ui_action", decision.get("type"))
        assertEquals("tier2_confirm", decision.get("action"))
        assertEquals("c", decision.get("card_id"))
        assertEquals("r", decision.get("confirm_id"))
        assertEquals(false, decision.get("approve"))
        assertEquals("sample", decision.get("code"))
        assertThrows(IllegalArgumentException::class.java) { c.decide(false, "sample", 10099) }
        assertThrows(IllegalArgumentException::class.java) { Card(data, 100).decide(false, "sample", 10100) }
    }

    @Test fun staleOrDuplicateEventsCannotAdvanceTheNextTurn() {
        wire.wake("manual")
        val old = wire.event("tts_stop").put("seq", 80)
        wire.wake("manual")
        assertNull(wire.receive(old.toString()))
        assertNull(wire.receive(wire.event("tts_stop").put("session_id", "old").toString()))
        for (key in listOf("session_id", "turn_id")) {
            invalid(wire.event("tts_stop").apply { remove(key) })
            invalid(wire.event("tts_stop").put(key, 7))
        }
        val current = wire.event("avatar_state").put("state", "speaking")
        invalid(current.put("seq", "5"))
        assertNotNull(wire.receive(current.put("seq", 5).toString()))
        assertNull(wire.receive(current.toString()))
        assertNull(wire.receive(current.put("seq", 4).toString()))
        val stop = wire.event("tts_stop").put("event_id", "stop")
        assertNotNull(wire.receive(stop.toString()))
        assertNull(wire.receive(stop.toString()))
        wire.wake("manual")
        assertNotNull(wire.receive(wire.event("tts_stop").put("seq", 0).toString()))
    }

    @Test fun speakingInterruptFlushesQueuedSamplesAndKeepsTurn() {
        wire.wake("manual")
        val turn = wire.turn
        wire.avatar("speaking")
        repeat(3) { assertTrue(audio.play(ByteArray(640))) }
        assertEquals(3, audio.queued)
        val event = wire.interrupt(audio)
        assertEquals(0, audio.queued)
        assertEquals(Face.LISTENING, wire.state)
        assertEquals("barge_in", event.get("type"))
        assertEquals(turn, event.get("turn_id"))
        assertTrue(audio.play(ByteArray(640)))
    }

    @Test fun midTurnDisconnectDropsPendingAndLateAudio() {
        wire.wake("manual")
        wire.avatar("speaking")
        val late = wire.event("tts_stop")
        assertTrue(audio.play(ByteArray(640)))
        wire.disconnect(audio)
        assertEquals(Face.IDLE, wire.state)
        assertEquals("", wire.turn)
        assertEquals(0, audio.queued)
        assertFalse(audio.play(ByteArray(640)))
        assertNull(wire.receive(late.toString()))
    }

    @Test fun manualReconnectDelayCapsAndResetsAfterSuccess() {
        val retry = ReconnectBackoff()
        var now = 500L
        for (seconds in listOf(1, 2, 4, 8, 16, 30, 30, 30)) {
            retry.failed(now)
            assertEquals(now + seconds * 1000L, retry.retryAt)
            now = retry.retryAt
        }
        retry.reset()
        assertEquals(0L, retry.retryAt)
        retry.failed(now)
        assertEquals(now + 1000, retry.retryAt)
    }

    @Test fun hotBatteryOverridesFullChargeAndRecoversAt419() {
        val prefs = Budget(true, false, true)
        assertEquals("", alarm(99, 419, true))
        assertTrue(alarm(100, 419, true).startsWith("电量已满"))
        for (temp in listOf(420, 421)) {
            assertEquals(alarm(1, temp, false), alarm(100, temp, true))
            assertTrue(alarm(100, temp, true).startsWith("温度偏高"))
            assertEquals(Budget(false, false, false), prefs.kioskBudget(false, false, true, temp))
            assertEquals(prefs, prefs.kioskBudget(false, false, false, temp))
        }
        assertEquals(prefs, prefs.kioskBudget(false, false, true, 419))
    }

    @Test fun rateAndBufferStayBoundedAndSampleAligned() {
        assertEquals(16000, pcmRate(Int.MIN_VALUE))
        assertEquals(24000, pcmRate(Int.MAX_VALUE))
        assertEquals(3200, pcmBuffer(16000, 1))
        assertEquals(4800, pcmBuffer(24000, 3200))
        assertEquals(4802, pcmBuffer(24000, 4801))
        assertEquals(262144, pcmBuffer(24000, Int.MAX_VALUE))
        assertThrows(IllegalArgumentException::class.java) { pcmBuffer(16000, -2) }
    }

    @Test fun invalidPcmNeverDisplacesQueuedAudio() {
        assertTrue(audio.play(ByteArray(262144)))
        for (size in listOf(0, 1, 639, 641, 262143, 262145, 262146)) {
            assertFalse(audio.play(ByteArray(size)))
            assertEquals(1, audio.queued)
        }
    }
}
