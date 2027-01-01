package community.gadget

import okio.ByteString.Companion.toByteString
import org.junit.Assert.*
import org.junit.Test

class KioskAndAudioPolicyTest {
    @Test fun heatTakesPrecedenceOverFullChargeOnlyWithBatteryData() {
        assertEquals("", alarm(99, 419, plugged = true))
        assertEquals("", alarm(100, 419, plugged = false))
        assertTrue(alarm(100, null, plugged = true).startsWith("电量已满"))
        assertTrue(alarm(100, 420, plugged = true).startsWith("温度偏高"))
        assertEquals("", alarm(100, 420, plugged = true, present = false))
        assertEquals("", alarm(-1, 420, plugged = true))
    }

    @Test fun eachResourceLimitDisablesAllOptionalFeaturesUntilRecovery() {
        val off = Budget(false, false, false)
        for (prefs in listOf(Budget(true, true, true), Budget(false, true, false), off)) {
            assertEquals(off, prefs.kioskBudget(true, false, false, null))
            assertEquals(off, prefs.kioskBudget(false, true, false, null))
            assertEquals(off, prefs.kioskBudget(false, false, true, 420))
            assertEquals(prefs, prefs.kioskBudget(false, false, true, 419))
            assertEquals(prefs, prefs.kioskBudget(false, false, false, 420))
            assertEquals(prefs, prefs.kioskBudget(false, false, true, null))
        }
    }

    @Test fun playbackAcceptsOnlyCompleteBoundedPcm16Samples() {
        // Exercise queue admission without starting Android capture or playback.
        val audio = Audio(24000) { fail("unexpected audio failure") }
        for (size in listOf(0, 1, 3, 262143, 262145, 262146)) {
            assertFalse("size=$size", audio.play(ByteArray(size)))
        }
        assertTrue(audio.play(ByteArray(2)))
        assertTrue(audio.play(ByteArray(262144)))
        audio.close()
        assertFalse(audio.play(ByteArray(2)))
    }

    @Test fun hubDownlinkRequiresDirectionAndExactlyTwentyMilliseconds() {
        val frame = (byteArrayOf(2) + ByteArray(640)).toByteString()
        assertTrue(Link.HUB.isHubDownlink(frame))
        assertFalse(Link.OPENAI.isHubDownlink(frame))
        assertFalse(Link.GEMINI.isHubDownlink(frame))
        assertFalse(Link.HUB.isHubDownlink((byteArrayOf(1) + ByteArray(640)).toByteString()))
        for (size in listOf(0, 1, 639, 640, 642, 643)) {
            assertFalse(Link.HUB.isHubDownlink(ByteArray(size) { 2 }.toByteString()))
        }
    }

    @Test fun bargeInKeepsTheSpeakingTurnUntilTheNextWake() {
        val wire = Wire("desk", "study")
        assertEquals(Face.IDLE, wire.state)
        val first = wire.wake("offline")
        assertEquals("wake_detected", first.getString("type"))
        assertEquals("offline", first.getString("keyword"))
        assertTrue(first.getString("turn_id").isNotBlank())
        assertEquals(Face.LISTENING, wire.state)
        wire.avatar("speaking")
        assertEquals(Face.SPEAKING, wire.state)
        val interrupt = wire.bargeIn()
        assertEquals("barge_in", interrupt.getString("type"))
        assertEquals("user_speech", interrupt.getString("reason"))
        assertEquals(Face.LISTENING, wire.state)
        assertEquals(first.getString("turn_id"), interrupt.getString("turn_id"))
        assertEquals(first.getString("session_id"), interrupt.getString("session_id"))
        wire.avatar("idle")
        val next = wire.wake("manual")
        assertNotEquals(first.getString("turn_id"), next.getString("turn_id"))
        assertEquals(first.getString("session_id"), next.getString("session_id"))
        assertEquals(Face.LISTENING, wire.state)
    }
}
