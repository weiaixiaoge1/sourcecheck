package com.yg.sourcecheck;

/** Host-only lifecycle regression: no Android runtime or test framework required. */
public final class BatchQueueTest {
    private static int assertions;
    private static void check(boolean value, String message) {
        assertions++;
        if (!value) throw new AssertionError(message);
    }
    private static void lifecycle() {
        BatchQueue queue = new BatchQueue();
        int[] selected = {2, 5, 9};
        queue.start(selected); selected[0] = 100;
        check(queue.current() == 2, "selection must be copied");
        int first = queue.begin();
        check(!queue.complete(first + 1), "foreign callback must be ignored");
        check(queue.completed() == 0, "foreign callback must not consume source");
        check(queue.complete(first), "current result completes exactly once");
        check(!queue.complete(first), "duplicate result must be ignored");
        check(queue.current() == 5 && queue.completed() == 1, "sparse selection is respected");
        int second = queue.begin();
        queue.pause(); // stop, worker death, service disconnect and watchdog all use pause.
        check(queue.current() == 5 && queue.completed() == 1, "pause preserves interrupted source");
        check(!queue.accepts(second) && !queue.complete(second), "late death/result after pause is inert");
        queue.start(new int[]{5, 9});
        int resumed = queue.begin();
        check(!queue.complete(second), "old generation must not finish resumed worker");
        check(queue.complete(resumed), "resume completes interrupted source");
        int last = queue.begin();
        check(queue.complete(last) && queue.done(), "only selected sources finish batch");
        queue.pause(); queue.start(new int[0]);
        check(queue.done() && queue.size() == 0, "empty selection starts no work");
    }
    private static void repeatedFailures() {
        BatchQueue queue = new BatchQueue();
        for (int attempt = 0; attempt < 1000; attempt++) {
            queue.start(new int[]{64, 65, 66});
            int token = queue.begin(); queue.pause();
            check(queue.completed() == 0 && queue.current() == 64, "startup failure consumes nothing");
            check(!queue.complete(token), "failure callback cannot resume batch");
        }
        queue.start(new int[]{64, 65, 66});
        for (int count = 0; count < 3; count++) {
            int token = queue.begin();
            check(queue.complete(token), "recreated worker accepts new token");
            check(!queue.complete(token), "recreated worker rejects duplicate");
        }
        check(queue.done(), "recovered batch completes");
    }
    private static void savedResultRetirementFailure() {
        BatchQueue queue = new BatchQueue();
        queue.start(new int[]{10, 20, 30});
        int first = queue.begin();
        // Saving failure leaves the current source unconsumed; stop invalidates late storage.
        check(queue.completed() == 0, "storage must finish before consuming result");
        queue.pause();
        check(!queue.complete(first), "late storage success after stop does not advance");
        queue.start(new int[]{10, 20, 30});
        int saved = queue.begin();
        check(queue.complete(saved), "saved poisoned result consumes exactly once");
        queue.pause(); // Old Binder did not exit: pause before starting another source.
        check(queue.completed() == 1 && queue.current() == 20,
            "retirement failure retains completed result and all remaining sources");
        check(!queue.complete(saved), "late retiring-worker result cannot consume next source");
    }
    private static void migrationAndLabels() {
        check(BatchQueue.legacyBackgroundError(null, "运行环境", "android.app.BackgroundServiceStartNotAllowedException"), "recognize old framework exception");
        check(BatchQueue.legacyBackgroundError(null, "运行环境", "Not allowed to start service: app is in background"), "recognize old platform message");
        check(!BatchQueue.legacyBackgroundError(null, "运行环境", "worker 总超时 570 秒"), "retain real timeout evidence");
        check(!BatchQueue.legacyBackgroundError(null, "网络", "BackgroundServiceStartNotAllowedException"), "do not migrate unrelated category");
        check("未测全".equals(BatchQueue.displayState("部分", "接口未覆盖")), "partial coverage is not source failure");
        check("未测全".equals(BatchQueue.displayResultState("部分", "接口未覆盖")), "incomplete source stays in untested filter");
        check("未测全".equals(BatchQueue.displayResultState("通过", "接口未覆盖")), "player success cannot conceal another required uncovered interface");
        check("待检测".equals(BatchQueue.displayState("错误", "检测中断")), "worker interruption remains retryable, not source failure");
        check("待补依赖".equals(BatchQueue.displayState("失效", "缺少依赖")), "dependency is not source failure");
        check("需配置".equals(BatchQueue.displayState("失效", "需要配置")), "configuration is not source failure");
        check("网络待查".equals(BatchQueue.displayState("失效", "网络异常")), "network is not source failure");
        check("超时".equals(BatchQueue.displayState("失效", "超时")), "timeout is not source failure");
        check("失效".equals(BatchQueue.displayState("失效", "返回契约错误")), "retain actual source failure");
    }
    private static void usabilityStates() {
        String[] states = {"可用", "部分可用", "待验证", "环境异常", "需配置", "疑似失效"};
        String[] statuses = {"可用", "部分通过", "失效", "错误", "通过", null};
        String[] categories = {"正常", "接口未覆盖", "搜索异常", "分类异常", "元数据异常", "metadata", "缺少依赖", "需要配置", "需要登录", "网络异常", "连接异常", "超时", "检测中断", null};
        for (String state : states) {
            check(BatchQueue.isUsabilityState(state), "recognize usability state: " + state);
            for (String status : statuses) for (String category : categories) {
                check(state.equals(BatchQueue.displayUsabilityState(state, status, category)),
                    "explicit usability must win: " + state + "/" + status + "/" + category);
            }
        }
        String[] unknown = {null, "", "未来状态", "部分通过", "通过", "流响应通过"};
        for (String state : unknown) {
            check(!BatchQueue.isUsabilityState(state), "unknown usability remains legacy: " + state);
            for (String status : statuses) for (String category : categories) {
                check(BatchQueue.displayResultState(status, category).equals(
                    BatchQueue.displayUsabilityState(state, status, category)),
                    "missing/unknown usability must retain legacy mapping: " + state);
            }
        }
        check("可用".equals(BatchQueue.displayUsabilityState("可用", "部分通过", "接口未覆盖")), "verified media is not downgraded by another category");
        check("部分可用".equals(BatchQueue.displayUsabilityState("部分可用", "失效", "搜索异常")), "verified partial media is not downgraded by optional search");
        check("未测全".equals(BatchQueue.displayUsabilityState("未来状态", "通过", "接口未覆盖")), "unknown new state retains legacy uncovered priority");
        check("通过".equals(BatchQueue.displayUsabilityState(null, "可用", "正常")), "old usable does not gain a new media claim");
        check("播放接口通过".equals(BatchQueue.displayUsabilityState(null, "播放接口通过", "正常")), "retain old player label");
        check("流响应通过".equals(BatchQueue.displayUsabilityState(null, "流响应通过", "正常")), "retain old media label");
        check(!BatchQueue.isRetestableState("可用"), "verified usable must not enter retry-errors selection");
        for (String state : new String[]{"部分可用", "待验证", "环境异常", "需配置", "疑似失效", "失效", "未测全", "部分", "播放接口通过", "流响应通过", "错误", "待补依赖", "网络待查", "超时"})
            check(BatchQueue.isRetestableState(state), "new and legacy actionable states remain retryable: " + state);
        for (String state : new String[]{"通过", "快速通过", "静态通过", "待检测", "检测中", "需确认", "未来状态", "", null})
            check(!BatchQueue.isRetestableState(state), "preserve existing retry selection: " + state);
    }
    private static void recoveryEvidenceAndResultVersion() {
        String[] states = {"可用", "部分可用", "待验证", "环境异常", "需配置", "疑似失效"};
        String[] legacyErrors = {"android.app.BackgroundServiceStartNotAllowedException",
            "Not allowed to start service: app is in background"};
        for (String state : states) for (String error : legacyErrors) {
            check(!BatchQueue.legacyBackgroundError(state, "运行环境", error),
                "explicit usability survives legacy background-error migration: " + state);
            check(state.equals(BatchQueue.displayUsabilityState(state, "错误", "运行环境")),
                "restored evidence remains authoritative after migration gate: " + state);
        }
        for (String state : new String[]{null, "", "未来状态"}) for (String error : legacyErrors)
            check(BatchQueue.legacyBackgroundError(state, "运行环境", error),
                "old/unknown reports still receive legacy environment migration");
        for (String state : new String[]{"可用", "部分可用", "待验证", "环境异常", "需配置", "疑似失效", "通过", "流响应通过", "播放接口通过", "失效"}) {
            check(!BatchQueue.isPreviousResult("2.6.0", "2.6.0", state),
                "completed current-checker result is current: " + state);
            for (String version : new String[]{"2.5.7", "", null})
                check(BatchQueue.isPreviousResult("2.6.0", version, state),
                    "saving current app shell never upgrades old/unknown checker: " + state + "/" + version);
        }
        for (String state : new String[]{"待检测", "检测中"})
            for (String version : new String[]{"2.6.0", "2.5.7", "", null})
                check(BatchQueue.isPreviousResult("2.6.0", version, state),
                    "queued/retesting source exposes retained result as previous: " + state);
    }
    public static void main(String[] args) {
        lifecycle(); repeatedFailures(); savedResultRetirementFailure(); migrationAndLabels(); usabilityStates(); recoveryEvidenceAndResultVersion();
        System.out.println("BatchQueueTest: " + assertions + " assertions passed");
    }
}
