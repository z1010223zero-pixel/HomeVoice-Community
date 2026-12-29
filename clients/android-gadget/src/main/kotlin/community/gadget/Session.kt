package community.gadget

import android.media.audiofx.AcousticEchoCanceler
import android.os.Handler
import android.os.Looper
import android.os.SystemClock.elapsedRealtime
import android.util.Base64
import okhttp3.*
import okio.ByteString
import okio.ByteString.Companion.toByteString
import org.json.JSONObject
import java.net.URI
import java.util.concurrent.TimeUnit

class Connection(val link: Link, val key: String, val address: String,
                 val id: String, val room: String, val options: Budget) {
    fun request(): Request {
        require(key.isNotBlank() && key.all { it.code in 33..126 })
        val path = when (link) {
            Link.HUB -> address.also {
                val uri = URI(it)
                require(uri.scheme == "wss" && uri.host != null && uri.userInfo == null &&
                    uri.query == null && uri.fragment == null && uri.path == "/v1/gadget/ws")
            }
            Link.OPENAI -> "wss://api.openai.com/v1/realtime?model=gpt-realtime"
            Link.GEMINI -> "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
        }
        val req = Request.Builder().url(path)
        if (link == Link.GEMINI) req.header("x-goog-api-key", key)
        else req.header("Authorization", "Bearer $key")
        return req.build()
    }
}

// Live can deliver JSON in binary WebSocket frames. Hub binary frames are PCM.
internal fun Link.liveJson(bytes: ByteString): String? =
    if (this == Link.GEMINI) bytes.utf8() else null

class Session(private val cfg: Connection, private val status: (Face) -> Unit,
              private val display: (Card?) -> Unit, private val ended: () -> Unit) : WebSocketListener() {
    private val main = Handler(Looper.getMainLooper())
    private val wire = Wire(cfg.id, cfg.room)
    private val hub = cfg.link == Link.HUB
    private val audio = Audio(if (hub) 16000 else 24000) { fail() }
    private val client = OkHttpClient.Builder().followRedirects(false)
        .pingInterval(20, TimeUnit.SECONDS).build()
    private lateinit var ws: WebSocket
    @Volatile private var closed = false
    @Volatile private var ready = false
    @Volatile private var sending = false
    @Volatile private var muted = false
    @Volatile private var last = 0L
    private var current = Face.IDLE
    private var detector: WakeDetector? = null
    val aec get() = audio.aec

    fun start() {
        ws = client.newWebSocket(cfg.request(), this)
        main.postDelayed({ if (!ready) fail() }, 15000)
    }

    private fun fail() = main.post { if (!closed) ended() }
    private fun send(value: JSONObject) { if (!closed && !ws.send(value.toString())) fail() }
    private fun face(next: Face) {
        if (!closed && current != next) { current = next; status(next) }
    }

    override fun onOpen(webSocket: WebSocket, response: Response) = dispatch {
        when (cfg.link) {
            Link.HUB -> send(wire.hello(AcousticEchoCanceler.isAvailable(), cfg.options.vision))
            Link.GEMINI -> send(obj("setup" to obj(
                "model" to "models/${cfg.address}",
                "generationConfig" to obj("responseModalities" to org.json.JSONArray().put("AUDIO")))))
            Link.OPENAI -> send(obj("type" to "session.update", "session" to obj(
                "type" to "realtime", "audio" to obj("input" to obj("turn_detection" to
                    obj("type" to "server_vad", "interrupt_response" to true))))))
        }
    }

    private fun dispatch(block: () -> Unit) {
        main.post { if (!closed) try { block() } catch (_: Exception) { fail() } }
    }

    private fun connected() {
        if (ready) return
        ready = true
        val rate = if (cfg.link == Link.OPENAI) 24000 else 16000
        detector = Extensions.detector?.invoke(rate, cfg.options.heavyWake)
        audio.start()
        wake()
        audio.capture(rate, { sending || detector != null }) { frame ->
            if (!sending) {
                if (detector?.hit(frame) == true) dispatch { if (!sending) wake("offline") }
            } else if (!closed && ws.queueSize() < 96000) {
                when (cfg.link) {
                    Link.HUB -> if (!ws.send((byteArrayOf(1) + frame).toByteString())) fail()
                    Link.OPENAI -> send(obj("type" to "input_audio_buffer.append",
                        "audio" to Base64.encodeToString(frame, Base64.NO_WRAP)))
                    Link.GEMINI -> send(obj("realtimeInput" to obj("audio" to obj(
                        "mimeType" to "audio/pcm;rate=16000",
                        "data" to Base64.encodeToString(frame, Base64.NO_WRAP)))))
                }
            }
        }
        main.post(tick)
    }

    private val tick = object : Runnable {
        var next = 0L
        override fun run() {
            if (closed) return
            val now = elapsedRealtime()
            if (hub && now >= next) {
                send(obj("v" to 1, "type" to "ping", "ts" to System.currentTimeMillis()))
                next = now + 20000
            }
            if (sending && now - last >= 60000) {
                sending = false
                if (cfg.link == Link.GEMINI) send(obj("realtimeInput" to obj("audioStreamEnd" to true)))
                face(Face.IDLE)
            }
            main.postDelayed(this, 1000)
        }
    }

    fun wake(source: String = "manual") {
        if (!ready || closed) return
        audio.flush()
        muted = false
        last = elapsedRealtime()
        if (hub) send(wire.wake(source))
        sending = true
        face(Face.LISTENING)
    }

    fun interrupt() {
        if (!ready || closed) return
        muted = true
        audio.flush()
        if (hub) send(wire.event("barge_in").put("reason", "user_speech"))
        if (cfg.link == Link.OPENAI && current == Face.SPEAKING) send(obj("type" to "response.cancel"))
        face(Face.LISTENING)
    }

    fun telemetry(present: Boolean, percent: Int, temp: Int?, charging: Boolean) {
        if (!hub || !ready) return
        val payload = obj(
            "type" to "device_telemetry",
            "v" to 1,
            "battery_present" to present,
            "charging" to charging,
            "uptime_s" to elapsedRealtime() / 1000
        )
        if (present && percent >= 0) payload.put("battery_pct", percent)
        if (present && temp != null) payload.put("temp_c", temp / 10.0)
        send(payload)
    }

    fun action(card: Card, approve: Boolean, code: String) {
        require(hub && ready && !closed)
        send(card.decide(approve, code, elapsedRealtime()))
    }

    fun image(jpeg: ByteArray) {
        if (hub && ready && cfg.options.vision && jpeg.size <= 180000)
            send(wire.event("vision_frame").put("mime", "image/jpeg").put("trigger", "user")
                .put("data_b64", Base64.encodeToString(jpeg, Base64.NO_WRAP)))
    }

    private fun play(data: ByteArray) {
        if (muted || !ready) return
        last = elapsedRealtime()
        audio.play(data)
        face(Face.SPEAKING)
    }

    private fun hubMessage(m: JSONObject) {
        if (!ready) {
            require(m.getString("type") == "welcome" && m.getString("accepted_codec") == "pcm_s16le")
            wire.dnd = m.opt("dnd_active") != false
            m.optJSONArray("urgent_sources")?.let { list ->
                wire.urgent = (0 until list.length()).map { list.getString(it) }.toSet()
            }
            connected()
            return
        }
        when (m.getString("type")) {
            "avatar_state" -> {
                wire.avatar(m.getString("state"))
                face(wire.state)
                if (current == Face.IDLE) sending = false
                if (current == Face.SPEAKING && !wire.dnd) muted = false
            }
            "tts_stop" -> if (m.optString("turn_id", wire.turn) == wire.turn &&
                m.optString("session_id", wire.session) == wire.session) {
                audio.flush()
                muted = true
                face(Face.LISTENING)
            }
            "ui_card" -> display(Card(m, elapsedRealtime()))
            "proactive_push" -> {
                val speak = wire.push(m) ?: return
                muted = !speak
                if (muted) audio.flush() else face(Face.ALERT)
                val card = m.optJSONObject("card") ?: obj("body" to m.optString("speak_text"))
                display(Card(card, elapsedRealtime()))
            }
        }
    }

    override fun onMessage(webSocket: WebSocket, bytes: ByteString) {
        cfg.link.liveJson(bytes)?.let { return onMessage(webSocket, it) }
        if (hub && bytes.size == 641 && bytes[0].toInt() == 2)
            dispatch { play(bytes.substring(1).toByteArray()) }
    }

    override fun onMessage(webSocket: WebSocket, text: String) = dispatch {
        val m = JSONObject(text)
        require(!m.has("error"))
        if (hub) hubMessage(m)
        else if (cfg.link == Link.OPENAI) {
            when (m.getString("type")) {
                "session.updated" -> connected()
                "input_audio_buffer.speech_started" -> {
                    audio.flush(); muted = true; last = elapsedRealtime(); face(Face.LISTENING)
                }
                "input_audio_buffer.speech_stopped" -> face(Face.THINKING)
                "response.created" -> muted = false
                "response.output_audio.delta" -> play(Base64.decode(m.getString("delta"), Base64.DEFAULT))
                "response.done" -> face(Face.LISTENING)
            }
        } else if (m.has("setupComplete")) connected()
        else m.optJSONObject("serverContent")?.let { content ->
            if (content.optBoolean("interrupted")) {
                audio.flush(); muted = false; face(Face.LISTENING)
            }
            content.optJSONObject("modelTurn")?.optJSONArray("parts")?.let { parts ->
                for (i in 0 until parts.length()) {
                    val blob = parts.getJSONObject(i).optJSONObject("inlineData") ?: continue
                    if (blob.optString("mimeType").startsWith("audio/pcm"))
                        play(Base64.decode(blob.getString("data"), Base64.DEFAULT))
                }
            }
            if (content.optBoolean("turnComplete")) { muted = false; face(Face.LISTENING) }
        }
    }

    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) { fail() }
    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) { fail() }

    fun close() {
        closed = true
        sending = false
        main.removeCallbacksAndMessages(null)
        if (::ws.isInitialized) ws.cancel()
        audio.close()
        client.dispatcher.executorService.shutdown()
    }
}
