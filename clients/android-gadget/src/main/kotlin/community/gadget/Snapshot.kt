package community.gadget

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.*
import android.media.ImageReader
import android.os.Handler
import android.os.Looper
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer

/** Remove JPEG application metadata and comments, including between scans.
 *  Image pixels are unchanged. Reject truncated frames and discard bytes after EOI. */
internal fun snapshotForDelivery(buffer: ByteBuffer): ByteArray? {
    if (buffer.remaining() !in 4..180000) return null
    val jpeg = ByteArray(buffer.remaining()).also { buffer.get(it) }
    fun byte(i: Int) = jpeg[i].toInt() and 0xff
    if (byte(0) != 0xff || byte(1) != 0xd8) return null
    val out = ByteArrayOutputStream(jpeg.size)
    out.write(jpeg, 0, 2)
    var pos = 2
    var sawScan = false
    while (pos < jpeg.size) {
        if (byte(pos) != 0xff) return null
        while (pos < jpeg.size && byte(pos) == 0xff) pos++
        if (pos == jpeg.size) return null
        val marker = byte(pos++)
        if (marker == 0xd9) {
            if (!sawScan) return null
            out.write(jpeg, pos - 2, 2)
            return out.toByteArray()
        }
        // Reserved extensions have no known image payload to preserve.
        if (marker !in 0xc0..0xfe || marker in 0xd0..0xd8 || marker == 0xc8 ||
            marker in 0xf0..0xfd || pos + 2 > jpeg.size) return null
        val length = (byte(pos) shl 8) or byte(pos + 1)
        if (length < 2 || pos + length > jpeg.size) return null
        // Do not copy metadata hidden inside a corrupt fixed-size segment.
        if (marker in 0xdc..0xdd && length != 4) return null
        if (marker in 0xc0..0xcf && marker !in listOf(0xc4, 0xcc) &&
            (length < 11 || length != 8 + 3 * byte(pos + 7))) return null
        // A corrupt SOS length must not swallow the following metadata marker.
        if (marker == 0xda && (length < 8 || byte(pos + 2) !in 1..4 ||
                length != 6 + 2 * byte(pos + 2))) return null
        if (marker !in 0xe0..0xef && marker != 0xfe) out.write(jpeg, pos - 2, length + 2)
        pos += length
        if (marker == 0xda) {
            sawScan = true
            // Entropy data can contain stuffed FF bytes and restart markers.
            val start = pos
            while (pos + 1 < jpeg.size) {
                if (byte(pos) != 0xff) pos++
                else if (byte(pos + 1) == 0 || byte(pos + 1) in 0xd0..0xd7) pos += 2
                else break
            }
            if (pos == start || (byte(start) == 0xff && byte(start + 1) != 0)) return null
            out.write(jpeg, start, pos - start)
        }
    }
    return null
}

/** A single user-initiated still. Never creates a repeating capture request. */
class Snapshot(context: Context, private val deliver: (ByteArray) -> Unit) : CameraDevice.StateCallback() {
    private val cameras = context.getSystemService(CameraManager::class.java)
    private val handler = Handler(Looper.getMainLooper())
    private var reader: ImageReader? = null
    private var device: CameraDevice? = null
    private var closed = false

    @SuppressLint("MissingPermission")
    fun take() {
        check(!closed && reader == null)
        val id = cameras.cameraIdList.first()
        val map = requireNotNull(cameras.getCameraCharacteristics(id)
            .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP))
        val size = map.getOutputSizes(ImageFormat.JPEG).filter { it.width <= 800 }.maxBy { it.width }
        reader = ImageReader.newInstance(size.width, size.height, ImageFormat.JPEG, 1).apply {
            setOnImageAvailableListener({ input ->
                if (!closed) try {
                    input.acquireLatestImage()?.use { image ->
                        snapshotForDelivery(image.planes[0].buffer)?.let(deliver)
                    }
                } finally { closeCamera() }
            }, handler)
        }
        handler.postDelayed({ this@Snapshot.close() }, 5000)
        cameras.openCamera(id, this, handler)
    }

    private fun closeCamera() = close()

    override fun onOpened(camera: CameraDevice) {
        if (closed) { camera.close(); return }
        device = camera
        val surface = reader!!.surface
        runCatching {
            camera.createCaptureSession(listOf(surface), object : CameraCaptureSession.StateCallback() {
                override fun onConfigureFailed(session: CameraCaptureSession) = close()
                override fun onConfigured(session: CameraCaptureSession) {
                    if (closed) return
                    runCatching {
                        val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_STILL_CAPTURE)
                        request.addTarget(surface)
                        request.set(CaptureRequest.JPEG_QUALITY, 65.toByte())
                        session.capture(request.build(), null, handler)
                    }.onFailure { close() }
                }
            }, handler)
        }.onFailure { close() }
    }

    override fun onDisconnected(camera: CameraDevice) { camera.close(); close() }
    override fun onError(camera: CameraDevice, error: Int) { camera.close(); close() }

    fun close() {
        if (closed) return
        closed = true
        handler.removeCallbacksAndMessages(null)
        device?.close()
        reader?.close()
    }
}
