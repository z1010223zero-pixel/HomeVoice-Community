package community.gadget

import java.nio.ByteBuffer
import kotlin.random.Random
import org.junit.Assert.*
import org.junit.Test

class SnapshotAndKioskFuzzTest {
    private val soi = byteArrayOf(-1, -40)
    private val eoi = byteArrayOf(-1, -39)
    private val tags = "Exif\u0000\u0000GPSLatitude DeviceModel OwnerName".toByteArray()
    private fun segment(marker: Int, data: ByteArray) =
        ByteBuffer.allocate(data.size + 4).put(-1).put(marker.toByte())
            .putShort((data.size + 2).toShort()).put(data).array()
    private val header = byteArrayOf(1, 1, 0, 0, 63, 0)
    private val scan = segment(0xda, header) + byteArrayOf(42, -1, 0, -1, -48, 7)
    private fun clean(bytes: ByteArray) = snapshotForDelivery(ByteBuffer.wrap(bytes).asReadOnlyBuffer())

    @Test fun nestedMetadataAndFakeMarkersNeverReachEitherScan() {
        val random = Random(55)
        val comment = segment(0xfe, tags + eoi + soi)
        val icc = segment(0xe2, "ICC_PROFILE\u0000".toByteArray() + comment)
        val exif = segment(0xe1, tags + icc)
        repeat(500) {
            val app = segment(random.nextInt(0xe0, 0xf0), random.nextBytes(it) + exif)
            val input = soi + app + scan + comment + icc + exif + scan + eoi + tags
            assertArrayEquals(soi + scan + scan + eoi, clean(input))
        }
    }

    @Test fun maximumLengthMetadataAndOversizedFrames() {
        val huge = segment(0xe1, tags.copyOf(65533))
        assertArrayEquals(soi + scan + eoi, clean(soi + huge + scan + huge + eoi))
        assertNull(clean(soi + huge + huge + huge + scan + eoi))
        assertNull(clean(soi + huge.copyOf(65500) + scan + eoi))
    }

    @Test fun truncatedAndCorruptMarkersFailClosed() {
        val app = segment(0xe1, tags)
        val input = soi + app + scan + eoi
        for (n in input.indices) assertNull("prefix $n", clean(input.copyOf(n)))
        assertNull(clean(soi + scan + byteArrayOf(-1, -1, -1)))
        assertArrayEquals(soi + scan + eoi, clean(soi + byteArrayOf(-1, -1) + scan + eoi))
        for (bad in listOf(byteArrayOf(-1, -31, 0, 0), byteArrayOf(-1, -1, 0),
            segment(0xf1, tags), segment(0xc8, tags), segment(0xda, header + app))) {
            assertNull(clean(soi + bad + scan + eoi))
        }
    }

    @Test fun seededJunkWithAndWithoutJpegEnvelope() {
        val random = Random(550)
        repeat(2000) {
            val junk = random.nextBytes(random.nextInt(1, 512))
            assertNull(clean(byteArrayOf(0) + junk + tags))
            val result = clean(soi + junk + segment(0xfe, tags) + scan + eoi)
            if (result != null) {
                assertFalse(result.decodeToString().contains("GPSLatitude"))
                assertArrayEquals(result, clean(result))
            }
        }
    }

    @Test fun batteryAndTemperatureRecoverIndependentlyWithoutFlapping() {
        val policy = KioskBattery()
        val prefs = Budget(true, true, true)
        val off = Budget(false, false, false)
        fun checkSample(temp: Int?, pct: Int, hot: Boolean, full: Boolean,
                        plugged: Boolean = true, present: Boolean = true) {
            policy.update(present, pct, temp, plugged)
            assertEquals(if (hot) off else prefs, policy.budget(prefs, false, false))
            assertEquals(alarm(if (full) 100 else 99, if (hot) 420 else 400, true), policy.warning())
            assertEquals(off, policy.budget(prefs, true, false))
            assertEquals(off, policy.budget(prefs, false, true))
        }
        checkSample(419, 99, false, false)
        repeat(1000) {
            checkSample(420, 100, true, true)
            checkSample(419, 99, true, true)
        }
        checkSample(411, 99, true, true)
        checkSample(410, 99, false, true)
        checkSample(419, 98, false, false)
        checkSample(420, 100, true, true)
        checkSample(null, 100, false, false, plugged = false)
        checkSample(420, 100, true, true)
        checkSample(420, 100, false, false, present = false)
        checkSample(419, 99, false, false)
    }
}
