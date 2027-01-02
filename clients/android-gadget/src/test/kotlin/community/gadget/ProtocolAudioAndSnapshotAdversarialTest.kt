package community.gadget

import java.nio.ByteBuffer
import java.util.concurrent.CountDownLatch
import java.util.concurrent.FutureTask
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import org.junit.Assert.*
import org.junit.Test

class ProtocolAudioAndSnapshotAdversarialTest {
    @Test fun malformedFramesDoNotLeakOrConsumeSequence() {
        val wire = Wire("desk", "study")
        wire.wake("manual")
        val valid = wire.event("avatar_state").put("state", "speaking").put("seq", 3)
            .put("note", "\"[" + "{".repeat(100)).toString()
        for (bad in listOf(valid + "\u0000tail", valid + "\u0001",
            valid.replace("speaking", "speak\ning"), "[".repeat(5000) + "]".repeat(5000),
            """{"v":1,"type":"avatar_state","note":privateMarker:}""")) {
            val failure = assertThrows(Exception::class.java) { wire.receive(bad) }
            assertFalse(failure.stackTraceToString().contains("privateMarker"))
        }
        assertNotNull(wire.receive(valid))
    }

    @Test fun lateSpeakingCannotBlockStopAfterBargeIn() {
        val wire = Wire("desk", "study")
        val audio = Audio(16000) { fail() }
        wire.wake("manual")
        wire.avatar("speaking")
        assertTrue(audio.play(ByteArray(640)))
        wire.interrupt(audio)
        val late = wire.event("avatar_state").put("state", "speaking").put("seq", 9)
        assertNull(wire.receive(late.toString()))
        assertEquals(0, audio.queued)
        assertNotNull(wire.receive(wire.event("tts_stop").put("seq", 8).toString()))
        assertNotNull(wire.receive(late.toString()))
    }

    @Test fun concurrentFlushAndCloseLeaveNoPendingAudio() {
        val audio = Audio(24000) { fail() }
        val start = CountDownLatch(1)
        val frame = ByteArray(960)
        val producer = FutureTask {
            start.await()
            repeat(4096) { audio.play(frame) }
        }
        thread(isDaemon = true) { producer.run() }
        assertTrue(audio.play(frame))
        start.countDown()
        repeat(256) { audio.flush() }
        audio.close()
        producer.get(5, TimeUnit.SECONDS)
        audio.close()
        assertFalse(audio.play(frame))
        assertEquals(0, audio.queued)
    }

    @Test fun invalidPcmCannotEvictQueuedFrames() {
        val audio = Audio(16000) { fail() }
        repeat(256) { assertTrue(audio.play(ByteArray(2))) }
        for (n in listOf(0, 1, 639, 641, 262143, 262146)) {
            assertFalse(audio.play(ByteArray(n)))
            assertEquals(256, audio.queued)
        }
        audio.flush()
        assertEquals(0, audio.queued)
    }

    @Test fun corruptHeadersCannotSmuggleExifOrRestartOnlyScans() {
        val soi = byteArrayOf(-1, -40)
        val end = byteArrayOf(-1, -39)
        val scan = byteArrayOf(-1, -38, 0, 8, 1, 1, 0, 0, 63, 0)
        val exif = byteArrayOf(-1, -31, 0, 8) + "Exif\u0000\u0000".toByteArray()
        fun clean(data: ByteArray) = snapshotForDelivery(ByteBuffer.wrap(soi + data + end))
        for (marker in listOf(0xc0, 0xc2, 0xdc, 0xdd)) {
            val bad = byteArrayOf(-1, marker.toByte(), 0, 12) + exif
            assertNull(clean(bad + scan + 42.toByte()))
        }
        assertNull(clean(scan + byteArrayOf(-1, -48)))
        assertArrayEquals(soi + scan + 42.toByte() + end, clean(exif + scan + 42.toByte() + exif))
    }
}
