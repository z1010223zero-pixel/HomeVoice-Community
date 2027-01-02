package community.gadget

import android.app.*
import android.content.*
import android.os.*
import android.os.SystemClock.elapsedRealtime
import java.io.File

internal class VoiceState {
    val reconnect = ReconnectBackoff()
    var card: Card? = null
        set(value) { field = if (running) value else null }
    var face = Face.IDLE
        private set
    var note = "请选择模式并连接"
        private set
    var starts = 0
        private set
    var failures = 0
        private set
    private var running = false

    fun begin() {
        running = true
        starts++
        card = null
        face = Face.IDLE
        note = "连接中"
    }

    fun connected(next: Face) {
        if (!running) return
        reconnect.reset()
        face = next
        note = "已连接"
    }

    fun stop(failureAt: Long? = null) {
        if (!running) return
        running = false
        card = null
        face = Face.IDLE
        if (failureAt == null) {
            note = "已停止"
        } else {
            reconnect.failed(failureAt)
            failures++
            note = "连接或音频异常 · 请检查配置并重连"
        }
    }
}

object Station {
    internal val voice = VoiceState()
    internal val reconnect get() = voice.reconnect
    var card by voice::card
    val face get() = voice.face
    val note get() = voice.note
    var pending: Connection? = null
    var active: Session? = null
    var bootRestored = false
    var hasBattery = false
    var pct = -1
    var temp: Int? = null
    var plugged = false
    val since = elapsedRealtime()
    private val cpu = android.os.Process.getElapsedCpuTime()

    fun diagnostics(): String {
        val duration = (elapsedRealtime() - since).coerceAtLeast(1)
        val rss = runCatching {
            File("/proc/self/status").useLines { lines ->
                lines.first { it.startsWith("VmRSS:") }.substringAfter(':').trim()
            }
        }.getOrDefault("未测")
        val usage = (android.os.Process.getElapsedCpuTime() - cpu) * 100.0 / duration
        return listOf(
            "1 进程观察 ${duration / 1000}s · 7×24 待测",
            "2 低功耗唤醒 1m/2m 待测",
            "3 重启恢复入口 ${if (bootRestored) "已打开" else "待测"}",
            "4 AEC ${active?.aec ?: "未连接"} · 打断延迟待测",
            "5 会话启动 ${voice.starts} · 异常 ${voice.failures} · 20轮切换待测",
            "6 ${batteryStatus(hasBattery, pct, temp)} · 插电 $plugged · 每小时变化待测",
            "7 RSS $rss · 进程均值 %.1f%% 单核 · 空闲基线待测".format(usage),
            "8 API ${Build.VERSION.SDK_INT} · ROM 保活待测"
        ).joinToString("\n")
    }
}

private fun Context.notice(text: String, boot: Boolean = false): Notification {
    val channel = "gadget"
    getSystemService(NotificationManager::class.java).createNotificationChannel(
        NotificationChannel(channel, "HomeVoice", NotificationManager.IMPORTANCE_LOW))
    val intent = Intent(this, Kiosk::class.java).putExtra("resume", boot)
    val tap = PendingIntent.getActivity(this, if (boot) 1 else 0, intent,
        PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT)
    val builder = Notification.Builder(this, channel).setContentTitle("HomeVoice")
        .setSmallIcon(android.R.drawable.ic_btn_speak_now).setContentText(text)
        .setContentIntent(tap).setAutoCancel(boot)
    if (!boot) builder.addAction(Notification.Action.Builder(null, "结束",
        PendingIntent.getService(this, 2, Intent(this, VoiceService::class.java).setAction("stop"),
            PendingIntent.FLAG_IMMUTABLE)).build())
    return builder.build()
}

class Boot : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action == Intent.ACTION_BOOT_COMPLETED &&
            context.getSharedPreferences("ui", 0).getBoolean("boot", false)) {
            runCatching { context.getSystemService(NotificationManager::class.java)
                .notify(2, context.notice("点按恢复桌面并重新连接", true)) }
        }
    }
}

class VoiceService : Service() {
    private val timer = Handler(Looper.getMainLooper())
    override fun onBind(intent: Intent?) = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val cfg = Station.pending
        Station.pending = null
        if (intent?.action == "stop") {
            stopSelf()
            return START_NOT_STICKY
        }
        if (cfg == null) {
            if (Station.active == null) stopSelf(startId)
            return START_NOT_STICKY
        }
        closeSession()
        Station.voice.begin()
        try {
            startForeground(1, notice("麦克风会话运行中 · 点按查看"))
            val session = Session(cfg, Station.voice::connected, { Station.card = it }, ::failed)
            Station.active = session
            session.start()
            timer.post(monitor)
        } catch (_: Exception) { failed() }
        return START_NOT_STICKY
    }

    private val monitor = object : Runnable {
        override fun run() {
            battery()
            Station.active?.telemetry(Station.hasBattery, Station.pct, Station.temp, Station.plugged)
            timer.postDelayed(this, 60000)
        }
    }

    private fun closeSession() {
        timer.removeCallbacksAndMessages(null)
        Station.active?.close()
        Station.active = null
    }

    private fun failed() {
        closeSession()
        Station.voice.stop(elapsedRealtime())
        stopSelf()
    }

    override fun onDestroy() {
        closeSession()
        Station.voice.stop()
        super.onDestroy()
    }
}

internal fun batteryPercent(present: Boolean, level: Int, scale: Int): Int =
    if (!present || level < 0 || scale <= 0) -1
    else (level * 100L / scale).coerceAtMost(100).toInt()

fun Context.battery() {
    val b = registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED)) ?: run {
        Station.hasBattery = false
        Station.pct = -1
        Station.temp = null
        Station.plugged = false
        return
    }
    val present = b.getBooleanExtra(BatteryManager.EXTRA_PRESENT, true)
    val level = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1)
    val scale = b.getIntExtra(BatteryManager.EXTRA_SCALE, -1)
    val rawTemp = b.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, Int.MIN_VALUE)
    val percent = batteryPercent(present, level, scale)
    if (percent < 0) {
        Station.hasBattery = false
        Station.pct = -1
        Station.temp = null
        Station.plugged = false
        return
    }
    Station.hasBattery = true
    Station.pct = percent
    Station.temp = if (rawTemp == Int.MIN_VALUE) null else rawTemp
    Station.plugged = b.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) != 0
}
