package systems.bake.rook.core.worker

import android.Manifest
import android.app.AppOpsManager
import android.app.NotificationManager
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Build
import android.provider.Settings
import org.json.JSONArray
import org.json.JSONObject

/**
 * What Rook may do on this phone (brief AP9): every permission and special access the app's caps use,
 * what each is for, whether it is given now, and asking for one by name. The access-android plugin's
 * caps (access.list, access.ask) call it through Chaquopy, and the phone's settings section on the
 * hub's site shows them:
 *
 *     Access.list()               {"access": [{name, label, for, given, needs?, note?}], "app": {...}} as JSON
 *     Access.ask(name, cap)       Android's own prompt or settings page for it, now; once the person is
 *                                 back, the same entry as list's, as JSON, or {"error": ...}
 *
 * `given` is read from Android at the moment of asking, never remembered: true, false, or null where
 * Android does not say. An ask for something not given brings up Android's own prompt (a runtime
 * permission) or its settings page (a special access, a switch there); one already given, or a runtime
 * permission Android no longer prompts for (refused twice), opens its settings page, where the person
 * sees it and can change it. Nothing of ours is in front of either, and the ask waits for the person as
 * long as that takes, as every ask does (Bridge).
 */
object Access {
    class Entry(
        val name: String,
        val label: String,
        val usedFor: String,
        /** Bridge's keys: runtime permissions, or one of its special accesses. */
        val keys: List<String>,
        /** Another entry Android wants given first. */
        val needs: String? = null,
    )

    private const val NOTIFICATIONS = "notifications"
    const val RESTRICTED = "restricted"
    private const val CAPTURE = "screen_capture"

    val ENTRIES = listOf(
        Entry(NOTIFICATIONS, "Notifications", "the worker's own notification, and the asks that come as one while Rook is in the background",
            listOf(Manifest.permission.POST_NOTIFICATIONS)),
        Entry("overlay", "Display over other apps", "opening apps, links and its asks while Rook is in the background (app.*, clipboard.get)",
            listOf(Manifest.permission.SYSTEM_ALERT_WINDOW)),
        Entry("accessibility", "Accessibility service", "seeing and working the screen: ui.*, hid.*, screen.capture with no prompt, phone.unlock",
            listOf(Bridge.ACCESSIBILITY), needs = RESTRICTED),
        Entry(RESTRICTED, "Allow restricted settings", "Android greys out the accessibility and notification access switches of an app " +
            "installed from a file until this is allowed, on the app's info page (its menu, top right)", emptyList()),
        Entry("notification_access", "Notification access", "reading and acting on other apps' notifications (notification.*), and media.*",
            listOf(Bridge.NOTIFICATION_ACCESS), needs = RESTRICTED),
        Entry("dnd", "Do Not Disturb access", "sound.dnd, and a silent ringer", listOf(Manifest.permission.ACCESS_NOTIFICATION_POLICY)),
        Entry("texts", "Texts", "sms.list, sms.send, and texts as they arrive",
            listOf(Manifest.permission.READ_SMS, Manifest.permission.SEND_SMS)),
        Entry("microphone", "Microphone", "voice.ask, while it listens for the answer, and the mic in Rook's chat",
            listOf(Manifest.permission.RECORD_AUDIO)),
        Entry("phone", "Phone calls", "call.dial", listOf(Manifest.permission.CALL_PHONE)),
        Entry("call_log", "Call log", "call.list", listOf(Manifest.permission.READ_CALL_LOG)),
        Entry("contacts", "Contacts", "contact.search", listOf(Manifest.permission.READ_CONTACTS)),
        Entry("calendar", "Calendar", "calendar.list, and calendar.create, update and delete",
            listOf(Manifest.permission.READ_CALENDAR, Manifest.permission.WRITE_CALENDAR)),
        Entry("location", "Location", "location.get",
            listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)),
        Entry("location_always", "Location all the time", "location.get with the Rook app closed",
            listOf(Manifest.permission.ACCESS_BACKGROUND_LOCATION), needs = "location"),
        Entry(CAPTURE, "Screen capture", "screen.capture while the accessibility service is off: Android asks once, and the " +
            "capture lasts until it is stopped", emptyList()),
    )

    /** Every entry as it is now, and the app's own version. */
    @JvmStatic fun list(): String {
        val app = Bridge.context()
        val out = JSONArray()
        for (entry in ENTRIES) if (shown(entry)) out.put(state(entry))
        val info = app.packageManager.getPackageInfo(app.packageName, 0)
        @Suppress("DEPRECATION")
        val code = if (Build.VERSION.SDK_INT >= 28) info.longVersionCode else info.versionCode.toLong()
        return JSONObject().put("access", out)
            .put("app", JSONObject().put("version", info.versionName).put("code", code).put("android", Build.VERSION.RELEASE)
                .put("sdk", Build.VERSION.SDK_INT).put("unlocked", Storage.unlocked(app)))
            .toString()
    }

    /** Ask for entry `name` for `cap`, and wait for the person: the entry as it is then, or {"error": ...}. */
    @JvmStatic fun ask(name: String, cap: String): String {
        val entry = ENTRIES.firstOrNull { it.name == name && shown(it) }
            ?: return error("there is nothing called $name to ask for on this phone; access.list names each one")
        Bridge.locked("shows none of Rook's own screens, so Rook cannot ask for ${entry.label.lowercase()}")?.let { return error(it) }
        if (entry.needs != null && entry.needs != RESTRICTED) {
            val first = ENTRIES.first { it.name == entry.needs }
            if (given(first) != true) {
                // Android asks for location all the time only once location is given: ask for that first.
                Bridge.show(key(first), cap, page = false)?.let { return error(it) }
                if (given(first) != true) return state(entry).put("note", "${first.label} first: it was not given, " +
                    "and Android asks for ${entry.label.lowercase()} only once it is").toString()
            }
        }
        val said = when (entry.name) {
            CAPTURE -> if (Capture.live()) null else Bridge.capture(cap)
            else -> Bridge.show(key(entry), cap, page = given(entry) == true)
        }
        val now = state(entry)
        if (said != null && now.optBoolean("given") != true) now.put("note", said)
        return now.toString()
    }

    /** What AskActivity opens for `key` when it opens a settings page rather than a prompt. */
    internal fun page(context: Context, key: String): Intent {
        val me = Uri.parse("package:${context.packageName}")
        return when (key) {
            Manifest.permission.POST_NOTIFICATIONS -> if (Build.VERSION.SDK_INT >= 26) {
                Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, context.packageName)
            } else Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, me)
            Manifest.permission.SYSTEM_ALERT_WINDOW -> Intent(Settings.ACTION_MANAGE_OVERLAY_PERMISSION, me)
            Manifest.permission.ACCESS_NOTIFICATION_POLICY -> Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)
            // Rook's own switch where Android has one (11 and later), else the list.
            Bridge.NOTIFICATION_ACCESS -> if (Build.VERSION.SDK_INT >= 30) {
                Intent(Settings.ACTION_NOTIFICATION_LISTENER_DETAIL_SETTINGS).putExtra(
                    Settings.EXTRA_NOTIFICATION_LISTENER_COMPONENT_NAME, NotificationListener.component(context).flattenToString())
            } else Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
            // Android's list of accessibility services, Rook's row picked out (its own page needs a system permission).
            Bridge.ACCESSIBILITY -> Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
                .putExtra(":settings:fragment_args_key", android.content.ComponentName(context, Hands::class.java).flattenToString())
            else -> Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, me)    // the app's info page: permissions, restricted settings
        }
    }

    /** Whether a key is a switch on a settings page rather than a runtime permission. */
    internal fun special(key: String) = key in setOf(Manifest.permission.SYSTEM_ALERT_WINDOW, Manifest.permission.ACCESS_NOTIFICATION_POLICY,
        Bridge.NOTIFICATION_ACCESS, Bridge.ACCESSIBILITY, RESTRICTED) ||
        (key == Manifest.permission.POST_NOTIFICATIONS && Build.VERSION.SDK_INT < 33)

    private fun key(entry: Entry) = if (entry.name == RESTRICTED) RESTRICTED else entry.keys.joinToString(",")

    private fun shown(entry: Entry) = when (entry.name) {
        RESTRICTED -> Build.VERSION.SDK_INT >= 33 && Bridge.fromAFile() != false
        "location_always" -> Build.VERSION.SDK_INT >= 29 && declared(entry)
        else -> declared(entry)
    }

    /** Whether this build's manifest asks for the entry's permissions: the TV build leaves out what only a phone has. */
    private fun declared(entry: Entry): Boolean {
        val app = Bridge.context()
        val asks = app.packageManager.getPackageInfo(app.packageName, PackageManager.GET_PERMISSIONS).requestedPermissions ?: emptyArray()
        return entry.keys.all { special(it) || it in asks }
    }

    private fun state(entry: Entry): JSONObject {
        val out = JSONObject().put("name", entry.name).put("label", entry.label).put("for", entry.usedFor)
            .put("given", given(entry) ?: JSONObject.NULL)
        if (entry.needs != null && shown(ENTRIES.first { it.name == entry.needs })) out.put("needs", entry.needs)
        if (entry.name == RESTRICTED && out.isNull("given")) {
            out.put("note", "Android does not tell apps whether this is allowed. If the accessibility or notification access " +
                "switch is greyed out (\"Restricted setting\"), it is not: on the app's info page, the menu at the top right, " +
                "Allow restricted settings")
        }
        return out
    }

    private fun given(entry: Entry): Boolean? {
        val app = Bridge.context()
        return when (entry.name) {
            NOTIFICATIONS -> app.getSystemService(NotificationManager::class.java).areNotificationsEnabled()
            RESTRICTED -> restrictedAllowed(app)
            CAPTURE -> Capture.live()
            else -> entry.keys.all { Bridge.granted(it) }
        }
    }

    /**
     * Whether Android lets Rook's restricted settings be switched on: its app op for them (Android 13 and
     * later) is allowed. Null where Android does not say (the op is not one it knows).
     */
    private fun restrictedAllowed(context: Context): Boolean? {
        if (Build.VERSION.SDK_INT < 33) return true
        return try {
            val ops = context.getSystemService(AppOpsManager::class.java)
            ops.unsafeCheckOpNoThrow("android:access_restricted_settings", context.applicationInfo.uid, context.packageName) ==
                AppOpsManager.MODE_ALLOWED
        } catch (e: Exception) {
            android.util.Log.i("RookAccess", "restricted settings: Android does not say (${e.javaClass.simpleName})")
            null
        }
    }

    private fun error(text: String) = JSONObject().put("error", text).toString()
}
