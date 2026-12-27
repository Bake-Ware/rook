package systems.bake.rook.core.worker

import android.app.AlarmManager
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.WindowManager
import android.widget.LinearLayout
import android.widget.TextView

/**
 * A TV's notifications: the cards that are up ([Cards.up]), one under the other in the top right corner, over
 * whatever app is in front. The window belongs to the accessibility service ([Hands]), so it needs no permission
 * of its own; it takes no focus and no key. The ui caps leave it out, so an agent never takes it for part of the
 * app it is reading; a screenshot shows it. The cards are kept in a file, so they come back with the service.
 */
object Banner {
    private val main = Handler(Looper.getMainLooper())
    private val due = AlarmManager.OnAlarmListener { draw() }
    private var owner: Context? = null
    private var box: LinearLayout? = null
    private var said: String? = null                    // the voice call's line, above the cards
    private val unsay = Runnable { said = null; redraw() }

    /** Whether this is a TV. */
    internal fun here(app: Context) = app.packageManager.hasSystemFeature(PackageManager.FEATURE_LEANBACK)

    /** Show the cards that are up, as they are now, and look again when the first of them expires. */
    internal fun draw() { main.post(::redraw) }

    /** The voice call's own line ([Talk]), until the next, or for `seconds`; null: none. It is not kept. */
    internal fun say(text: String?, seconds: Int = 0) {
        main.post {
            main.removeCallbacks(unsay)
            if (text != said) { said = text; redraw() }
            if (seconds > 0) main.postDelayed(unsay, seconds * 1000L)
        }
    }

    private fun redraw() {
        val hands = Hands.context() ?: return       // onServiceConnected draws them
        if (owner !== hands) box = null             // Android took the old service's window with it
        owner = hands
        val cards = Cards.up(hands)
        val windows = hands.getSystemService(WindowManager::class.java)
        if (cards.isEmpty() && said == null) {
            box?.let { windows.removeView(it) }
            box = null
        } else {
            val shown = box ?: LinearLayout(hands).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.END
                importantForAccessibility = View.IMPORTANT_FOR_ACCESSIBILITY_NO_HIDE_DESCENDANTS
            }
            shown.removeAllViews()
            said?.let { shown.addView(row(hands, "Rook", it)) }
            for (card in cards) shown.addView(row(hands, card.optString("source"), Cards.line(card)))
            if (box == null) windows.addView(shown, WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT, WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.TYPE_ACCESSIBILITY_OVERLAY,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
                PixelFormat.TRANSLUCENT).apply {
                    gravity = Gravity.TOP or Gravity.END
                    x = dp(hands, 48); y = dp(hands, 27)      // a TV may cut off its edges
                })
            box = shown
        }
        val alarms = hands.getSystemService(AlarmManager::class.java)
        alarms.cancel(due)
        cards.map { it.optDouble("expires_at", 0.0) }.filter { it > 0 }.minOrNull()?.let {
            alarms.setExact(AlarmManager.RTC, (it * 1000).toLong() + 1, "rook-banner", due, main)
        }
    }

    private fun row(hands: Context, title: String, text: String) = LinearLayout(hands).apply {
        orientation = LinearLayout.VERTICAL
        background = GradientDrawable().apply {
            setColor(0xE6202124.toInt())
            setStroke(dp(hands, 1), 0x40FFFFFF)      // seen on a dark screen too
            cornerRadius = dp(hands, 8).toFloat()
        }
        setPadding(dp(hands, 16), dp(hands, 10), dp(hands, 16), dp(hands, 10))
        layoutParams = LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT)
            .apply { bottomMargin = dp(hands, 8) }
        if (title.isNotBlank()) addView(words(hands, title, 12f, Color.LTGRAY))
        addView(words(hands, text, 18f, Color.WHITE))
    }

    private fun words(hands: Context, text: String, size: Float, color: Int) = TextView(hands).apply {
        this.text = text
        textSize = size
        setTextColor(color)
        maxWidth = dp(hands, 400)
    }

    private fun dp(context: Context, n: Int) = (n * context.resources.displayMetrics.density).toInt()
}
