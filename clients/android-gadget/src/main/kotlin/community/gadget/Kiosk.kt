package community.gadget

import android.Manifest
import android.app.*
import android.content.*
import android.content.pm.PackageManager
import android.graphics.*
import android.os.*
import android.text.InputType
import android.view.*
import android.widget.*
import java.util.UUID

internal fun Budget.kioskBudget(lowPower: Boolean, lowRam: Boolean, present: Boolean, temp: Int?) =
    limited(lowPower || lowRam || (present && temp != null && temp >= 420))

internal class KioskBattery {
    private var temperature: Int? = null
    private var full = false

    fun update(present: Boolean, pct: Int, temp: Int?, plugged: Boolean) {
        // Enter immediately, recover at 41°C / 98% to avoid sensor chatter.
        temperature = when {
            !present || temp == null -> null
            (temperature ?: 0) >= 420 && temp in 411..419 -> 420
            else -> temp
        }
        full = present && plugged && (pct >= 100 || (full && pct > 98))
    }

    fun budget(prefs: Budget, lowPower: Boolean, lowRam: Boolean) =
        prefs.kioskBudget(lowPower, lowRam, temperature != null, temperature)

    fun warning() = alarm(if (full) 100 else 0, temperature, full)
}

class Kiosk : Activity() {
    private val batteryPolicy = KioskBattery()
    private val prefs by lazy { getSharedPreferences("ui", 0) }
    private val timer = Handler(Looper.getMainLooper())
    private lateinit var root: LinearLayout
    private lateinit var status: TextView
    private lateinit var avatar: TextView
    private lateinit var warning: TextView
    private lateinit var panel: LinearLayout
    private lateinit var start: Button
    private var waiting: Connection? = null
    private var capture: Snapshot? = null
    private var shown: Card? = null
    private var revision = 0
    private var allowImage = false

    private fun dp(n: Int) = (resources.displayMetrics.density * n).toInt()
    private fun label(value: String, size: Int = 17) = TextView(this).apply {
        text = value
        textSize = size.toFloat()
        gravity = Gravity.CENTER
        setTextColor(Color.rgb(202, 235, 223))
        setPadding(0, dp(6), 0, dp(6))
    }
    private fun button(value: String, action: () -> Unit) = Button(this).apply {
        text = value
        setOnClickListener { action() }
        isAllCaps = false
    }
    private fun row(vararg views: View) {
        root.addView(LinearLayout(this).apply {
            for (child in views) addView(child, LinearLayout.LayoutParams(0, -2, 1f))
        })
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Station.bootRestored = Station.bootRestored || intent.getBooleanExtra("resume", false)
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON or WindowManager.LayoutParams.FLAG_SECURE)
        window.attributes = window.attributes.apply { screenBrightness = .14f }
        window.decorView.systemUiVisibility = View.SYSTEM_UI_FLAG_FULLSCREEN or
            View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
        root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER
            setPadding(dp(18), dp(32), dp(18), dp(24))
        }
        setContentView(ScrollView(this).apply {
            isFillViewport = true
            setBackgroundColor(Color.rgb(15, 26, 27))
            addView(root)
        })
        root.addView(label("H O M E V O I C E", 13))
        avatar = label("", 56)
        root.addView(avatar)
        status = label("")
        root.addView(status)
        warning = label("", 14).apply { setTextColor(Color.rgb(255, 184, 114)) }
        root.addView(warning)
        panel = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(panel)
        start = button("选择模式并连接") { setup() }
        root.addView(start)
        row(button("开始说话") { Station.active?.wake() },
            button("打断") { Station.active?.interrupt() },
            button("结束") {
                Station.pending = null
                stopService(Intent(this, VoiceService::class.java))
            })
        row(button("资源与启动") { settings() }, button("诊断") { diagnostics() },
            button("拍一帧") { requestPhoto() })
    }

    override fun onResume() { super.onResume(); timer.post(render) }
    override fun onPause() {
        timer.removeCallbacksAndMessages(null)
        capture?.close()
        capture = null
        super.onPause()
    }

    private val render = object : Runnable {
        override fun run() {
            if (revision++ % 10 == 0) battery()
            val (face, title) = when (Station.face) {
                Face.IDLE -> "◡  ◡" to "待机"
                Face.LISTENING -> "●  ●" to "聆听"
                Face.THINKING -> "·  ·" to "思考"
                Face.SPEAKING -> "◕  ◕" to "说话"
                Face.ALERT -> "◉  ◉" to "提醒"
            }
            val blink = budget().animation && revision % 12 == 0
            avatar.text = if (blink) "–  –" else face
            status.text = "$title · ${Station.note}"
            val warn = batteryPolicy.warning()
            warning.text = batteryStatus(Station.hasBattery, Station.pct, Station.temp) +
                if (warn.isNotEmpty()) "    $warn" else ""
            start.text = if (Station.active == null) "选择模式并连接" else "切换连接"
            if ((Station.card?.expires ?: Long.MAX_VALUE) <= SystemClock.elapsedRealtime()) Station.card = null
            if (shown !== Station.card) showCard(Station.card)
            timer.postDelayed(this, if (budget().animation) 400L else 1000L)
        }
    }

    private fun field(hintText: String, secret: Boolean = false) = EditText(this).apply {
        hint = hintText
        isSingleLine = true
        isSaveEnabled = false
        if (secret) {
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD
            importantForAutofill = View.IMPORTANT_FOR_AUTOFILL_NO_EXCLUDE_DESCENDANTS
        }
    }

    private fun setup() {
        val form = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        val choices = Spinner(this).apply {
            adapter = ArrayAdapter(this@Kiosk, android.R.layout.simple_spinner_dropdown_item,
                listOf("Standalone · OpenAI Realtime", "Standalone · Gemini Live", "Hub · Gadget"))
        }
        val address = field("网关 WSS 地址或 Gemini 模型名")
        val secret = field("个人 API 凭据或设备令牌", true)
        val room = field("房间标识（可选）")
        val certPin = field("自签名证书 SHA-256 指纹（可选，仅内网自签）")
        choices.onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onNothingSelected(v: AdapterView<*>) {}
            override fun onItemSelected(v: AdapterView<*>, view: View?, position: Int, id: Long) {
                secret.text.clear()
                if (position != 2) certPin.text.clear()
                address.visibility = if (position == 0) View.GONE else View.VISIBLE
                room.visibility = if (position == 2) View.VISIBLE else View.GONE
                certPin.visibility = if (position == 2) View.VISIBLE else View.GONE
                address.setText(if (position == 1) "gemini-2.0-flash-live-001" else "")
            }
        }
        listOf(choices, address, room, certPin, secret, label("凭据仅在内存中。连接后立即采音并发送给所选服务。", 14))
            .forEach { form.addView(it) }
        val dialog = AlertDialog.Builder(this).setTitle("连接方式").setView(form)
            .setNegativeButton("取消", null).setPositiveButton("连接", null).create()
        dialog.window?.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        dialog.show()
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener {
            val left = Station.reconnect.retryAt - SystemClock.elapsedRealtime()
            if (left > 0) return@setOnClickListener toast("请在 ${(left + 999) / 1000} 秒后重试")
            val id = prefs.getString("id", null) ?: UUID.randomUUID().toString().also {
                prefs.edit().putString("id", it).apply()
            }
            val pin = runCatching { normalizeCertPin(certPin.text.toString()) }.getOrElse {
                toast("证书 SHA-256 指纹须为 64 位十六进制")
                return@setOnClickListener
            }
            val cfg = Connection(Link.values()[choices.selectedItemPosition], secret.text.toString().trim(),
                address.text.toString().trim(), id, room.text.toString().ifBlank { "desk" }, budget(), pin)
            if (runCatching { cfg.request() }.isFailure || (cfg.link == Link.GEMINI && cfg.address.isBlank())) {
                toast("请检查凭据与地址，Hub 路径为 /v1/gadget/ws")
                return@setOnClickListener
            }
            secret.text.clear()
            dialog.dismiss()
            waiting = cfg
            if (granted(Manifest.permission.RECORD_AUDIO)) connect()
            else requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 1)
        }
    }

    private fun granted(name: String) = checkSelfPermission(name) == PackageManager.PERMISSION_GRANTED
    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()
    private fun connect() {
        val cfg = waiting ?: return
        waiting = null
        allowImage = cfg.link == Link.HUB && cfg.options.vision
        Station.pending = cfg
        try { startForegroundService(Intent(this, VoiceService::class.java)) }
        catch (_: Exception) { Station.pending = null; toast("请回到前台重试") }
    }

    override fun onRequestPermissionsResult(code: Int, names: Array<out String>, results: IntArray) {
        super.onRequestPermissionsResult(code, names, results)
        if (code == 1 && granted(Manifest.permission.RECORD_AUDIO)) connect()
        else if (code == 1) waiting = null
        if (code == 2 && granted(Manifest.permission.CAMERA)) toast("已授权，请再次点拍摄")
    }

    private fun showCard(card: Card?) {
        panel.removeAllViews()
        shown = card
        if (card == null) return
        panel.addView(label(card.data.optString("title")))
        panel.addView(label(card.data.optString("body"), 15))
        val code = field("单次验证码", true)
        if (card.allows("approve") || card.allows("reject")) panel.addView(code)
        for (approve in listOf(false, true)) {
            if (!card.allows(if (approve) "approve" else "reject")) continue
            panel.addView(button(if (approve) "确认执行" else "拒绝") {
                if (Station.card !== card) return@button
                runCatching {
                    requireNotNull(Station.active).action(card, approve, code.text.toString().trim())
                    Station.card = null
                    code.text.clear()
                    toast("已提交，等待网关核验")
                }.onFailure { toast("请核对验证码和卡片有效期") }
            })
        }
    }

    private fun budget(): Budget {
        batteryPolicy.update(Station.hasBattery, Station.pct, Station.temp, Station.plugged)
        val prefsBudget = Budget(prefs.getBoolean("motion", true), prefs.getBoolean("vision", false),
            prefs.getBoolean("heavy", false))
        return batteryPolicy.budget(prefsBudget, prefs.getBoolean("low", false),
            getSystemService(ActivityManager::class.java).isLowRamDevice)
    }

    private fun settings() {
        val keys = listOf("low", "motion", "vision", "heavy", "boot")
        val checks = BooleanArray(keys.size) { prefs.getBoolean(keys[it], it == 1) }
        AlertDialog.Builder(this).setTitle("资源预算 · 唤醒档位重连生效").setMultiChoiceItems(
            arrayOf("低功耗 / 低内存", "眨眼动效", "手动单帧上传", "高算力唤醒插件", "开机恢复通知"), checks
        ) { _, i, enabled ->
            prefs.edit().putBoolean(keys[i], enabled).apply()
            if (i == 4 && enabled && Build.VERSION.SDK_INT >= 33)
                requestPermissions(arrayOf(Manifest.permission.POST_NOTIFICATIONS), 3)
        }.setPositiveButton("完成", null).show()
    }

    private fun diagnostics() {
        val text = Station.diagnostics()
        AlertDialog.Builder(this).setTitle("脱敏诊断").setMessage(text)
            .setPositiveButton("复制摘要") { _, _ ->
                getSystemService(ClipboardManager::class.java).setPrimaryClip(ClipData.newPlainText("Gadget", text))
            }.setNegativeButton("关闭", null).show()
    }

    private fun requestPhoto() {
        val session = Station.active
        if (session == null || !allowImage || !budget().vision) return toast("请启用单帧并连接 Hub")
        if (!granted(Manifest.permission.CAMERA)) {
            requestPermissions(arrayOf(Manifest.permission.CAMERA), 2)
            return
        }
        AlertDialog.Builder(this).setMessage("用摄像头拍一张照片并发送到当前 Hub？")
            .setNegativeButton("取消", null).setPositiveButton("拍摄并发送") { _, _ ->
                if (session !== Station.active || !budget().vision) return@setPositiveButton
                capture?.close()
                capture = Snapshot(this) { jpeg ->
                    if (Station.active === session && budget().vision) session.image(jpeg)
                }
                runCatching { capture?.take() }.onFailure { capture?.close(); toast("摄像头不可用") }
            }.show()
    }
}
