package systems.bake.rook.core.worker

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * The answer to a line said by voice.ask (0.4's reply window, ported): once the line is said, a beep, the
 * microphone until the person has answered ([Recorder]), and beside it a notification, on the lock screen too,
 * that takes a typed answer for ten minutes.
 *
 *     Replies.take(id)          the recording, once: 16 kHz mono 16-bit PCM, for the hub to have written down
 *     Replies.heard(id, text)   what it said (blank: nothing to make out): {reply_state, reply?} as JSON
 *     Replies.since(ms)         the last twenty answers after that time, newest last
 *
 * reply_state: waiting (the line is not said yet), listening, recorded, received, none, skipped (the line was
 * not said, or it was stopped) or error.
 */
object Replies {
    private const val TAG = "RookReplies"
    private const val CHANNEL = "rook_replies"
    private const val TYPED_MS = 10 * 60 * 1000L
    private const val KEEP = 20

    private class Answer(val job: SpeakQueue.Job) {
        var state = "listening"
        var error: String? = null
        var pcm: ByteArray? = null
        var reply: JSONObject? = null
        @Volatile var cancelled = false
    }

    private val main = Handler(Looper.getMainLooper())
    private val answers = LinkedHashMap<String, Answer>()       // guarded by this
    @Volatile private var open: Answer? = null

    internal fun listening() = open != null

    /** `job` was said: listen (main looper). */
    internal fun listen(job: SpeakQueue.Job) {
        val answer = Answer(job)
        synchronized(this) {
            answers[job.id] = answer
            while (answers.size > KEEP) answers.remove(answers.keys.first())
        }
        open = answer
        notify(job)
        WorkerService.microphone(true)
        thread(name = "rook-reply") {
            beep()
            val heard = Recorder.record(job.listenMs) { answer.cancelled }
            main.post {
                WorkerService.microphone(false)
                synchronized(this) {
                    if (answer.state == "listening") {
                        answer.pcm = heard.pcm
                        answer.error = heard.error
                        answer.state = when {
                            heard.pcm != null -> "recorded"
                            heard.error != null -> "error"
                            answer.cancelled -> "skipped"
                            else -> "none"
                        }
                    }
                }
                if (answer.state == "skipped") unnotify(job.id)
                open = null
                Speaker.pump()
            }
        }
    }

    /** Stop listening: for message `say`, or whatever it is for. */
    internal fun cancel(say: String? = null) {
        open?.let { if (say == null || it.job.say == say) it.cancelled = true }
    }

    internal fun status(job: SpeakQueue.Job, out: JSONObject) = synchronized(this) {
        val answer = answers[job.id]
        out.put("reply_state", answer?.state ?: if (job.done) "skipped" else "waiting")
        answer?.error?.let { out.put("reply_error", it) }
        answer?.reply?.let { out.put("reply", it) }
        Unit
    }

    @JvmStatic fun take(id: String): ByteArray? = synchronized(this) { answers[id]?.pcm.also { answers[id]?.pcm = null } }

    @JvmStatic fun heard(id: String, text: String): String = synchronized(this) {
        val answer = answers[id] ?: return JSONObject().put("error", "there is no answer $id").toString()
        if (answer.reply == null) {
            if (text.isBlank()) answer.state = "none" else received(answer, text.trim(), "voice")
        }
        JSONObject().also { status(answer.job, it) }.toString()
    }

    @JvmStatic fun since(ms: Long): String = synchronized(this) {
        val out = JSONArray()
        answers.values.mapNotNull { it.reply }.filter { it.getLong("at_ms") > ms }.sortedBy { it.getLong("at_ms") }.forEach { out.put(it) }
        JSONObject().put("replies", out).toString()
    }

    /** Typed into the notification: it is the answer, and the microphone lets go. */
    internal fun typed(id: String, text: String) {
        unnotify(id)
        synchronized(this) {
            val answer = answers[id] ?: return
            if (answer.reply != null || text.isBlank()) return
            received(answer, text.trim(), "text")
            answer.cancelled = true
        }
    }

    private fun received(answer: Answer, text: String, via: String) {
        answer.reply = JSONObject().put("id", answer.job.id).put("text", text).put("via", via)
            .put("at_ms", System.currentTimeMillis()).put("line", answer.job.text)
        answer.state = "received"
        answer.error = null
        answer.pcm = null
        unnotify(answer.job.id)
    }

    /** "Your turn", and a moment so that it is not in the recording. */
    private fun beep() {
        try {
            val tone = ToneGenerator(AudioManager.STREAM_MUSIC, 70)
            tone.startTone(ToneGenerator.TONE_PROP_BEEP2, 150)
            Thread.sleep(260)
            tone.release()
        } catch (e: RuntimeException) { Log.w(TAG, "beep", e) }
    }

    private fun notify(job: SpeakQueue.Job) {
        val app = Bridge.context()
        val notifications = app.getSystemService(NotificationManager::class.java)
        notifications.createNotificationChannel(NotificationChannel(CHANNEL, "Answers", NotificationManager.IMPORTANCE_HIGH)
            .apply { description = "Type an answer to what Rook asked aloud" })
        val typed = PendingIntent.getBroadcast(app, job.id.hashCode(),
            Intent(app, ReplyReceiver::class.java).setAction(job.id),
            PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0)
        notifications.notify(job.id.hashCode(), Notification.Builder(app, CHANNEL)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle("Rook asked").setContentText(job.text)
            .setStyle(Notification.BigTextStyle().bigText(job.text))
            .setCategory(Notification.CATEGORY_MESSAGE)
            .setVisibility(Notification.VISIBILITY_PRIVATE)
            .setTimeoutAfter(TYPED_MS)
            .addAction(Notification.Action.Builder(null, "Reply", typed)
                .addRemoteInput(RemoteInput.Builder(ReplyReceiver.TEXT).setLabel("Reply").build()).build())
            .build())
    }

    private fun unnotify(id: String) =
        Bridge.context().getSystemService(NotificationManager::class.java).cancel(id.hashCode())
}

/** What was typed into an answer's notification. */
class ReplyReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        Bridge.attach(context)
        Replies.typed(intent.action ?: return, RemoteInput.getResultsFromIntent(intent)?.getCharSequence(TEXT)?.toString() ?: "")
    }

    companion object {
        const val TEXT = "text"
    }
}
