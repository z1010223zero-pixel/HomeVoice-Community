package community.gadget

import java.nio.ByteBuffer
import org.junit.Assert.*
import org.junit.Test

class SnapshotRedactionTest {
    private fun segment(marker: Int, data: ByteArray): ByteArray =
        ByteBuffer.allocate(data.size + 4).put(0xff.toByte()).put(marker.toByte())
            .putShort((data.size + 2).toShort()).put(data).array()

    // One grayscale block with zero DC difference and an immediate end-of-block.
    private val table = byteArrayOf(1) + ByteArray(16)
    private val jpeg = byteArrayOf(-1, -40) +
        segment(0xdb, byteArrayOf(0) + ByteArray(64) { 1 }) +
        segment(0xc0, byteArrayOf(8, 0, 8, 0, 8, 1, 1, 0x11, 0)) +
        segment(0xc4, byteArrayOf(0) + table + byteArrayOf(0x10) + table) +
        segment(0xda, byteArrayOf(1, 1, 0, 0, 63, 0)) +
        byteArrayOf(0x3f, -1, -39)

    private fun insert(metadata: ByteArray) = jpeg.take(2).toByteArray() + metadata +
        jpeg.copyOfRange(2, jpeg.size)

    private fun clean(bytes: ByteArray) = snapshotForDelivery(ByteBuffer.wrap(bytes))

    @Test fun stripsPersonalDataTokenAndIpWithoutChangingPixels() {
        val metadata = segment(0xe1, "Exif\u0000\u0000owner@example.invalid".toByteArray()) +
            segment(0xed, "Bearer <PUSH_TOKEN>".toByteArray()) +
            segment(0xfe, "192.0.2.42".toByteArray())
        val result = requireNotNull(clean(insert(metadata) + "trailing".toByteArray()))
        assertArrayEquals(jpeg, result)
    }

    @Test fun removesCommentsAfterScan() {
        val late = jpeg.copyOf(jpeg.size - 2) + segment(0xfe, "<PUSH_TOKEN>".toByteArray()) +
            jpeg.copyOfRange(jpeg.size - 2, jpeg.size)
        assertArrayEquals(jpeg, clean(late))
    }

    @Test fun boundsInputBeforeRemovingMetadata() {
        val padding = segment(0xe2, ByteArray(60000))
        val atLimit = insert(padding + padding + segment(0xe1, ByteArray(180000 - jpeg.size - 120012)))
        assertEquals(180000, atLimit.size)
        assertArrayEquals(jpeg, clean(atLimit))
        assertNull(clean(atLimit + 0.toByte()))
    }

    @Test fun rejectsTruncatedOrInvalidSegments() {
        assertNull(clean(byteArrayOf()))
        assertNull(clean(jpeg.copyOf(jpeg.size - 1)))
        assertNull(clean(insert(byteArrayOf(-1, -31, 0, 1))))
        assertNull(clean(insert(byteArrayOf(-1, -31, -1, -1))))
    }
}
