package community.gadget

import org.json.JSONArray
import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class ProtocolTest {
    @Test fun liveBinaryJsonIsGeminiOnly() {
        val setup = """{"setupComplete":{}}"""
        val bytes = okio.ByteString.of(*setup.toByteArray())
        assertEquals(setup, Link.GEMINI.liveJson(bytes))
        assertNull(Link.HUB.liveJson(bytes))
        assertNull(Link.OPENAI.liveJson(bytes))
    }

    private val wire = Wire("demo", "desk")
    private val card = obj("card_id" to "c", "confirm_id" to "r", "kind" to "confirm_tier2",
        "actions" to JSONArray().put(obj("id" to "approve")).put(obj("id" to "reject")))

    @Test fun manifest() {
        val h = JSONObject(wire.hello(true, false).toString())
        assertEquals("android_kiosk", h.getString("device_type"))
        assertEquals(9, h.getJSONObject("capabilities").length())
        assertFalse(h.getJSONObject("capabilities").getBoolean("camera"))
        assertEquals(16000, h.getJSONObject("audio").getInt("sample_rate"))
    }

    @Test fun avatarAndTurns() {
        val first = wire.wake("manual")
        assertEquals(Face.LISTENING, wire.state)
        for (state in Face.values()) {
            wire.avatar(state.name.lowercase())
            assertEquals(state, wire.state)
        }
        assertNotEquals(first.getString("turn_id"), wire.wake("manual").getString("turn_id"))
        assertEquals(first.getString("session_id"), wire.session)
        assertTrue(runCatching { wire.avatar("unknown") }.isFailure)
    }

    @Test fun singleUse() {
        val c = Card(card, 10)
        assertSame(false, JSONObject(c.decide(false, "sample", 20).toString()).get("approve"))
        assertTrue(runCatching { c.decide(true, "sample", 21) }.isFailure)
    }

    @Test fun expiresAndBinds() {
        assertTrue(runCatching { Card(card, 0).decide(true, "sample", 60000) }.isFailure)
        assertTrue(runCatching { Card(card, 0).decide(true, "", 5) }.isFailure)
        card.remove("confirm_id")
        assertFalse(Card(card, 0).allows("approve"))
    }

    @Test fun dnd() {
        val p = obj("priority" to "urgent", "push_id" to "a", "source_agent" to "demo",
            "respect_dnd" to false)
        assertEquals(false, wire.push(p))
        wire.urgent = setOf("demo")
        assertNull(wire.push(p))
        assertEquals(true, wire.push(p.put("push_id", "b")))
        assertEquals(false, wire.push(p.put("push_id", "c").put("respect_dnd", true)))
    }

    @Test fun independentControls() {
        val b = Budget(true, false, true)
        assertEquals(b, b.limited(false))
        assertEquals(Budget(false, false, false), b.limited(true))
    }

    @Test fun alerts() {
        assertEquals("", alarm(99, 419, true))
        assertEquals("", alarm(100, 300, false))
        assertTrue(alarm(100, 300, true).isNotEmpty())
        assertTrue(alarm(50, 420, false).isNotEmpty())
        assertEquals("", alarm(0, 0, true, present = false))
        assertEquals("", alarm(100, 450, true, present = false))
        assertEquals("", alarm(50, null, false, present = true))
        assertEquals("无电池传感器", batteryStatus(false, -1, null))
        assertEquals("无电池传感器", batteryStatus(false, 0, 0))
        assertEquals("0% · 0.0°C", batteryStatus(true, 0, 0))
        assertEquals("50% · 温度未知", batteryStatus(true, 50, null))
    }

    @Test fun certPin() {
        val hex = "0123456789abcdef".repeat(4)
        assertEquals("", normalizeCertPin("   "))
        assertEquals(hex.uppercase(), normalizeCertPin(hex))
        assertEquals(hex.uppercase(), normalizeCertPin(hex.chunked(2).joinToString(":")))
        assertEquals(hex.uppercase(), normalizeCertPin(hex.chunked(4).joinToString(" ")))
        assertTrue(runCatching { normalizeCertPin("abcd") }.isFailure)
        assertTrue(runCatching { normalizeCertPin("z".repeat(64)) }.isFailure)
        assertTrue(runCatching { normalizeCertPin(":::") }.isFailure)
        assertTrue(runCatching { normalizeCertPin(" : ") }.isFailure)
    }
}
