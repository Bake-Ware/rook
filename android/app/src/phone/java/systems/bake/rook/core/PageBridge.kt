package systems.bake.rook.core

import android.content.Context
import android.os.Handler
import android.os.Looper
import android.webkit.WebView
import androidx.webkit.JavaScriptReplyProxy
import androidx.webkit.WebViewCompat
import androidx.webkit.WebViewFeature
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import org.json.JSONObject
import systems.bake.rook.core.worker.RookWorker
import systems.bake.rook.core.worker.WorkerState

/**
 * What the app tells the hub's own pages (brief AP9): that they are open in the Rook app and its version,
 * which worker this phone is (its GUID and moniker) once it has an identity, and where the worker is now
 * (RookWorker.state's words: stopped, joining, linked, failed, and what the worker said).
 *
 * How: a web message listener (androidx.webkit's addWebMessageListener) named `rookApp`, given only to the
 * pages whose origin is the hub's. Android itself puts the object into those frames and no others, so a
 * page from anywhere else, or one the hub's page frames, never sees it; and it reaches the page before the
 * page's own scripts run, so the site knows at once that it is in the app. A page posts "hello"; the app
 * answers with what it knows, and posts again to every page that said hello whenever the worker's state
 * changes. Nothing goes into a header or the user agent, which every server the web view reaches would
 * see. It is a claim for showing things: the hub gives nothing for it (the site's rook-app.js is the one
 * place that reads it).
 */
object PageBridge {
    const val NAME = "rookApp"

    private val pages = mutableListOf<JavaScriptReplyProxy>()      // the pages that said hello: only on the main thread
    private val main = Handler(Looper.getMainLooper())
    private val watching = AtomicBoolean(false)

    /** Give `view`'s pages from `hub` (an origin, Hub.origin's form) the object; false where this WebView cannot. */
    fun attach(context: Context, view: WebView, hub: String): Boolean {
        if (!WebViewFeature.isFeatureSupported(WebViewFeature.WEB_MESSAGE_LISTENER)) return false
        val app = context.applicationContext
        WebViewCompat.addWebMessageListener(view, NAME, setOf(hub)) { _, message, origin, mainFrame, reply ->
            if (mainFrame && Hub.origin(origin.toString()) == hub && message.data == "hello") {
                if (reply !in pages) pages.add(reply)
                reply.postMessage(said(app, hub))
            }
        }
        if (watching.compareAndSet(false, true)) {
            // Unconfined: each state as it is set (as Hub.watch); told to the pages on the main thread.
            CoroutineScope(SupervisorJob() + Dispatchers.Unconfined).launch {
                RookWorker.state.collect { main.post { tell(app) } }
            }
        }
        return true
    }

    /** A page is leaving (another loads): the ones that said hello before are gone. Main thread. */
    fun forget() = pages.clear()

    private fun tell(app: Context) {
        val hub = Hub.saved(app) ?: return
        val text = said(app, hub)
        for (page in pages) page.postMessage(text)
    }

    /** What the pages are told, as JSON. */
    internal fun said(app: Context, hub: String): String {
        val info = app.packageManager.getPackageInfo(app.packageName, 0)
        val out = JSONObject().put("app", "rook").put("version", info.versionName).put("hub", hub)
        val identity = RookWorker.identity(app)
        out.put("worker", identity?.let { JSONObject().put("guid", it.first).put("moniker", it.second) } ?: JSONObject.NULL)
        val (state, words) = when (val s = RookWorker.state.value) {
            is WorkerState.Linked -> "linked" to "linked as ${s.moniker}"
            is WorkerState.Joining -> "joining" to s.said
            is WorkerState.Failed -> "failed" to s.message
            WorkerState.Stopped -> "stopped" to (if (Hub.joined(app)) "" else "not joined to the hub yet: sign in to join it")
        }
        return out.put("state", state).put("said", words).toString()
    }

}
