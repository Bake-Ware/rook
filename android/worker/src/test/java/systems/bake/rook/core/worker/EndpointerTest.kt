package systems.bake.rook.core.worker

import org.junit.Assert.assertEquals
import org.junit.Test
import systems.bake.rook.core.worker.Endpointer.State

/** When a spoken answer is over (0.4's ReplyEndpointerTest). */
class EndpointerTest {
    private fun run(e: Endpointer, vararg heard: Pair<Int, Float>): State {
        for ((ms, level) in heard) repeat(ms / 20) { e.feed(level).let { if (it != State.LISTENING) return it } }
        return State.LISTENING
    }

    @Test fun anAnswerEndsAfterAPause() =
        assertEquals(State.OVER, run(Endpointer(8000), 500 to 0.002f, 1500 to 0.1f, 2000 to 0.002f))

    @Test fun silenceIsNoAnswer() =
        assertEquals(State.NO_SPEECH, run(Endpointer(3000), 5000 to 0.003f))

    @Test fun aShortBlipIsNoAnswer() =
        assertEquals(State.NO_SPEECH, run(Endpointer(3000), 400 to 0.002f, 100 to 0.2f, 4000 to 0.002f))

    @Test fun speechThatStartsJustInTimeIsHeard() =
        assertEquals(State.OVER, run(Endpointer(1000), 940 to 0.002f, 800 to 0.1f, 1400 to 0.002f))

    @Test fun aRoomTooLoudToHearAPauseEndsIt() =
        assertEquals(State.OVER, run(Endpointer(8000, mostMs = 3000), 5000 to 0.1f))

    @Test fun talkingStraightAwayCounts() =
        assertEquals(State.OVER, run(Endpointer(3000), 1500 to 0.12f, 1400 to 0.004f))

    @Test fun aSteadyHumIsNotSpeech() =
        assertEquals(State.NO_SPEECH, run(Endpointer(2000), 300 to 0.02f, 3000 to 0.04f))
}
