package com.yg.sourcecheck;

/** Android-free decisions shared by the UI worker lifecycle and host regression tests. */
final class WorkerModePolicy {
    static final int PER_SOURCE = 0;
    static final int BATCH_REUSE = 1;

    private WorkerModePolicy() { }

    static int restoreMode(String stored) {
        return "per_source".equals(stored) ? PER_SOURCE : BATCH_REUSE;
    }

    static boolean migrateLegacyDefault(String appVersion, String storedMode) {
        // 2.4.0 shipped per-source as the default, which can deadlock batch runs
        // on devices retaining the old Binder. Move only that version's default.
        return "2.4.0".equals(appVersion) && "per_source".equals(storedMode);
    }

    static boolean bindForTask(int mode, boolean alreadyBound) {
        return !alreadyBound || mode == PER_SOURCE;
    }

    static boolean stopAfterTask(int mode) {
        return mode == PER_SOURCE;
    }

    static boolean waitForRetiringBinder(int mode) {
        // A worker can be poisoned by a timed-out Python step even in batch mode.
        // Every explicit cleanup must therefore wait for the old Binder to die.
        return true;
    }

    static boolean recycleAfterResult(boolean workerCleanupRequired) {
        return workerCleanupRequired;
    }

    static boolean acceptsCallback(Object callbackConnection, Object activeConnection,
                                   int callbackToken, int activeToken) {
        return callbackConnection != null && callbackConnection == activeConnection &&
            callbackToken == activeToken;
    }

    static boolean stopAtBatchEnd() { return true; }

    static String label(int mode) {
        return mode == BATCH_REUSE ? "整批复用 worker" : "每源独立 worker";
    }
}
