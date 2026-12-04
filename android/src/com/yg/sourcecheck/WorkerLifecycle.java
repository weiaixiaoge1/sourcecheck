package com.yg.sourcecheck;

/** Production worker ownership state machine; Android callbacks are classified by identity and generation. */
final class WorkerLifecycle {
    enum Callback { RETIRING, ACTIVE_WAITING, ACTIVE_WRITING, STALE }

    private Object activeConnection;
    private Object activeBinder;
    private Object retiringConnection;
    private Object retiringBinder;
    private int taskToken;
    private int retiringPid;
    private long retirementStarted;
    private boolean taskActive;
    private boolean awaitingResult;
    private boolean resultWriting;
    private boolean retirementProbe;
    private long lastKillRequested;

    void beginTask(Object connection, int token) {
        if (retiringBinder != null) throw new IllegalStateException("old worker has not retired");
        if (connection == null) throw new IllegalArgumentException("active connection is null");
        activeConnection = connection;
        taskToken = token;
        taskActive = true;
        awaitingResult = true;
        resultWriting = false;
    }

    boolean isCurrentTask(Object connection, int token) {
        return taskActive && connection != null && connection == activeConnection && taskToken == token;
    }

    boolean connected(Object connection, Object binder, int token) {
        if (!isCurrentTask(connection, token) || binder == null) return false;
        activeBinder = binder;
        return true;
    }

    boolean sealForStorage(int token) {
        if (!taskActive || taskToken != token || !awaitingResult) return false;
        awaitingResult = false;
        resultWriting = true;
        return true;
    }

    Callback classifyConnectionCallback(Object connection, int token) {
        if (connection != null && connection == retiringConnection) return Callback.RETIRING;
        if (!isCurrentTask(connection, token)) return Callback.STALE;
        return awaitingResult ? Callback.ACTIVE_WAITING : resultWriting ? Callback.ACTIVE_WRITING : Callback.STALE;
    }

    boolean isRetiring(Object binder, Object connection) {
        return binder != null && binder == retiringBinder && connection == retiringConnection;
    }

    void retireActive(Object connection, Object binder, int pid, long now) {
        if (activeConnection != null && connection != activeConnection) return;
        if (binder != null) {
            retiringBinder = binder;
            retiringConnection = connection;
            retiringPid = pid;
            retirementStarted = now;
            retirementProbe = false;
            lastKillRequested = 0;
        }
        activeConnection = null;
        activeBinder = null;
        taskActive = false;
        awaitingResult = false;
        resultWriting = false;
    }

    boolean clearRetiring(Object expectedBinder) {
        if (expectedBinder == null || expectedBinder != retiringBinder) return false;
        retiringBinder = null;
        retiringConnection = null;
        retiringPid = 0;
        retirementStarted = 0;
        retirementProbe = false;
        lastKillRequested = 0;
        return true;
    }

    boolean beginRetirementProbe() {
        if (retiringBinder == null || retirementProbe) return false;
        retirementProbe = true;
        return true;
    }

    boolean finishRetirementProbe(Object expectedBinder) {
        if (expectedBinder == null || expectedBinder != retiringBinder || !retirementProbe) return false;
        retirementProbe = false;
        return true;
    }

    boolean shouldRetryKill(long now, long intervalMillis) {
        if (retiringBinder == null || intervalMillis < 0) return false;
        if (lastKillRequested != 0 && now - lastKillRequested < intervalMillis) return false;
        lastKillRequested = now;
        return true;
    }

    boolean retirementProbeActive() { return retirementProbe; }
    boolean hasRetiringWorker() { return retiringBinder != null; }
    boolean hasActiveWorker() { return activeBinder != null; }
    Object activeConnection() { return activeConnection; }
    Object activeBinder() { return activeBinder; }
    Object retiringConnection() { return retiringConnection; }
    Object retiringBinder() { return retiringBinder; }
    int retiringPid() { return retiringPid; }
    long retirementStarted() { return retirementStarted; }
    int taskToken() { return taskToken; }
}
