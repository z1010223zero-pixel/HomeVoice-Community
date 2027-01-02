package community.gadget

import org.junit.Assert.*
import org.junit.Test

class AudioDuplexStateMachineTest {
    @Test fun normalPlayback100Steps() = exercise(3)
    @Test fun saturatedPlayback100Steps() = exercise(257)

    @Test fun newWakeRecoversWhenStopNeverArrives() {
        val wire = Wire("probe", "desk")
        wire.wake("manual")
        wire.bargeIn()
        val late = wire.event("tts_stop")
        wire.wake("manual")
        assertNull(wire.receive(late.toString()))
        assertNotNull(wire.receive(wire.event("avatar_state").put("state", "speaking").toString()))
    }

    // Ten cycles of ten checkpoints. No Android audio worker drains the queue.
    private fun exercise(burst: Int) {
        val voice = VoiceState()
        val battery = KioskBattery()
        val prefs = Budget(true, false, true)
        val frame = ByteArray(640)
        lateinit var wire: Wire
        lateinit var audio: Audio
        fun connect() {
            voice.begin()
            wire = Wire("probe", "desk")
            audio = Audio(16000) { fail("unexpected audio failure") }
        }
        var steps = 0
        fun checkState(expected: Face, queued: Int = 0) {
            val label = "step ${++steps}"
            assertEquals(label, expected, wire.state)
            assertEquals(label, expected, voice.face)
            assertEquals(label, queued, audio.queued)
            assertEquals(label, expected == Face.IDLE, wire.turn.isEmpty())
        }

        repeat(10) { cycle ->
            connect()
            val wake = wire.wake("manual")
            voice.connected(wire.state)
            assertEquals("wake_detected", wake.getString("type"))
            assertEquals(0L, voice.reconnect.retryAt)
            checkState(Face.LISTENING)

            fun avatar(state: String) = wire.event("avatar_state").put("state", state).toString()
            fun receiveAvatar(state: String) {
                wire.avatar(requireNotNull(wire.receive(avatar(state))).getString("state"))
                voice.connected(wire.state)
            }
            receiveAvatar("listening")
            checkState(Face.LISTENING)

            receiveAvatar("speaking")
            repeat(burst) { assertTrue(audio.play(frame)) }
            checkState(Face.SPEAKING, minOf(burst, 256))

            val stop = wire.event("tts_stop")
            val interrupt = wire.interrupt(audio)
            voice.connected(wire.state)
            assertEquals("barge_in", interrupt.getString("type"))
            assertEquals(wake.getString("turn_id"), interrupt.getString("turn_id"))
            assertNull(wire.receive(wire.event("tts_stop").put("turn_id", "old").toString()))
            assertNull(wire.receive(avatar("speaking")))
            checkState(Face.LISTENING)

            assertNotNull(wire.receive(stop.toString()))
            receiveAvatar("speaking")
            assertTrue(audio.play(frame))
            checkState(Face.SPEAKING, 1)

            val now = cycle * 2000L
            wire.disconnect(audio)
            voice.stop(now)
            voice.connected(Face.SPEAKING)
            assertFalse(audio.play(frame))
            assertEquals(now + 1000, voice.reconnect.retryAt)
            checkState(Face.IDLE)

            connect()
            wire.wake("manual")
            voice.connected(wire.state)
            assertEquals(0L, voice.reconnect.retryAt)
            assertNull(wire.receive(stop.toString()))
            checkState(Face.LISTENING)

            battery.update(true, 50, 420, false)
            assertEquals(Budget(false, false, false), battery.budget(prefs, false, false))
            checkState(Face.LISTENING)

            battery.update(true, 50, 410, false)
            assertEquals(prefs, battery.budget(prefs, false, false))
            checkState(Face.LISTENING)

            wire.disconnect(audio)
            voice.stop()
            checkState(Face.IDLE)
        }
        assertEquals(100, steps)
    }
}
