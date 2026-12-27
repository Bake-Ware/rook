package systems.bake.rook.core.worker

import android.Manifest
import android.accessibilityservice.AccessibilityServiceInfo
import android.annotation.SuppressLint
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.os.Build
import android.util.Log
import android.view.KeyEvent
import com.chaquo.python.PyObject
import com.chaquo.python.Python
import kotlin.concurrent.thread

/**
 * Voice chat through a TV's remote: a button starts a call with the voice server, over whatever app is in front, and
 * the same button or Back ends it. A banner says Listening, Thinking or Speaking, and other audio dips meanwhile.
 * The microphone is open only during a call. rook_talk.py speaks the server's protocol; this has the button, the
 * microphone and the speaker.
 *
 * The server's address and the button are kept here, set on the TV build's screen. Until both are set
 * this does nothing: the accessibility service ([Hands]) sees the remote's keys only then (or while a button is
 * being chosen), as every key waits for it.
 */
object Talk {
    private const val TAG = "RookTalk"
    private const val UP = 16_000
    private const val DOWN = 24_000
    /** What a person moves about the TV with, so never the button. */
    private val NEEDED = setOf(KeyEvent.KEYCODE_DPAD_UP, KeyEvent.KEYCODE_DPAD_DOWN, KeyEvent.KEYCODE_DPAD_LEFT, KeyEvent.KEYCODE_DPAD_RIGHT,
        KeyEvent.KEYCODE_DPAD_CENTER, KeyEvent.KEYCODE_ENTER)
    private var held = 0                                // a key this took, until it is let go
    private var chosen: ((Int) -> Unit)? = null
    @Volatile private var call: Call? = null

    private fun prefs(context: Context) = Storage.prefs(context, "rook-talk")
    fun server(context: Context): String? = prefs(context).getString("server", null)
    fun button(context: Context): Int = prefs(context).getInt("button", 0)

    /** Whether voice chat has both its server and its button. */
    private fun ready(context: Context) = button(context) != 0 && !server(context).isNullOrBlank()

    /** The voice server's address, as http(s)://host:port; null or blank: none. */
    fun server(context: Context, address: String?) {
        prefs(context).edit().putString("server", address).apply()
        filter()
    }

    /** The next key pressed on the remote becomes the button, and `then` hears it; Back leaves it with none. */
    fun choose(context: Context, then: (Int) -> Unit) {
        chosen = {
            prefs(context).edit().putInt("button", if (it == KeyEvent.KEYCODE_BACK) 0 else it).apply()
            chosen = null
            filter()
            then(button(context))
        }
        filter()
    }

    /** Have Android show the service the remote's keys, or not. */
    internal fun filter() {
        val hands = Hands.service() ?: return
        val key = AccessibilityServiceInfo.FLAG_REQUEST_FILTER_KEY_EVENTS
        val on = chosen != null || ready(hands)
        hands.serviceInfo = hands.serviceInfo?.apply { flags = if (on) flags or key else flags and key.inv() }
        if (!on) call?.end()                            // no key could end it any more
    }

    /** A key of the remote: whether this took it. */
    internal fun key(context: Context, event: KeyEvent): Boolean {
        val code = event.keyCode
        if (code == held) {
            if (event.action == KeyEvent.ACTION_UP) held = 0
            return true
        }
        if (event.action != KeyEvent.ACTION_DOWN) return false
        val now = call
        when {
            chosen != null -> if (code in NEEDED) return false else chosen?.invoke(code)
            now != null && (code == button(context) || code == KeyEvent.KEYCODE_BACK) -> now.end()
            code == button(context) && ready(context) -> start(context, server(context)!!)
            else -> return false
        }
        held = code
        return true
    }

    private fun start(context: Context, server: String) {
        val next = Call(context, server)
        call = next
        Banner.say("Connecting")
        thread(name = "rook-talk") {
            val why = try { next.run() } catch (e: Exception) {
                Log.e(TAG, "the call", e)
                e.message ?: e.javaClass.simpleName
            }
            call = null
            Banner.say(why.ifEmpty { null }, 6)
        }
    }

    /** One call, and the TV's side of it for rook_talk.py. */
    class Call(private val context: Context, private val server: String) {
        private var link: PyObject? = null
        private var ended = false
        private val audio = context.getSystemService(AudioManager::class.java)
        private lateinit var mic: AudioRecord
        private lateinit var speaker: AudioTrack
        private val quiet = ByteArray(DOWN * 2 / 5)     // 0.2 s: as much as the speaker holds

        fun end() = synchronized(this) {
            ended = true
            link?.callAttr("end")
            Unit
        }

        @SuppressLint("MissingPermission")              // Bridge.ask has asked for it
        internal fun run(): String {
            Bridge.ask(Manifest.permission.RECORD_AUDIO, "voice chat")?.let { return it }
            if (!Python.isStarted()) return "Rook is still starting: try again in a moment"
            mic = AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, UP, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT,
                maxOf(UP * 2 / 5, AudioRecord.getMinBufferSize(UP, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)))
            if (mic.state != AudioRecord.STATE_INITIALIZED) return "The microphone could not be opened".also { mic.release() }
            val attributes = AudioAttributes.Builder().setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                .setUsage(if (Build.VERSION.SDK_INT >= 26) AudioAttributes.USAGE_ASSISTANT else AudioAttributes.USAGE_MEDIA).build()
            speaker = AudioTrack(attributes, AudioFormat.Builder().setSampleRate(DOWN).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build(),
                maxOf(quiet.size, AudioTrack.getMinBufferSize(DOWN, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT)),
                AudioTrack.MODE_STREAM, AudioManager.AUDIO_SESSION_ID_GENERATE)
            val dip = if (Build.VERSION.SDK_INT < 26) null else
                AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK).setAudioAttributes(attributes).build()
            try {
                @Suppress("DEPRECATION")
                if (dip == null) audio.requestAudioFocus(null, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
                else audio.requestAudioFocus(dip)
                mic.startRecording()
                if (mic.recordingState != AudioRecord.RECORDSTATE_RECORDING) return "Another app has the microphone"
                speaker.play()
                val talk = Python.getInstance().getModule("rook_talk")
                    .callAttr("Call", server.replaceFirst("http", "ws") + "/ws", RookWorker.identity(context)?.second ?: Build.MODEL, this)
                synchronized(this) {
                    if (ended) return ""
                    link = talk
                }
                return talk.callAttr("run").toString()
            } finally {
                mic.release()
                speaker.release()
                @Suppress("DEPRECATION")
                if (dip == null) audio.abandonAudioFocus(null) else audio.abandonAudioFocusRequest(dip)
            }
        }

        // ---- called from Python, off its loop ----

        fun frame(): ByteArray? {
            val frame = ByteArray(UP / 50 * 2)
            var at = 0
            while (at < frame.size) {
                val n = mic.read(frame, at, frame.size - at)
                if (n <= 0) return null
                at += n
            }
            return frame
        }

        fun play(pcm: ByteArray) { speaker.write(pcm, 0, pcm.size) }

        /** Once the silence has gone in, everything before it has come out. */
        fun finish() {
            play(quiet)
            cut()
        }

        fun cut(): Double {
            speaker.pause()
            val heard = speaker.playbackHeadPosition / DOWN.toDouble()
            speaker.flush()                             // which counts from 0 again
            speaker.play()
            return heard
        }

        fun show(text: String) = Banner.say(text)
    }
}
