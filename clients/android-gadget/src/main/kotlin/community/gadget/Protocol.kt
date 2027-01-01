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

class Wire(val id: String, val room: String) {
    var state = Face.IDLE
    var session = UUID.randomUUID().toString()
    var turn = ""
    var dnd = true
    var urgent = emptySet<String>()
    private val seen = LinkedHashSet<String>()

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
        turn = UUID.randomUUID().toString()
        state = Face.LISTENING
        return event("wake_detected").put("keyword", keyword).put("confidence", 1.0)
    }

    fun bargeIn(): JSONObject {
        state = Face.LISTENING
        return event("barge_in").put("reason", "user_speech")
    }

    fun avatar(value: String) {
        state = Face.valueOf(value.uppercase())
    }

    fun push(p: JSONObject): Boolean? {
        if (!seen.add(p.getString("push_id"))) return null
        if (seen.size > 128) seen.remove(seen.first())
        val bypass = p.optString("priority") == "urgent" &&
            p.opt("respect_dnd") == false && p.optString("source_agent") in urgent
        return !dnd || bypass
    }
}

class Card(val data: JSONObject, now: Long) {
    val expires = now + data.optLong("ttl_s", 60).coerceIn(0, 60) * 1000L
    private var used = false
    fun allows(button: String): Boolean {
        val actions = data.optJSONArray("actions") ?: return false
        return data.optString("kind") == "confirm_tier2" &&
            data.optString("card_id").isNotBlank() && data.optString("confirm_id").isNotBlank() &&
            (0 until actions.length()).any { actions.optJSONObject(it)?.optString("id") == button }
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
