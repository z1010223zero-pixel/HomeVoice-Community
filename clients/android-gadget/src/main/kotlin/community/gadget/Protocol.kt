package community.gadget

import org.json.JSONObject
import org.json.JSONArray
import java.util.UUID

enum class Link { OPENAI, GEMINI, HUB }
enum class Face { IDLE, LISTENING, THINKING, SPEAKING, ALERT }

data class Budget(val animation: Boolean, val vision: Boolean, val heavyWake: Boolean) {
    fun limited(low: Boolean) = if (low) Budget(false, false, false) else this
}

fun normalizeCertPin(raw: String): String {
    if (raw.trim().isEmpty()) return ""
    val clean = raw.replace(":", "").replace(" ", "").trim().uppercase(java.util.Locale.ROOT)
    require(clean.length == 64 && clean.all { it in '0'..'9' || it in 'A'..'F' }) {
        "invalid SHA-256 fingerprint"
    }
    return clean
}

fun batteryStatus(present: Boolean, percent: Int, tempTenths: Int?): String {
    if (!present || percent < 0) return "无电池传感器"
    val tempText = if (tempTenths == null) "温度未知" else "${tempTenths / 10.0}°C"
    return "$percent% · $tempText"
}

fun alarm(percent: Int, tempTenths: Int?, plugged: Boolean, present: Boolean = true) = when {
    !present || percent < 0 -> ""
    tempTenths != null && tempTenths >= 420 -> "温度偏高 · 暂停充电并检查设备"
    plugged && percent >= 100 -> "电量已满 · 请检查长期供电"
    else -> ""
}

fun interface WakeDetector {
    // PCM16 little-endian. Process locally. Do not retain the buffer.
    fun hit(frame: ByteArray): Boolean
}

object Extensions {
    var detector: ((Int, Boolean) -> WakeDetector)? = null
}

fun obj(vararg fields: Pair<String, Any>) = JSONObject().apply {
    fields.forEach { (key, value) -> put(key, value) }
}

private const val MAX_HUB_BYTES = 1024 * 1024

private fun parseHubObject(text: String): JSONObject {
    require(text.length <= MAX_HUB_BYTES && text.toByteArray().size <= MAX_HUB_BYTES)
    // Bound recursion before JSONTokener, which also treats NUL as end of input.
    var depth = 0
    var quoted = false
    var escaped = false
    for (c in text) {
        require(c >= ' ' || (!quoted && c in "\t\r\n"))
        when {
            escaped -> escaped = false
            quoted && c == '\\' -> escaped = true
            c == '"' -> quoted = !quoted
            quoted -> continue
            c == '{' || c == '[' -> require(++depth <= 64)
            c == '}' || c == ']' -> require(--depth >= 0)
            c == '\'' || c == '/' || c == '#' -> error("invalid JSON")
        }
    }
    require(depth == 0 && !quoted)
    try {
        val parser = org.json.JSONTokener(text)
        val message = parser.nextValue() as? JSONObject ?: error("expected object")
        require(parser.nextClean() == 0.toChar())
        return message
    } catch (_: org.json.JSONException) {
        // Android's parser exceptions may include the complete frame.
        throw IllegalArgumentException("invalid Hub JSON")
    }
}

private fun JSONObject.id(key: String) =
    requireNotNull((opt(key) as? String)?.takeIf { it.isNotBlank() })

private fun JSONObject.confirmActions(): Set<String> {
    id("card_id")
    val confirm = id("confirm_id")
    val actions = requireNotNull(optJSONArray("actions"))
    require(actions.length() in 1..2)
    val buttons = mutableSetOf<String>()
    for (i in 0 until actions.length()) {
        val action = requireNotNull(actions.optJSONObject(i))
        val button = action.id("id")
        require(button == "approve" || button == "reject")
        require(buttons.add(button))
        require(!action.has("confirm_id") || action.opt("confirm_id") == confirm)
        require(!action.has("requires_code") || action.opt("requires_code") is Boolean)
    }
    return buttons
}

private fun JSONObject.validateCard(nested: Boolean) {
    id("card_id")
    val kind = id("kind")
    require(opt("title") is String && opt("body") is String)
    require((opt("ttl_s") as? Int) in 1..86400)
    if (kind.trim().equals("confirm_tier2", ignoreCase = true)) {
        require(!nested && kind == "confirm_tier2")
        confirmActions()
    } else {
        require(!has("confirm_id") && (!has("actions") || optJSONArray("actions")?.length() == 0))
    }
}

class Wire(val id: String, val room: String) {
    var state = Face.IDLE
    var session = UUID.randomUUID().toString()
    var turn = ""
    var dnd = true
    var urgent = emptySet<String>()
    private val seen = LinkedHashSet<String>()

    private var sequence = -1L
    private var awaitingStop = false

    // Hub v1 permits unsequenced events. Only advance the cursor after validation.
    internal fun receive(text: String): JSONObject? {
        val m = parseHubObject(text)
        require(!m.has("error") && m.opt("v") == 1)
        val type = m.id("type")
        val stop = type == "tts_stop"
        if ((stop || m.has("session_id")) && m.id("session_id") != session) return null
        if ((stop || m.has("turn_id")) && m.id("turn_id") != turn) return null
        val seq = if (m.has("seq")) {
            val n = m.opt("seq")
            require(n is Int || n is Long)
            (n as Number).toLong().also { require(it >= 0) }
        } else null
        if (seq != null && seq <= sequence) return null
        when (type) {
            "welcome" -> {
                require(m.opt("accepted_codec") == "pcm_s16le")
                require(!m.has("dnd_active") || m.opt("dnd_active") is Boolean)
                if (m.has("urgent_sources")) {
                    val sources = requireNotNull(m.optJSONArray("urgent_sources"))
                    for (i in 0 until sources.length()) require(sources.opt(i) is String)
                }
            }
            "avatar_state" -> require(Face.values().any { it.name.lowercase() == m.opt("state") })
            "tts_stop" -> Unit
            "ui_card" -> m.validateCard(false)
            "proactive_push" -> {
                m.id("push_id")
                m.id("source_agent")
                require(m.id("priority") in setOf("low", "normal", "urgent"))
                require(m.opt("respect_dnd") is Boolean && m.opt("speak_text") is String)
                if (m.has("card")) requireNotNull(m.optJSONObject("card")).validateCard(true)
            }
            else -> return null
        }
        // Ignored speaking updates must not consume the pending stop's sequence.
        if (awaitingStop && type == "avatar_state" && m.opt("state") == "speaking") return null
        if (type == "proactive_push" && "push:" + m.id("push_id") in seen) return null
        if (m.has("event_id") && !remember("event:" + m.id("event_id"))) return null
        if (type == "ui_card" && m.has("confirm_id") && !remember("confirm:" + m.id("confirm_id"))) return null
        if (seq != null) sequence = seq
        if (stop) awaitingStop = false
        return m
    }

    private fun remember(key: String): Boolean {
        if (!seen.add(key)) return false
        if (seen.size > 128) seen.remove(seen.first())
        return true
    }

    fun hello(aec: Boolean, camera: Boolean) = obj(
        "v" to 1, "type" to "hello", "device_type" to "android_kiosk",
        "device_id" to id, "room" to room, "fw_version" to "0.1",
        "audio" to obj("codec" to "pcm_s16le", "sample_rate" to 16000,
                       "channels" to 1, "frame_ms" to 20),
        "capabilities" to obj("audio_in" to true, "audio_out" to true,
            "hardware_aec" to aec, "screen" to true, "camera" to camera,
            "ir_blaster" to false, "local_mcp_tools" to JSONArray(),
            "proactive_push" to true, "battery_monitor" to true))

    fun event(type: String) = obj("v" to 1, "type" to type,
        "session_id" to session, "turn_id" to turn)

    fun wake(keyword: String): JSONObject {
        sequence = -1L
        awaitingStop = false
        turn = UUID.randomUUID().toString()
        state = Face.LISTENING
        return event("wake_detected").put("keyword", keyword).put("confidence", 1.0)
    }

    fun bargeIn(): JSONObject {
        awaitingStop = true
        state = Face.LISTENING
        return event("barge_in").put("reason", "user_speech")
    }

    fun avatar(value: String) {
        state = Face.valueOf(value.uppercase())
    }

    fun push(p: JSONObject): Boolean? {
        if (!remember("push:" + p.id("push_id"))) return null
        val bypass = p.optString("priority") == "urgent" &&
            p.opt("respect_dnd") == false && (p.opt("source_agent") as? String) in urgent
        return !dnd || bypass
    }
}

class Card(val data: JSONObject, now: Long) {
    val expires = now + data.optLong("ttl_s", 60).coerceIn(0, 60) * 1000L
    private var used = false
    fun allows(button: String): Boolean {
        return data.opt("kind") == "confirm_tier2" &&
            runCatching { button in data.confirmActions() }.getOrDefault(false)
    }

    @Synchronized fun decide(approve: Boolean, code: String, now: Long): JSONObject {
        require(!used && now < expires && code.isNotBlank())
        require(allows(if (approve) "approve" else "reject"))
        used = true
        return obj("v" to 1, "type" to "ui_action", "card_id" to data.getString("card_id"),
            "action" to "tier2_confirm", "confirm_id" to data.getString("confirm_id"),
            "approve" to approve, "code" to code)
    }
}
