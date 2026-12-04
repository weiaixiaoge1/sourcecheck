package com.yg.sourcecheck;

/** Pure Java progress threshold so decoder smoke semantics are regression-testable off-device. */
final class MediaProgressPolicy {
    private MediaProgressPolicy() {}

    static String timeoutState(boolean prepared, boolean sawPlaying, boolean hasMediaTrack, int maxAdvanceMs) {
        if (!prepared) return "prepare_timeout";
        if (!sawPlaying) return "start_timeout";
        if (!hasMediaTrack) return "no_media_track";
        if (maxAdvanceMs < 1000) return "playback_stalled";
        return "progress_without_render_event";
    }

    static boolean confirmsPlaybackAdvance(int startMs, int currentMs, boolean hasMediaTrack) {
        return hasMediaTrack && startMs >= 0 && currentMs >= startMs + 1000;
    }
}
