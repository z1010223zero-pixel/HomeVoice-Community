package community.gadget

import org.json.JSONObject
import org.junit.Assert.*
import org.junit.Test

class VoiceServiceTest {
    @Test fun switchingClearsPreviousSessionBeforeHandshake() {
        val state = VoiceState()
        state.begin()
        state.connected(Face.SPEAKING)
        state.card = Card(JSONObject(), 0)
        state.begin()
        assertEquals(2, state.starts)
        assertEquals(Face.IDLE, state.face)
        assertNull(state.card)
        assertEquals("连接中", state.note)
        assertEquals(0, state.failures)
    }

    @Test fun failureSurvivesDestroyAndLateCallbacksOnlyCountOnce() {
        val state = VoiceState()
        state.begin()
        state.connected(Face.ALERT)
        state.card = Card(JSONObject(), 0)
        state.stop(100)
        state.stop(200)
        state.stop()
        state.connected(Face.LISTENING)
        assertEquals(1, state.failures)
        assertEquals(1100L, state.reconnect.retryAt)
        assertEquals(Face.IDLE, state.face)
        assertNull(state.card)
        assertTrue(state.note.contains("异常"))
    }

    @Test fun onlySuccessfulConnectionResetsBackoff() {
        val state = VoiceState()
        state.begin()
        state.stop(0)
        state.begin()
        state.stop(1000)
        assertEquals(3000L, state.reconnect.retryAt)
        state.begin()
        state.connected(Face.LISTENING)
        assertEquals(0L, state.reconnect.retryAt)
        state.stop()
        assertEquals("已停止", state.note)
        assertEquals(2, state.failures)
        state.begin()
        state.stop(4000)
        assertEquals(5000L, state.reconnect.retryAt)
    }

    @Test fun invalidBatterySamplesDegradeToUnknownWithoutOverflow() {
        assertEquals(-1, batteryPercent(false, 1, 2))
        assertEquals(-1, batteryPercent(true, -1, 100))
        assertEquals(-1, batteryPercent(true, 1, 0))
        assertEquals(0, batteryPercent(true, 0, 100))
        assertEquals(33, batteryPercent(true, 1, 3))
        assertEquals(100, batteryPercent(true, Int.MAX_VALUE, Int.MAX_VALUE))
        assertEquals(100, batteryPercent(true, 101, 100))
    }

    @Test fun thermalDegradationRequiresPresentBatteryAndRecovers() {
        val prefs = Budget(true, true, true)
        val policy = KioskBattery()
        policy.update(true, 50, 420, false)
        assertEquals(Budget(false, false, false), policy.budget(prefs, false, false))
        policy.update(false, -1, 420, false)
        assertEquals(prefs, policy.budget(prefs, false, false))
        assertEquals(Budget(false, false, false), policy.budget(prefs, false, true))
    }
}
