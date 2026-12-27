package systems.bake.rook.probe

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.annotation.SuppressLint
import android.app.Activity
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import android.os.Bundle
import android.os.SystemClock
import android.util.Log
import android.view.KeyEvent
import android.view.accessibility.AccessibilityEvent
import android.widget.TextView
import java.io.DataOutputStream
import java.io.File
import java.io.FileOutputStream
import kotlin.concurrent.thread
import kotlin.math.abs

/**
 * What a TV box's remote gives an ordinary app: an accessibility service, as Rook's own is, that writes to the
 * log (tag RookProbe) and swallows nothing. Over adb, with any app in front:
 *
 *     adb logcat -s RookProbe
 *     am broadcast -a rook.probe.keys --ez on true      log every key it is shown, and how late it is shown it
 *     am broadcast -a rook.probe.mic                    the microphones, then 5 s from each source as a WAV
 *
 * [Screen] logs the keys that reach the app in front, and how late: compare it with the key filter on and off.
 */
class Probe : AccessibilityService() {
    private val told = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            when (intent.action) {
                KEYS -> filter(intent.getBooleanExtra("on", true))
                MIC -> thread { mic() }
            }
        }
    }

    override fun onServiceConnected() {
        val on = IntentFilter().apply { addAction(KEYS); addAction(MIC) }
        if (Build.VERSION.SDK_INT >= 33) registerReceiver(told, on, RECEIVER_EXPORTED) else registerReceiver(told, on)
        say("ready")
    }

    override fun onDestroy() {
        unregisterReceiver(told)
        super.onDestroy()
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent) = say("in front: ${event.packageName}")
    override fun onInterrupt() {}

    private fun filter(on: Boolean) {
        val key = AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
        serviceInfo = serviceInfo.apply { flags = if (on) flags or key else flags and key.inv() }
        say("key filter ${if (on) "on" else "off"}")
    }

    override fun onKeyEvent(event: KeyEvent): Boolean {
        say("filter saw ${named(event)}")
        return false
    }

    @SuppressLint("MissingPermission")
    private fun mic() {
        val audio = getSystemService(AudioManager::class.java)
        val inputs = audio.getDevices(AudioManager.GET_DEVICES_INPUTS)
        say("${inputs.size} microphones: " + inputs.joinToString { "${it.productName} (type ${it.type}, ${it.sampleRates.joinToString("/")} Hz)" })
        for ((name, source) in listOf("voice_recognition" to MediaRecorder.AudioSource.VOICE_RECOGNITION, "mic" to MediaRecorder.AudioSource.MIC)) {
            try { record(name, source) } catch (e: Exception) { say("$name: $e") }
        }
        say("microphone done")
    }

    @SuppressLint("MissingPermission")
    private fun record(name: String, source: Int) {
        val rate = 16_000
        val from = AudioRecord(source, rate, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT, rate)
        try {
            if (from.state != AudioRecord.STATE_INITIALIZED) return say("$name: could not be opened")
            say("$name: talk now")
            from.startRecording()
            val pcm = ByteArray(rate * 2 * 5)
            var at = 0
            while (at < pcm.size) {
                val n = from.read(pcm, at, pcm.size - at)
                if (n <= 0) return say("$name: stopped after ${at / 2 / rate.toFloat()} s ($n)")
                at += n
            }
            val loudest = (0 until pcm.size step 2).maxOf { abs((pcm[it + 1].toInt() shl 8) or (pcm[it].toInt() and 0xff)) }
            val silenced = if (Build.VERSION.SDK_INT >= 29) from.activeRecordingConfiguration?.isClientSilenced else null
            val file = File(getExternalFilesDir(null), "$name.wav")
            DataOutputStream(FileOutputStream(file)).use { out ->
                fun int(n: Int) = out.writeInt(Integer.reverseBytes(n))
                fun short(n: Int) = out.writeShort(java.lang.Short.reverseBytes(n.toShort()).toInt())
                out.writeBytes("RIFF"); int(36 + pcm.size); out.writeBytes("WAVEfmt "); int(16); short(1); short(1)
                int(rate); int(rate * 2); short(2); short(16); out.writeBytes("data"); int(pcm.size); out.write(pcm)
            }
            say("$name: loudest $loudest of 32767, from ${from.routedDevice?.productName} (type ${from.routedDevice?.type}), " +
                "silenced by Android: $silenced, $file")
        } finally {
            from.release()
        }
    }

    companion object {
        private const val KEYS = "rook.probe.keys"
        private const val MIC = "rook.probe.mic"
        fun say(line: String) { Log.i("RookProbe", line) }
        fun named(event: KeyEvent) = "${KeyEvent.keyCodeToString(event.keyCode)} ${if (event.action == KeyEvent.ACTION_DOWN) "down" else "up"}" +
            " (code ${event.keyCode}, scan ${event.scanCode}, repeat ${event.repeatCount}, from ${event.device?.name}), " +
            "${SystemClock.uptimeMillis() - event.eventTime} ms late"
    }
}

/** The keys that reach the app in front. Back leaves it. */
class Screen : Activity() {
    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        setContentView(TextView(this).apply { textSize = 24f; text = "Rook probe: press each button of the remote" })
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        Probe.say("screen got ${Probe.named(event)}")
        return super.dispatchKeyEvent(event)
    }
}
