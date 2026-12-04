package com.yg.sourcecheck;

/** Android-free batch cursor: only a completed result consumes a selected source. */
final class BatchQueue {
    private int[] selected = new int[0];
    private int position, generation;
    private boolean running, waiting;
    void start(int[] indices) {
        if (running) throw new IllegalStateException("batch already running");
        selected = indices.clone(); position = 0; running = selected.length > 0;
        waiting = false; generation++;
    }
    int begin() {
        if (!running || waiting || done()) throw new IllegalStateException("no next source");
        waiting = true; return ++generation;
    }
    boolean accepts(int token) { return running && waiting && generation == token; }
    boolean retry(int token) {
        if (!accepts(token)) return false;
        waiting = false; generation++; return true;
    }
    boolean complete(int token) {
        if (!accepts(token)) return false;
        waiting = false; position++; generation++; return true;
    }
    void pause() { running = false; waiting = false; generation++; }
    int current() { return done() ? -1 : selected[position]; }
    int completed() { return position; }
    int size() { return selected.length; }
    int token() { return generation; }
    boolean done() { return position >= selected.length; }
    static boolean isUsabilityState(String state) {
        return "可用".equals(state) || "部分可用".equals(state) || "待验证".equals(state) ||
            "环境异常".equals(state) || "需配置".equals(state) || "疑似失效".equals(state);
    }
    static String displayUsabilityState(String state, String status, String category) {
        // Explicit media evidence wins over category/search diagnostics; old reports retain their mapping.
        return isUsabilityState(state) ? state : displayResultState(status, category);
    }
    static boolean isRetestableState(String state) {
        return "部分可用".equals(state) || "待验证".equals(state) || "环境异常".equals(state) ||
            "需配置".equals(state) || "疑似失效".equals(state) || "失效".equals(state) ||
            "未测全".equals(state) || "部分".equals(state) || "播放接口通过".equals(state) ||
            "流响应通过".equals(state) || "错误".equals(state) || "待补依赖".equals(state) ||
            "网络待查".equals(state) || "超时".equals(state);
    }
    static String displayResultState(String status, String category) {
        if ("接口未覆盖".equals(category)) return "未测全";
        return displayState(status, category);
    }
    static String displayState(String status, String category) {
        if (category == null) category = "";
        if (category.contains("依赖")) return "待补依赖";
        if (category.contains("配置") || category.contains("登录")) return "需配置";
        if (category.contains("超时")) return "超时";
        if (category.contains("网络") || category.contains("连接")) return "网络待查";
        if (category.contains("未覆盖")) return "未测全";
        if (category.contains("检测中断")) return "待检测";
        if ("可用".equals(status)) return "通过";
        if ("部分通过".equals(status)) return "部分";
        if ("通过".equals(status) || "流响应通过".equals(status) || "播放接口通过".equals(status) || "快速通过".equals(status) || "静态通过".equals(status) || "部分".equals(status) || "失效".equals(status) || "错误".equals(status)) return status;
        return "需确认";
    }
    static boolean isPreviousResult(String appVersion, String checkerVersion, String state) {
        return "待检测".equals(state) || "检测中".equals(state) || !appVersion.equals(checkerVersion);
    }
    static boolean legacyBackgroundError(String state, String category, String detail) {
        return !isUsabilityState(state) && "运行环境".equals(category) && detail != null &&
            (detail.contains("BackgroundServiceStartNotAllowedException") ||
             (detail.contains("Not allowed to start service") && detail.contains("background")));
    }
}
