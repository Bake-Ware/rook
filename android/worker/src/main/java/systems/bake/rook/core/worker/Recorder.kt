package systems.bake.rook.core.worker

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.os.Build
import java.io.ByteArrayOutputStream
import kotlin.math.sqrt

/**
 * One spoken answer from the microphone (0.4's ReplyCapture and ReplyEndpointer, ported): 16 kHz mono 16-bit
 * PCM, until [Endpointer] says it is over. It holds the microphone for that long and no longer. Blocking.
 */
object Recorder {
    const val RATE = 16_000
    private const val FRAME = RATE / 50 * 2             // 20 ms
    private const val SILENCED = "Android gave Rook silence instead of the microphone: in the background it gives it only to an app " +
        "whose accessibility service is on (Settings > Accessibility > Rook), or that was opened since it last started"

    /** What was heard: null with no `error` when nobody spoke. */
    class Heard(val pcm: ByteArray?, val error: String? = null)

    @SuppressLint("MissingPermission")                  // voice.ask has asked for it
    fun record(startMs: Int, cancelled: () -> Boolean): Heard {
        val least = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
        val from = try {
            AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION, RATE, AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT, maxOf(least, FRAME * 8))
        } catch (e: Exception) { return Heard(null, "the microphone could not be opened: ${e.message}") }
        try {
            if (from.state != AudioRecord.STATE_INITIALIZED) return Heard(null, "the microphone could not be opened")
            from.startRecording()
            if (from.recordingState != AudioRecord.RECORDSTATE_RECORDING) return Heard(null, "another app has the microphone")
            val end = Endpointer(startMs)
            val out = ByteArrayOutputStream()
            val frame = ByteArray(FRAME)
            while (!cancelled()) {
                var at = 0
                while (at < FRAME) {
                    val n = from.read(frame, at, FRAME - at)
                    if (n <= 0) return Heard(null, "the microphone stopped ($n)")
                    at += n
                }
                out.write(frame)
                when (end.feed(level(frame))) {
                    Endpointer.State.LISTENING -> {}
                    Endpointer.State.OVER -> return Heard(out.toByteArray())
                    Endpointer.State.NO_SPEECH ->       // Android hands an app it does not allow the microphone silence
                        return Heard(null, if (Build.VERSION.SDK_INT >= 29 && from.activeRecordingConfiguration?.isClientSilenced == true)
                            SILENCED else null)
                }
            }
            return Heard(null)
        } finally {
            from.release()
        }
    }

    private fun level(frame: ByteArray): Float {
        var sum = 0.0
        for (i in 0 until frame.size - 1 step 2) {
            val sample = ((frame[i + 1].toInt() shl 8) or (frame[i].toInt() and 0xff)) / 32768.0
            sum += sample * sample
        }
        return sqrt(sum / (frame.size / 2)).toFloat()
    }
}

/**
 * When a spoken answer is over, one 20 ms frame at a time. Pure, so it is tested on the JVM.
 *
 * The first [CALIBRATE_MS] measure the room. Speech is then a frame louder than both [MIN_LEVEL] and three times
 * the quietest frame before it. [MIN_SPEECH_MS] of it in a row opens the answer (a door or a cough does not), and
 * `quietMs` of quiet ends it. None by `startMs` is no answer. `mostMs` ends it in a room too loud to hear a pause.
 */
class Endpointer(private val startMs: Int, private val quietMs: Int = 1200, private val mostMs: Int = 20_000,
                 private val frameMs: Int = 20) {
    enum class State { LISTENING, OVER, NO_SPEECH }

    private var heard = false
    private var elapsed = 0
    private var run = 0
    private var quiet = 0
    private var floor = Float.MAX_VALUE

    /** `level`: the frame's RMS, 0 to 1. */
    fun feed(level: Float): State {
        elapsed += frameMs
        if (elapsed <= CALIBRATE_MS) {
            floor = minOf(floor, level)
            return State.LISTENING
        }
        // The floor is capped, so talking straight away (the "floor" is then speech) still counts.
        if (level >= maxOf(MIN_LEVEL, minOf(floor, MAX_FLOOR) * 3)) {
            run += frameMs
            quiet = 0
            if (run >= MIN_SPEECH_MS) heard = true
        } else if (heard) {
            quiet += frameMs
        } else {
            run = 0
            floor = minOf(floor, level)
        }
        return when {
            heard && (quiet >= quietMs || elapsed >= mostMs) -> State.OVER
            !heard && (elapsed >= mostMs + startMs || run == 0 && elapsed >= startMs) -> State.NO_SPEECH
            else -> State.LISTENING
        }
    }

    companion object {
        const val MIN_LEVEL = 0.01f         // about -40 dBFS
        const val MIN_SPEECH_MS = 200
        const val CALIBRATE_MS = 100
        const val MAX_FLOOR = 0.03f         // about -30 dBFS
    }
}
