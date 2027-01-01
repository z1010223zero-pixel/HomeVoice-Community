package community.gadget

import okio.ByteString.Companion.toByteString
import org.junit.Assert.*
import org.junit.Test

class SessionPolicyTest {
    @Test fun liveTranscriptAndPcmStayOnSeparatePaths() {
        val transcript = """{"serverContent":{"outputTranscription":{"text":"客厅 🔊"}}}"""
        val json = transcript.toByteArray().toByteString()
        assertEquals(transcript, Link.GEMINI.liveJson(json))
        assertNull(Link.HUB.liveJson(json))
        assertNull(Link.OPENAI.liveJson(json))

        // A Hub downlink has a direction byte followed by 20 ms of PCM16.
        val pcm = ByteArray(641) { it.toByte() }
        pcm[0] = 2
        json.toByteArray().copyInto(pcm, destinationOffset = 1)
        assertNull(Link.HUB.liveJson(pcm.toByteString()))
        assertNull(Link.HUB.liveJson(pcm.toByteString(1, 640)))
    }

    @Test fun manualReconnectBuildsIndependentHubRequests() {
        fun request(key: String) = Connection(Link.HUB, key, "wss://hub.invalid/v1/gadget/ws",
            "desk", "study", Budget(true, false, false)).request()

        val first = request("first")
        assertTrue(runCatching { request("") }.exceptionOrNull() is IllegalArgumentException)
        val second = request("second")
        assertEquals(listOf("Bearer first"), first.headers("Authorization"))
        assertEquals(listOf("Bearer second"), second.headers("Authorization"))
        assertNull(second.header("x-goog-api-key"))
    }

    @Test fun heatWarningAndBudgetRecoverWithoutEnablingDisabledFeatures() {
        val preferences = Budget(true, false, true)
        val disabled = Budget(false, false, false)
        for ((temperature, hot) in listOf(419 to false, 420 to true, 451 to true, 419 to false)) {
            val warning = alarm(60, temperature, plugged = false)
            assertEquals(hot, warning.isNotEmpty())
            assertEquals(if (hot) disabled else preferences, preferences.limited(hot))
        }
        assertEquals("", alarm(60, 451, plugged = false, present = false))
        assertEquals("", alarm(60, null, plugged = false))
        assertEquals(alarm(60, 420, false), alarm(100, 420, true))
        assertNotEquals(alarm(100, 419, true), alarm(100, 420, true))
    }
}
