package community.gadget

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.hardware.camera2.*
import android.media.ImageReader
import android.os.Handler
import android.os.Looper

/** A single user-initiated still. Never creates a repeating capture request. */
class Snapshot(context: Context, private val deliver: (ByteArray) -> Unit) : CameraDevice.StateCallback() {
    private val cameras = context.getSystemService(CameraManager::class.java)
    private val handler = Handler(Looper.getMainLooper())
    private var reader: ImageReader? = null
    private var device: CameraDevice? = null
    private var closed = false

    @SuppressLint("MissingPermission")
    fun take() {
        val id = cameras.cameraIdList.first()
        val map = requireNotNull(cameras.getCameraCharacteristics(id)
            .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP))
        val size = map.getOutputSizes(ImageFormat.JPEG).filter { it.width <= 800 }.maxBy { it.width }
        reader = ImageReader.newInstance(size.width, size.height, ImageFormat.JPEG, 1).apply {
            setOnImageAvailableListener({ input ->
                if (!closed) try {
                    input.acquireLatestImage()?.use { image ->
                        val buf = image.planes[0].buffer
                        if (buf.remaining() <= 180000) deliver(ByteArray(buf.remaining()).also { buf.get(it) })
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
