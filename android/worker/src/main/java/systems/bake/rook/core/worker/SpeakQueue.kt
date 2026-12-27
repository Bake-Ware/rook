package systems.bake.rook.core.worker

import java.io.File

/**
 * What voice.speak has to say, in order (0.4's SpeakQueue, ported): pure, so the ordering is tested on the JVM;
 * [Speaker] makes the sound, one job at a time.
 *
 * - Jobs are said first come, first said. The parts of one message (the same `say`) stay together: a later
 *   part goes behind the earlier ones, ahead of other messages.
 * - An `interrupt` job stops everything said or waiting before it.
 * - A part of a message that was stopped is stopped too, however late it comes.
 * - Jobs that have ended are kept, the last `keep`, for whoever still reads how they went.
 */
class SpeakQueue(private val keep: Int = 64) {
    class Job(val id: String, val say: String, val text: String, val audio: File? = null, val voice: String = "",
              val rate: Float = 1f, val pitch: Float = 1f, val interrupt: Boolean = false, val listenMs: Int = 0) {
        @Volatile var state = QUEUED
        @Volatile var error: String? = null
        @Volatile var note: String? = null
        val done get() = state == DONE || state == STOPPED || state == ERROR
    }

    private val pending = ArrayList<Job>()
    private val jobs = LinkedHashMap<String, Job>()
    /** The job being said. */
    @Volatile var current: Job? = null
        private set

    @Synchronized fun add(job: Job) {
        val stopped = jobs.values.firstOrNull { it.say == job.say && it.state == STOPPED }
        jobs[job.id] = job
        while (jobs.size > keep) jobs.remove((jobs.values.firstOrNull { it.done } ?: break).id)
        if (stopped != null) return end(job, STOPPED, stopped.error)
        if (job.interrupt) stopAll("cut off by a voice.speak with interrupt")
        val mine = pending.indexOfLast { it.say == job.say }
        pending.add(if (mine >= 0) mine + 1 else if (current?.say == job.say) 0 else pending.size, job)
    }

    /** The next job to say, now the current one; null while one is being said or none waits. */
    @Synchronized fun next(): Job? {
        if (current != null || pending.isEmpty()) return null
        return pending.removeAt(0).also { it.state = SPEAKING; current = it }
    }

    /** `job` ended. One that was stopped meanwhile stays stopped. */
    @Synchronized fun ended(job: Job, state: String, error: String? = null) {
        if (current === job) current = null
        pending.remove(job)
        if (!job.done) end(job, state, error)
    }

    /** Stop every part of message `say`; whether one was being said. */
    @Synchronized fun stop(say: String, why: String): Boolean {
        val now = current?.takeIf { it.say == say }
        val mine = listOfNotNull(now) + pending.filter { it.say == say }
        if (now != null) current = null
        pending.removeAll(mine)
        mine.forEach { end(it, STOPPED, why) }
        return now != null
    }

    /** Stop everything; how many jobs that was. */
    @Synchronized fun stopAll(why: String): Int {
        val all = listOfNotNull(current) + pending
        current = null
        pending.clear()
        all.forEach { end(it, STOPPED, why) }
        return all.size
    }

    @Synchronized fun get(id: String): Job? = jobs[id]
    @Synchronized fun idle() = current == null && pending.isEmpty()

    private fun end(job: Job, state: String, error: String?) {
        job.error = error
        job.state = state
    }

    companion object {
        const val QUEUED = "queued"
        const val SPEAKING = "speaking"
        const val DONE = "done"
        const val STOPPED = "stopped"
        const val ERROR = "error"
    }
}
