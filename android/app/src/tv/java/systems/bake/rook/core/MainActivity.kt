package systems.bake.rook.core

import android.Manifest
import android.app.Activity
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.KeyEvent
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.inputmethod.EditorInfo
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import java.io.File
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.launch
import systems.bake.rook.core.worker.Hands
import systems.bake.rook.core.worker.RookWorker
import systems.bake.rook.core.worker.Talk
import systems.bake.rook.core.worker.WorkerState

/**
 * The TV build's one screen, for a remote's arrows and OK: which hub, where the worker is, its name on
 * the hub, and whether the accessibility service is on. The hub comes from the address stamped into this
 * APK by the hub that served it, or is typed here. Nobody signs in on the TV: the worker starts with no
 * join code, knocks, and a person approves it on the hub.
 */
class MainActivity : Activity() {
    private lateinit var field: EditText
    private lateinit var voice: EditText
    private lateinit var status: TextView
    private lateinit var scope: CoroutineScope
    private var choosing = false
    @Volatile private var failed: String? = null        // why the worker stopped, until it runs again

    override fun onCreate(saved: Bundle?) {
        super.onCreate(saved)
        val hub = Hub.saved(this) ?: HubStamp.read(File(applicationInfo.sourceDir))?.let(Hub::origin)?.also { Hub.save(this, it) }
        val dp = resources.displayMetrics.density
        field = EditText(this).apply {
            hint = "https://rook.example.com"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_DONE          // done: the keyboard goes
            isSingleLine = true
            setText(hub)
            setOnEditorActionListener { _, _, _ -> connect(); false }
        }
        voice = EditText(this).apply {
            hint = "http://192.168.1.10:8940"
            inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            imeOptions = EditorInfo.IME_ACTION_DONE
            isSingleLine = true
            setText(Talk.server(context))
            setOnEditorActionListener { _, _, _ -> talk(); false }
        }
        val choose = Button(this).apply { text = "Choose its button"; setOnClickListener { talk(); choose() } }
        val button = Button(this).apply { text = "Connect"; setOnClickListener { connect() } }
        status = TextView(this).apply { textSize = 18f; setLineSpacing(0f, 1.4f) }
        // Clear of a TV's overscan: 48 and 27 dp, as Android's TV layouts keep.
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_VERTICAL
            setPadding((48 * dp).toInt(), (27 * dp).toInt(), (48 * dp).toInt(), (27 * dp).toInt())
            addView(TextView(context).apply { text = "Rook"; textSize = 32f })
            addView(LinearLayout(context).apply {
                addView(TextView(context).apply { text = "Hub"; textSize = 18f })
                addView(field, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = (12 * dp).toInt() })
                addView(button)
            }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(LinearLayout(context).apply {
                addView(TextView(context).apply { text = "Voice chat server"; textSize = 18f })
                addView(voice, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = (12 * dp).toInt() })
                addView(choose)
            }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT))
            addView(status, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = (12 * dp).toInt() })
        })
        if (hub == null) field.requestFocus() else button.requestFocus()
    }

    override fun onStart() {
        super.onStart()
        scope = MainScope()
        // Unconfined, as Hub.watch: a worker that fails says Stopped at once after, and why it failed must not be missed.
        scope.launch(Dispatchers.Unconfined) {
            RookWorker.state.collect {
                if (it !is WorkerState.Stopped) failed = (it as? WorkerState.Failed)?.message
                status.post(::show)
            }
        }
        scope.launch { Hands.live.collect { show() } }
        Hub.saved(this)?.let { RookWorker.start(this, it, null) }
    }

    override fun onStop() {
        scope.cancel()
        super.onStop()
    }

    private fun connect() {
        val hub = Hub.origin(field.text.toString())
        if (hub == null) {
            status.text = "That is not a web address. Type the hub's address, like https://rook.example.com."
            return
        }
        field.setText(hub)
        Hub.save(this, hub)
        RookWorker.start(this, hub, null)
    }

    /** Keep the voice server's address as typed. */
    private fun talk() {
        val server = Hub.origin(voice.text.toString())
        voice.setText(server)
        Talk.server(this, server)
        show()
    }

    /** The remote button that starts and ends a voice chat: the next one pressed. */
    private fun choose() {
        if (Hands.on()) requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), 0)
    }

    override fun onRequestPermissionsResult(code: Int, asked: Array<String>, given: IntArray) {
        choosing = true
        Talk.choose(this) { choosing = false; status.post(::show) }
        show()
    }

    private fun show() {
        val worker = when (val state = RookWorker.state.value) {
            is WorkerState.Linked -> "linked"
            is WorkerState.Joining -> state.said
            else -> "stopped" + (failed?.let { ": $it" } ?: "")
        }
        status.text = "Worker: $worker\n" +
            "Name on the hub: ${RookWorker.identity(this)?.second ?: "none until someone approves it on the hub's Workers page"}\n" +
            "Accessibility service: ${if (Hands.on()) "on" else "off, so agents can't press keys or see the screen (Settings > Accessibility > Rook)"}\n" +
            "Voice chat: " + when (val button = Talk.button(this)) {
                0 -> "off, it needs a button"
                else -> if (Talk.server(this).isNullOrBlank()) "off, it needs its server's address"
                    else "${KeyEvent.keyCodeToString(button).removePrefix("KEYCODE_")} starts and ends it, Back ends it too"
            } + if (choosing) ". Press the button you want now, or Back for none" else ""
    }
}
