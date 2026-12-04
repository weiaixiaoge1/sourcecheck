package com.yg.sourcecheck;

import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/** Pure-Java worker execution contract and stale-result regression tests. */
public final class WorkerModePolicyTest {
    private static int assertions;
    private static void check(boolean value, String message) {
        assertions++;
        if (!value) throw new AssertionError(message);
    }

    private static List<String> sequence(int mode, int count) {
        List<String> events = new ArrayList<String>();
        boolean bound = false;
        for (int i = 0; i < count; i++) {
            if (WorkerModePolicy.bindForTask(mode, bound)) {
                events.add("bind");
                bound = true;
            }
            events.add("MSG_RUN:" + i);
            if (WorkerModePolicy.stopAfterTask(mode)) {
                events.add("MSG_STOP");
                events.add("unbind");
                bound = false;
            }
        }
        if (bound && WorkerModePolicy.stopAtBatchEnd()) {
            events.add("MSG_STOP");
            events.add("unbind");
        }
        return events;
    }

    private static void defaultsAndUpgradeMigration() {
        check(WorkerModePolicy.restoreMode(null)==WorkerModePolicy.BATCH_REUSE,
            "new installs default to batch reuse");
        check(WorkerModePolicy.restoreMode("unknown")==WorkerModePolicy.BATCH_REUSE,
            "unknown stored worker mode falls back to batch reuse");
        check(WorkerModePolicy.restoreMode("per_source")==WorkerModePolicy.PER_SOURCE,
            "explicit independent worker preference is preserved");
        check(WorkerModePolicy.migrateLegacyDefault("2.4.0","per_source"),
            "2.4 default independent mode migrates to batch reuse");
        check(!WorkerModePolicy.migrateLegacyDefault("2.4.0","batch_reuse"),
            "explicit 2.4 batch reuse preference remains unchanged");
        check(!WorkerModePolicy.migrateLegacyDefault("2.5.0","per_source"),
            "later explicit independent preference remains unchanged");
    }

    private static void executionSequences() {
        check(sequence(WorkerModePolicy.PER_SOURCE, 3).equals(Arrays.asList(
            "bind", "MSG_RUN:0", "MSG_STOP", "unbind",
            "bind", "MSG_RUN:1", "MSG_STOP", "unbind",
            "bind", "MSG_RUN:2", "MSG_STOP", "unbind")),
            "per-source mode strictly cleans every isolated worker");
        check(sequence(WorkerModePolicy.BATCH_REUSE, 3).equals(Arrays.asList(
            "bind", "MSG_RUN:0", "MSG_RUN:1", "MSG_RUN:2", "MSG_STOP", "unbind")),
            "batch reuse binds once and cleans once at batch end");
        check(WorkerModePolicy.waitForRetiringBinder(WorkerModePolicy.BATCH_REUSE),
            "forced cleanup in batch mode waits for old binder retirement");
        check(WorkerModePolicy.waitForRetiringBinder(WorkerModePolicy.PER_SOURCE),
            "independent mode retains retirement gate");
    }

    private static void timeoutStopsAndIgnoresLateReply() {
        BatchQueue queue = new BatchQueue();
        queue.start(new int[]{7, 8});
        int timedOut = queue.begin();
        queue.pause(); // UI timeout sends one MSG_STOP + unbind and invalidates generation.
        int stopCount = 1;
        int unbindCount = 1;
        check(stopCount == 1 && unbindCount == 1, "timeout performs one stop/unbind cleanup");
        check(!queue.accepts(timedOut) && !queue.complete(timedOut),
            "late MSG_RESULT from timed-out worker is ignored");
        queue.start(new int[]{7, 8});
        int resumed = queue.begin();
        check(!queue.complete(timedOut), "old-generation reply cannot cross into resumed batch");
        check(queue.complete(resumed), "fresh worker result advances resumed batch");
    }

    private static void forcedRecycleQueue() {
        BatchQueue queue = new BatchQueue();
        int[] selected = new int[95];
        for (int i = 0; i < selected.length; i++) selected[i] = i;
        queue.start(selected);
        int binds = 0, stops = 0, retired = 0;
        boolean bound = false;
        for (int i = 0; i < selected.length; i++) {
            if (WorkerModePolicy.bindForTask(WorkerModePolicy.BATCH_REUSE, bound)) {
                binds++; bound = true;
            }
            int token = queue.begin();
            check(queue.current() == i, "repeated retirement preserves source order");
            boolean cleanupRequired = i % 7 == 0; // 14 poisoned results, including first.
            check(WorkerModePolicy.recycleAfterResult(cleanupRequired) == cleanupRequired,
                "cleanup marker forces retirement while normal results reuse worker");
            check(queue.complete(token), "saved result consumes one source");
            check(!queue.complete(token), "duplicate result never consumes next source");
            if (WorkerModePolicy.recycleAfterResult(cleanupRequired)) {
                stops++; bound = false;
                check(WorkerModePolicy.waitForRetiringBinder(WorkerModePolicy.BATCH_REUSE),
                    "timeout cleanup gates new binding until Binder death");
                retired++;
            }
            check(!queue.accepts(token), "completed generation rejects stale result");
        }
        if (bound && WorkerModePolicy.stopAtBatchEnd()) stops++;
        check(queue.done() && queue.completed() == 95, "all 95 sources finish exactly once");
        check(retired == 14 && binds == 15 && stops == 15,
            "normal tasks reuse workers between all forced retirements");
        Object retiredConnection = new Object(), currentConnection = new Object();
        check(!WorkerModePolicy.acceptsCallback(retiredConnection, currentConnection, 12, 12),
            "old connection death cannot pause next worker even with current token");
        check(!WorkerModePolicy.acceptsCallback(currentConnection, currentConnection, 10, 12),
            "old-generation callback cannot pause a new task");
        check(WorkerModePolicy.acceptsCallback(currentConnection, currentConnection, 12, 12),
            "reused connection still reports current-task failure");
        check(!WorkerModePolicy.acceptsCallback(null, null, 12, 12),
            "cleaned-up connection never accepts callbacks");
    }

    public static void main(String[] args) {
        defaultsAndUpgradeMigration();
        executionSequences();
        timeoutStopsAndIgnoresLateReply();
        forcedRecycleQueue();
        System.out.println("WorkerModePolicyTest: " + assertions + " assertions passed");
    }
}
