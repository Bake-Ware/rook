package systems.bake.rook.core.worker

import android.content.Context
import java.io.File
import org.json.JSONObject
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/** Where the phone's worker is. */
sealed interface WorkerState {
    data object Stopped : WorkerState
    data class Joining(val said: String = "") : WorkerState
    data class Linked(val moniker: String) : WorkerState
    data class Failed(val message: String) : WorkerState
}

/**
 * The phone's worker, as the app sees it: the repo's own Python worker, run by [WorkerService].
 *
 * [start] keeps the hub's address (and the join code, until the worker has joined with it) in the
 * worker's preferences and starts the service, which runs the worker until [stop]; after a reboot
 * (before anyone unlocks the phone: both live in [Storage]) or an app update [BootReceiver] starts it
 * again with what was kept. [state] is what the
 * worker last said: Joining while it knocks, links or links again, Linked with the moniker the hub
 * gave it, Failed with the worker's own words when it stopped on an error.
 */
object RookWorker {
    private val _state = MutableStateFlow<WorkerState>(WorkerState.Stopped)

    val state: StateFlow<WorkerState> = _state.asStateFlow()

    /**
     * Start the worker for this hub; joinCode only the first time (null afterwards).
     *
     * A join code with another hub address than the one the kept identity was made with makes a fresh
     * identity for that hub: the old one is dropped (its keys, its identity and its plugins' data). With
     * no code, another address keeps the identity and links to that address (the same hub, moved).
     */
    fun start(context: Context, hubUrl: String, joinCode: String?) {
        val prefs = prefs(context)
        val made = prefs.getString(JOINED, null) ?: prefs.getString(HUB, null)
        val fresh = joinCode != null && made != null && made.trimEnd('/') != hubUrl.trimEnd('/') &&
            File(state(context), "identity.json").exists()
        prefs.edit().putString(HUB, hubUrl).putBoolean(ON, true).apply {
            if (joinCode != null) putString(CODE, joinCode)
            if (fresh) putBoolean(FRESH, true)
        }.apply()
        WorkerService.start(context)
        Bridge.askToNotify(context)
    }

    fun stop(context: Context) {
        prefs(context).edit().putBoolean(ON, false).apply()
        WorkerService.stop(context)
    }

    internal fun told(state: WorkerState) {
        _state.value = state
    }

    internal fun prefs(context: Context) = Storage.prefs(context, "rook-worker")

    /** The worker's state directory: its keys and identity, and its plugins' data, readable before the first unlock. */
    internal fun state(context: Context) = File(Storage.files(context), "worker")

    /**
     * Which worker this phone is (brief AP9): its GUID and moniker from the identity the hub gave it on
     * approval, or null before it has one.
     */
    fun identity(context: Context): Pair<String, String>? = try {
        val identity = JSONObject(File(state(context), "identity.json").readText())
        identity.getString("guid") to identity.getString("moniker")
    } catch (e: Exception) { null }

    /** The worker linked: a join code it had is used up, and the address it joined is the identity's. */
    internal fun joined(context: Context) {
        val prefs = prefs(context)
        if (prefs.contains(CODE) || !prefs.contains(JOINED)) {
            prefs.edit().putString(JOINED, prefs.getString(HUB, null)).remove(CODE).apply()
        }
    }

    internal const val HUB = "hub"
    internal const val CODE = "code"
    internal const val ON = "on"
    internal const val JOINED = "joined"        // the hub address the kept identity was made with
    internal const val FRESH = "fresh"          // drop the kept identity before the next start
}
