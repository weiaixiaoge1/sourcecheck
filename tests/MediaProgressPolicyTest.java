package com.yg.sourcecheck;

public final class MediaProgressPolicyTest {
    private static int assertions;
    private static void check(boolean value, String label) {
        assertions++;
        if (!value) throw new AssertionError(label);
    }
    public static void main(String[] args) {
        check(!MediaProgressPolicy.confirmsPlaybackAdvance(-1, 2000, true), "unset start");
        check(!MediaProgressPolicy.confirmsPlaybackAdvance(0, 999, true), "subsecond progress");
        check(MediaProgressPolicy.confirmsPlaybackAdvance(0, 1000, true), "one second progress");
        int start = 0;
        for (int current = 250; current <= 1000; current += 250) {
            boolean confirmed = MediaProgressPolicy.confirmsPlaybackAdvance(start, current, true);
            check(confirmed == (current >= 1000), "cumulative polling progress " + current);
        }
        check(MediaProgressPolicy.confirmsPlaybackAdvance(250, 1500, true), "relative start position");
        check(!MediaProgressPolicy.confirmsPlaybackAdvance(0, 5000, false), "track required");
        check(!MediaProgressPolicy.confirmsPlaybackAdvance(1000, 999, true), "backward position");
        check("prepare_timeout".equals(MediaProgressPolicy.timeoutState(false, false, false, 0)), "prepare timeout");
        check("start_timeout".equals(MediaProgressPolicy.timeoutState(true, false, true, 0)), "start timeout");
        check("no_media_track".equals(MediaProgressPolicy.timeoutState(true, true, false, 1200)), "track missing");
        check("playback_stalled".equals(MediaProgressPolicy.timeoutState(true, true, true, 999)), "position stalled");
        check("progress_without_render_event".equals(MediaProgressPolicy.timeoutState(true, true, true, 1000)), "render not confirmed");
        System.out.println("MediaProgressPolicyTest: " + assertions + " assertions passed");
    }
}
