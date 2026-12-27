package systems.bake.rook.core.worker

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioFocusRequest
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.io.File
import java.util.Locale
import java.util.UUID

/**
 * Speaking aloud (0.4's SpeakBridge, ported), for the voice-android plugin's caps:
 *
 *     Speaker.say(say, text, wav, voice, rate, pitch, interrupt, listenMs)   queue a line: {id, volume, ...} as JSON
 *     Speaker.status(id)      how it goes: {id, state, via, error?, note?, reply_state?, ...}
 *     Speaker.drop(say)       its call was stopped: stop every line of that message
 *     Speaker.stop()          stop speaking and listening, drop what waits: {stopped}
 *     Speaker.voices()        the voices of Android's own speech, or {starting} while it starts
 *
 * A line comes with its audio (`wav`, from the hub's voice server) or without, and is then said by Android's
 * own speech. It plays as the assistant's audio, so with the screen off or locked and over any app, and holds
 * audio focus meanwhile, so other audio dips and comes back. Lines are said one at a time ([SpeakQueue]);
 * while one listens for its answer ([Replies]) nothing else is said.
 *
 * Everything that makes sound runs on the main looper. Python asks `status` rather than being called back.
 */
object Speaker {
    private const val TAG = "RookSpeaker"
    private val main = Handler(Looper.getMainLooper())
    private val queue = SpeakQueue()
    private var player: MediaPlayer? = null
    private var tts: TextToSpeech? = null
    @Volatile private var ready = false                 // Android's own speech has started
    private var focus: AudioFocusRequest? = null

    private val attributes = AudioAttributes.Builder()
        .setUsage(if (Build.VERSION.SDK_INT >= 26) AudioAttributes.USAGE_ASSISTANT else AudioAttributes.USAGE_ASSISTANCE_NAVIGATION_GUIDANCE)
        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build()

    // ---- called from Python --------------------------------------------------------------------

    @JvmStatic fun say(say: String, text: String, wav: ByteArray?, voice: String, rate: Float, pitch: Float,
                       interrupt: Boolean, listenMs: Int): String {
        val id = "say-" + UUID.randomUUID().toString().take(8)
        val audio = wav?.let { File(Storage.context(Bridge.context()).cacheDir, "$id.wav").apply { writeBytes(it) } }
        val before = queue.current
        queue.add(SpeakQueue.Job(id, say.ifEmpty { id }, text, audio, voice, rate, pitch, interrupt, listenMs))
        main.post {
            if (interrupt) Replies.cancel()
            if (before != null && before.done) quiet()
            pump()
        }
        val out = JSONObject().put("id", id)
        volume(out)
        return out.toString()
    }

    @JvmStatic fun status(id: String): String {
        val job = queue.get(id) ?: return JSONObject().put("error", "there is no line $id").toString()
        val out = JSONObject().put("id", id).put("state", job.state).put("via", if (job.audio != null) "server" else "device")
        job.error?.let { out.put("error", it) }
        job.note?.let { out.put("note", it) }
        if (job.listenMs > 0) Replies.status(job, out)
        return out.toString()
    }

    @JvmStatic fun drop(say: String) {
        val now = queue.stop(say, "its call was stopped")
        main.post {
            if (now) quiet()
            Replies.cancel(say)
            pump()
        }
    }

    @JvmStatic fun stop(): String {
        val stopped = queue.stopAll("stopped by voice.stop")
        main.post {
            quiet()
            Replies.cancel()
            pump()
        }
        return JSONObject().put("stopped", stopped).toString()
    }

    @JvmStatic fun voices(): String {
        val engine = tts
        if (!ready || engine == null) {
            main.post { start() }
            return JSONObject().put("starting", true).toString()
        }
        val voices = JSONArray()
        for (voice in (engine.voices ?: emptySet()).sortedBy { it.name }) {
            voices.put(JSONObject().put("name", voice.name).put("locale", voice.locale.toLanguageTag())
                .put("quality", voice.quality).put("network", voice.isNetworkConnectionRequired)
                .put("installed", TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in (voice.features ?: emptySet())))
        }
        return JSONObject().put("engine", engine.defaultEngine).put("default", engine.defaultVoice?.name ?: JSONObject.NULL)
            .put("voices", voices).toString()
    }

    // ---- one line after another (main looper from here on) ------------------------------------

    /** Say the next line, if none is being said and no answer is being listened for. */
    internal fun pump() {
        if (Replies.listening()) return
        val job = queue.next()
        if (job == null) {
            if (queue.idle()) unduck()
            return
        }
        if (!duck()) job.note = "Android did not give Rook the audio focus (it does not during a phone call), so this may not have been heard"
        if (job.audio != null) play(job, job.audio) else speak(job)
    }

    private fun play(job: SpeakQueue.Job, audio: File) {
        val next = MediaPlayer()
        player = next
        try {
            next.setAudioAttributes(attributes)
            next.setDataSource(audio.path)
            next.setOnCompletionListener { ended(job, SpeakQueue.DONE) }
            next.setOnErrorListener { _, what, extra -> ended(job, SpeakQueue.ERROR, "the phone could not play it ($what, $extra)"); true }
            next.prepare()
            next.start()
        } catch (e: Exception) {
            Log.w(TAG, "playing ${job.id}", e)
            ended(job, SpeakQueue.ERROR, "the phone could not play it: ${e.message}")
        }
    }

    /** Say it with Android's own speech, once that has started. */
    private fun speak(job: SpeakQueue.Job) {
        val engine = tts
        if (!ready || engine == null) return start()
        engine.setSpeechRate(job.rate)
        engine.setPitch(job.pitch)
        val named = engine.voices?.firstOrNull { it.name.equals(job.voice, ignoreCase = true) }
        when {
            named != null -> engine.voice = named
            job.voice.isEmpty() -> engine.defaultVoice?.let { engine.voice = it }
            engine.setLanguage(Locale.forLanguageTag(job.voice.replace('_', '-'))) < TextToSpeech.LANG_AVAILABLE -> {
                job.note = "the phone has no voice ${job.voice}, so its default voice said it"
                engine.defaultVoice?.let { engine.voice = it }
            }
        }
        if (engine.speak(job.text, TextToSpeech.QUEUE_FLUSH, Bundle(), job.id) != TextToSpeech.SUCCESS) {
            down()                      // its service has gone: the next line starts it again
            ended(job, SpeakQueue.ERROR, "Android's own speech did not take it")
        }
    }

    private fun start() {
        if (tts != null) return
        var engine: TextToSpeech? = null
        engine = TextToSpeech(Bridge.context()) { status -> main.post { started(engine!!, status) } }
        tts = engine
    }

    private fun started(engine: TextToSpeech, status: Int) {
        if (tts !== engine) return
        val waiting = queue.current?.takeIf { it.audio == null }
        if (status != TextToSpeech.SUCCESS) {
            down()
            waiting?.let { ended(it, SpeakQueue.ERROR, "Android's own speech did not start ($status)") }
            return
        }
        engine.setAudioAttributes(attributes)
        engine.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
            override fun onStart(id: String) {}
            override fun onDone(id: String) = end(id, SpeakQueue.DONE, null)
            @Deprecated("Deprecated in Java") override fun onError(id: String) = onError(id, 0)
            override fun onError(id: String, code: Int) = end(id, SpeakQueue.ERROR, "Android's own speech failed ($code)")
            override fun onStop(id: String, interrupted: Boolean) = end(id, SpeakQueue.STOPPED, null)
            private fun end(id: String, state: String, error: String?) {
                main.post { queue.get(id)?.let { ended(it, state, error) } }
            }
        })
        ready = true
        waiting?.let { speak(it) }
    }

    private fun down() {
        tts?.shutdown()
        tts = null
        ready = false
    }

    /** `job` is over: listen for its answer if it asked for one, else go on with the next. */
    private fun ended(job: SpeakQueue.Job, state: String, error: String? = null) {
        if (queue.current !== job) return               // stopped already, and another line may be on
        player?.release()
        player = null
        job.audio?.delete()
        if (job.listenMs > 0 && state == SpeakQueue.DONE) Replies.listen(job)       // before it is done: status then has its reply_state
        queue.ended(job, state, error)
        pump()
    }

    /** Stop the sound of a line that was stopped. */
    private fun quiet() {
        player?.release()
        player = null
        tts?.stop()
        Storage.context(Bridge.context()).cacheDir.listFiles { file -> file.name.startsWith("say-") && queue.get(file.nameWithoutExtension)?.done != false }
            ?.forEach { it.delete() }
    }

    // ---- other audio ---------------------------------------------------------------------------

    /** Have other audio dip until [unduck]; false where Android refuses. */
    private fun duck(): Boolean {
        if (focus != null) return true
        val audio = Bridge.context().getSystemService(AudioManager::class.java)
        if (Build.VERSION.SDK_INT < 26) {
            @Suppress("DEPRECATION")
            return audio.requestAudioFocus(null, AudioManager.STREAM_MUSIC, AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK) ==
                AudioManager.AUDIOFOCUS_REQUEST_GRANTED
        }
        val request = AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_MAY_DUCK)
            .setAudioAttributes(attributes).setOnAudioFocusChangeListener({ }, main).build()
        if (audio.requestAudioFocus(request) != AudioManager.AUDIOFOCUS_REQUEST_GRANTED) return false
        focus = request
        return true
    }

    private fun unduck() {
        val audio = Bridge.context().getSystemService(AudioManager::class.java)
        @Suppress("DEPRECATION")
        if (Build.VERSION.SDK_INT < 26) audio.abandonAudioFocus(null) else focus?.let { audio.abandonAudioFocusRequest(it) }
        focus = null
    }

    /** The volume speech plays at, which is not the media volume on every phone, and a warning when it is hardly heard. */
    private fun volume(out: JSONObject) {
        val audio = Bridge.context().getSystemService(AudioManager::class.java)
        val stream = if (Build.VERSION.SDK_INT >= 26) attributes.volumeControlStream else AudioManager.STREAM_MUSIC
        val name = STREAMS[stream] ?: "stream $stream"
        val now = audio.getStreamVolume(stream)
        val most = audio.getStreamMaxVolume(stream)
        out.put("volume", "$now/$most").put("volume_stream", name)
        if (now == 0) out.put("warning", "the $name volume is 0: nobody will have heard it")
        else if (now * 5 <= most) out.put("warning", "the $name volume is low ($now/$most): it may be hard to hear")
    }

    private val STREAMS = mapOf(AudioManager.STREAM_VOICE_CALL to "call", AudioManager.STREAM_SYSTEM to "system", AudioManager.STREAM_RING to "ring",
        AudioManager.STREAM_MUSIC to "media", AudioManager.STREAM_ALARM to "alarm", AudioManager.STREAM_NOTIFICATION to "notification",
        AudioManager.STREAM_ACCESSIBILITY to "accessibility", 11 to "assistant")       // 11: Android's hidden STREAM_ASSISTANT
}
