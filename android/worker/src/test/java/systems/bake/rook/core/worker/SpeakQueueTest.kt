package systems.bake.rook.core.worker

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The order voice.speak's lines are said in (0.4's SpeakQueueTest, and messages in parts). */
class SpeakQueueTest {
    private fun SpeakQueue.add(id: String, say: String = id, interrupt: Boolean = false) =
        SpeakQueue.Job(id, say, "text $id", interrupt = interrupt).also { add(it) }

    @Test fun oneAtATimeFirstComeFirstSaid() {
        val q = SpeakQueue()
        val a = q.add("a")
        q.add("b")
        assertEquals("a", q.next()?.id)
        assertEquals(SpeakQueue.SPEAKING, a.state)
        assertNull(q.next())
        q.ended(a, SpeakQueue.DONE)
        val b = q.next()!!
        assertEquals("b", b.id)
        q.ended(b, SpeakQueue.DONE)
        assertTrue(a.done && b.done && q.idle())
    }

    @Test fun aMessagesPartsStayTogether() {
        val q = SpeakQueue()
        val first = q.add("a1", "a")
        q.next()
        q.add("b")
        q.add("a2", "a")                // while a1 is being said: next, ahead of b
        q.add("a3", "a")
        q.ended(first, SpeakQueue.DONE)
        assertEquals(listOf("a2", "a3", "b"), List(3) { q.next()!!.also { job -> q.ended(job, SpeakQueue.DONE) }.id })
    }

    @Test fun anInterruptStopsWhatCameBeforeAndNotWhatComesAfter() {
        val q = SpeakQueue()
        val saying = q.add("a1", "a")
        q.next()
        val waiting = q.add("b")
        q.add("now", interrupt = true)
        q.add("after")
        assertEquals(SpeakQueue.STOPPED, saying.state)
        assertEquals(SpeakQueue.STOPPED, waiting.state)
        assertNotNull(waiting.error)
        q.ended(saying, SpeakQueue.DONE)                            // the player's late word changes nothing
        assertEquals(SpeakQueue.STOPPED, saying.state)
        assertEquals(SpeakQueue.STOPPED, q.add("a2", "a").state)    // a part made after its message was cut off
        assertEquals("now", q.next()?.id)
    }

    @Test fun oneMessageIsStoppedAndTheOthersStay() {
        val q = SpeakQueue()
        val a1 = q.add("a1", "a")
        val a2 = q.add("a2", "a")
        q.add("b")
        assertFalse(q.stop("c", "stopped"))
        q.next()
        assertTrue(q.stop("a", "stopped"))
        assertEquals(listOf(SpeakQueue.STOPPED, SpeakQueue.STOPPED), listOf(a1.state, a2.state))
        assertEquals("b", q.next()?.id)
        assertEquals(1, q.stopAll("stopped by voice.stop"))
        assertTrue(q.idle())
    }

    @Test fun onlyWhatHasEndedIsForgotten() {
        val q = SpeakQueue(keep = 2)
        q.add("a")
        q.ended(q.next()!!, SpeakQueue.DONE)
        q.add("b")
        q.add("c")
        assertNull(q.get("a"))
        assertNotNull(q.get("b"))
        assertNotNull(q.get("c"))
    }
}
