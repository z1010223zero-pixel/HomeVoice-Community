package community.gadget

import android.annotation.SuppressLint
import android.media.*
import android.media.audiofx.AcousticEchoCanceler
import java.util.concurrent.ArrayBlockingQueue
import kotlin.concurrent.thread

private const val MAX_PCM_BYTES = 262144

internal fun pcmRate(requested: Int) = requested.coerceIn(16000, 24000)

// At least five 20 ms mono PCM16 frames, at most the playback chunk limit.
internal fun pcmBuffer(rate: Int, minimum: Int): Int {
    require(minimum > 0)
    return (minimum.coerceIn(pcmRate(rate) / 5, MAX_PCM_BYTES) + 1) and -2
}

class Audio(rate: Int, private val fail: () -> Unit) {
    private val rate = pcmRate(rate)
    internal val queued get() = out.size
    private val out = ArrayBlockingQueue<Pair<Long, ByteArray>>(256)
    private val lock = Any()
    @Volatile private var active = true
    @Volatile private var epoch = 0L
    @Volatile var aec = false
    private var player: AudioTrack? = null

    fun start() {
        thread(name = "gadget-output") {
            var track: AudioTrack? = null
            try {
                val channel = AudioFormat.CHANNEL_OUT_MONO
                val size = AudioTrack.getMinBufferSize(rate, channel, AudioFormat.ENCODING_PCM_16BIT)
                track = AudioTrack.Builder()
                    .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION).build())
                    .setAudioFormat(AudioFormat.Builder().setSampleRate(rate).setChannelMask(channel)
                        .setEncoding(AudioFormat.ENCODING_PCM_16BIT).build())
                    .setBufferSizeInBytes(pcmBuffer(rate, size)).build()
                synchronized(lock) {
                    if (!active) return@thread
                    player = track
                    track.play()
                }
                while (active) {
                    val (generation, bytes) = out.poll(100, java.util.concurrent.TimeUnit.MILLISECONDS) ?: continue
                    var offset = 0
                    while (active && generation == epoch && offset < bytes.size) {
                        val n = synchronized(lock) {
                            if (generation != epoch) 0
                            else track.write(bytes, offset, bytes.size - offset, AudioTrack.WRITE_NON_BLOCKING)
                        }
                        check(n >= 0)
                        if (n == 0) Thread.sleep(4)
                        offset += n
                    }
                }
            } catch (_: Exception) {
                if (active) fail()
            } finally {
                synchronized(lock) { player = null; track?.release() }
            }
        }
    }

    // Keep epoch selection and admission atomic with flush and close.
    fun play(bytes: ByteArray): Boolean = synchronized(lock) {
        if (!active || bytes.isEmpty() || bytes.size > MAX_PCM_BYTES || bytes.size % 2 != 0) return false
        val item = epoch to bytes
        if (out.offer(item)) return true
        out.poll()
        out.offer(item)
    }

    fun flush() = synchronized(lock) {
        epoch++
        out.clear()
        player?.run { pause(); flush(); if (active) play() }
    }

    fun close() = synchronized(lock) {
        if (!active) return@synchronized
        active = false
        flush()
    }

    @SuppressLint("MissingPermission")
    fun capture(sampleRate: Int, needed: () -> Boolean, frame: (ByteArray) -> Unit) {
        thread(name = "gadget-input") {
            while (active) {
                if (!needed()) { Thread.sleep(100); continue }
                captureUntilIdle(pcmRate(sampleRate), needed, frame)
            }
        }
    }

    @SuppressLint("MissingPermission")
    private fun captureUntilIdle(sampleRate: Int, needed: () -> Boolean, frame: (ByteArray) -> Unit) {
        var record: AudioRecord? = null
        var effect: AcousticEchoCanceler? = null
        try {
            val bytes = ByteArray(sampleRate / 25)
            val min = AudioRecord.getMinBufferSize(sampleRate, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT)
            require(min > 0)
            record = AudioRecord(MediaRecorder.AudioSource.VOICE_COMMUNICATION, sampleRate,
                AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, pcmBuffer(sampleRate, min))
            effect = runCatching { AcousticEchoCanceler.create(record.audioSessionId)?.apply {
                enabled = true
            } }.getOrNull()
            aec = effect?.enabled == true
            record.startRecording()
            var used = 0
            while (active && needed()) {
                val n = record.read(bytes, used, bytes.size - used)
                check(n > 0)
                used += n
                if (used == bytes.size) {
                    if (active) frame(bytes)
                    used = 0
                }
            }
        } catch (_: Exception) {
            if (active) fail()
        } finally {
            effect?.release()
            record?.release()
            aec = false
        }
    }
}
