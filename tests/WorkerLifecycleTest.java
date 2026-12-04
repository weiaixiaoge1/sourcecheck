package com.yg.sourcecheck;

/** Exercises the exact production ownership state machine through timeout/save/retire callback orderings. */
public final class WorkerLifecycleTest {
    private static int assertions;
    private static void check(boolean value, String message) {
        assertions++;
        if (!value) throw new AssertionError(message);
    }

    private static void timeoutResultWriteThenWorkerDeath() {
        WorkerLifecycle life = new WorkerLifecycle();
        BatchQueue queue = new BatchQueue();
        Object firstConnection = new Object(), firstBinder = new Object();
        queue.start(new int[]{4, 9, 15});
        int firstToken = queue.begin();
        life.beginTask(firstConnection, firstToken);
        check(life.connected(firstConnection, firstBinder, firstToken), "worker binder attaches to current task");
        check(life.classifyConnectionCallback(firstConnection, firstToken) == WorkerLifecycle.Callback.ACTIVE_WAITING,
            "disconnect before result is a task failure");

        // Timeout path creates a durable error result, seals it, then waits for storage verification.
        check(life.sealForStorage(firstToken), "timeout result seals once before storage");
        check(!life.sealForStorage(firstToken), "duplicate timeout result cannot reseal task");
        check(life.classifyConnectionCallback(firstConnection, firstToken) == WorkerLifecycle.Callback.ACTIVE_WRITING,
            "disconnect during result write is deferred until result persistence finishes");
        check(queue.complete(firstToken), "persisted timeout result consumes exactly one selected source");
        life.retireActive(firstConnection, firstBinder, 7001, 1000);
        check(life.hasRetiringWorker() && !life.hasActiveWorker(), "poisoned worker transfers to retirement gate");
        check(life.classifyConnectionCallback(firstConnection, firstToken) == WorkerLifecycle.Callback.RETIRING,
            "disconnect after unbind is classified as retirement, not next-source failure");
        check(!life.beginRetirementProbe() || life.retirementProbeActive(), "only one retirement ping is in flight");
        check(!life.beginRetirementProbe(), "duplicate pings do not race retirement completion");
        check(life.finishRetirementProbe(firstBinder), "current retirement ping completion is accepted");
        check(!life.finishRetirementProbe(firstBinder), "duplicate ping completion is ignored");
        check(life.clearRetiring(firstBinder), "Binder death clears the retirement gate");
        check(!life.clearRetiring(firstBinder), "duplicate death cannot clear a later worker");

        int nextToken = queue.begin();
        Object nextConnection = new Object(), nextBinder = new Object();
        life.beginTask(nextConnection, nextToken);
        check(life.connected(nextConnection, nextBinder, nextToken), "next source binds after death callback");
        check(life.classifyConnectionCallback(firstConnection, firstToken) == WorkerLifecycle.Callback.STALE,
            "late old disconnect cannot pause next source");
        check(queue.complete(nextToken), "next worker result advances the same batch");
    }

    private static void repeatedTimeoutsDoNotStallWholeBatch() {
        WorkerLifecycle life = new WorkerLifecycle();
        BatchQueue queue = new BatchQueue();
        int[] sources = new int[95];
        for (int i = 0; i < sources.length; i++) sources[i] = i * 3 + 1;
        queue.start(sources);
        int recycleCount = 0;
        Object connection = null, binder = null, previousConnection = null;
        int previousToken = -1;
        for (int i = 0; i < sources.length; i++) {
            int token = queue.begin();
            if (connection == null) {
                connection = new Object();
                binder = new Object();
                life.beginTask(connection, token);
                check(life.connected(connection, binder, token), "new worker connects at source " + i);
            } else {
                life.beginTask(connection, token);
            }
            final Object taskConnection = connection;
            if (previousConnection != null) {
                check(life.classifyConnectionCallback(previousConnection, previousToken) == WorkerLifecycle.Callback.STALE,
                    "old connection/generation callback cannot stop source " + i);
            }
            check(queue.current() == sources[i], "batch cursor keeps selected source order");
            check(life.sealForStorage(token), "each source seals its result before persistence");
            check(queue.complete(token), "saved result consumes exactly one source");
            boolean timedOut = i == 0 || i % 7 == 0;
            if (timedOut) {
                recycleCount++;
                check(life.classifyConnectionCallback(connection, token) == WorkerLifecycle.Callback.ACTIVE_WRITING,
                    "first timeout disconnect during result commit is held for source " + i);
                Object oldConnection = connection, oldBinder = binder;
                life.retireActive(connection, binder, 9000 + i, 1000L + i * 100L);
                check(life.classifyConnectionCallback(oldConnection, token) == WorkerLifecycle.Callback.RETIRING,
                    "dead worker callbacks remain attached to retirement gate");
                check(life.clearRetiring(oldBinder), "worker death releases next-source gate");
                check(life.classifyConnectionCallback(oldConnection, token) == WorkerLifecycle.Callback.STALE,
                    "late disconnect after death is ignored");
                connection = null; binder = null;
            } else {
                check(life.classifyConnectionCallback(connection, token) == WorkerLifecycle.Callback.ACTIVE_WRITING,
                    "reused worker remains owned while this source result is being committed");
            }
            previousConnection = connection;
            previousToken = token;
        }
        check(queue.done() && queue.completed() == 95, "all 95 sources finish in one batch");
        check(recycleCount == 14, "first timeout and 13 later timeouts retire 14 workers");
        if (connection != null) {
            life.retireActive(connection, binder, 9999, 20000);
            check(life.clearRetiring(binder), "batch end retires final reused worker");
        }
        check(!life.hasRetiringWorker() && !life.hasActiveWorker(), "no worker ownership is leaked after batch finish");
    }

    private static void callbackOrderAndRetrySignals() {
        WorkerLifecycle life = new WorkerLifecycle();
        Object conn = new Object(), binder = new Object();
        life.beginTask(conn, 11);
        life.connected(conn, binder, 11);
        life.sealForStorage(11);
        life.retireActive(conn, binder, 8002, 500);
        check(life.shouldRetryKill(60500, 5000), "first prolonged retirement retries process kill");
        check(!life.shouldRetryKill(62500, 5000), "kill retry is rate-limited");
        check(life.shouldRetryKill(65500, 5000), "kill retry resumes after interval");
        check(life.isRetiring(binder, conn), "old service callback retains exact retirement identity");
        check(!life.isRetiring(new Object(), conn), "foreign binder cannot retire current instance");

        // Death may arrive before ServiceConnection callbacks; all later callbacks are inert.
        check(life.clearRetiring(binder), "death-before-disconnect clears retired worker");
        check(life.classifyConnectionCallback(conn, 11) == WorkerLifecycle.Callback.STALE,
            "disconnect-after-death is stale");
        check(!life.shouldRetryKill(90000, 5000), "cleared worker has no kill retry path");

        Object sharedConnection = new Object(), sharedBinder = new Object();
        life.beginTask(sharedConnection, 20);
        life.connected(sharedConnection, sharedBinder, 20);
        life.sealForStorage(20);
        check(life.classifyConnectionCallback(sharedConnection, 20) == WorkerLifecycle.Callback.ACTIVE_WRITING,
            "reused Binder reports disconnect during current result write");
        life.beginTask(sharedConnection, 21);
        check(life.classifyConnectionCallback(sharedConnection, 20) == WorkerLifecycle.Callback.STALE,
            "old generation on reused connection cannot affect next task");
        check(life.classifyConnectionCallback(sharedConnection, 21) == WorkerLifecycle.Callback.ACTIVE_WAITING,
            "same worker continues to report current generation failures");
        life.retireActive(sharedConnection, sharedBinder, 8003, 100000);
        boolean blocked = false;
        try { life.beginTask(new Object(), 22); }
        catch (IllegalStateException expected) { blocked = true; }
        check(blocked, "next source cannot bind before old Binder retirement is confirmed");
        check(life.clearRetiring(sharedBinder), "death callback releases next-source bind gate");
        Object nextConnection = new Object(), nextBinder = new Object();
        life.beginTask(nextConnection, 22);
        check(life.connected(nextConnection, nextBinder, 22), "fresh worker binds after retirement confirmation");
    }

    public static void main(String[] args) {
        timeoutResultWriteThenWorkerDeath();
        repeatedTimeoutsDoNotStallWholeBatch();
        callbackOrderAndRetrySignals();
        System.out.println("WorkerLifecycleTest: " + assertions + " assertions passed");
    }
}
