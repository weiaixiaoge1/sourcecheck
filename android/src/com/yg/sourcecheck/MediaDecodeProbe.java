package com.yg.sourcecheck;

import android.content.Context;
import android.graphics.ImageFormat;
import android.media.Image;
import android.media.ImageReader;
import android.media.MediaPlayer;
import android.media.MediaPlayer.TrackInfo;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.atomic.AtomicBoolean;
import org.json.JSONArray;
import org.json.JSONObject;

/** Short, muted Android MediaPlayer smoke test. It never exposes the media URL or headers. */
final class MediaDecodeProbe {
    private MediaDecodeProbe() {}

    static JSONObject run(Context context, String url, JSONObject headers, int timeoutMs) {
        JSONObject result = new JSONObject();
        put(result, "requested", true);
        put(result, "attempted", false);
        put(result, "state", "not_started");
        put(result, "media_decoding_verified", false);
        put(result, "video_decode_verified", false);
        put(result, "audio_decode_verified", false);
        put(result, "video_rendering_started", false);
        put(result, "video_surface_attached", false);
        put(result, "video_frame_received", false);
        put(result, "video_frames_received", 0);
        put(result, "playback_position_advanced_ms", 0);
        put(result, "video_width", 0);
        put(result, "video_height", 0);
        put(result, "track_types", new JSONArray());
        put(result, "prepared", false);
        put(result, "saw_playing", false);
        put(result, "cleanup_completed", true);
        put(result, "cleanup_required", false);
        if (url == null || !(url.startsWith("http://") || url.startsWith("https://"))) {
            put(result, "state", "unsupported_uri");
            return result;
        }
        final HashMap<String, String> requestHeaders = new HashMap<String, String>();
        if (headers != null) {
            for (int i = 0; i < headers.length() && i < 64; i++) {
                String key = headers.names() == null ? null : headers.names().optString(i, "");
                if (key == null || key.length() == 0) continue;
                String value = headers.optString(key, "");
                if (key.length() <= 256 && value.length() <= 8192) requestHeaders.put(key, value);
            }
        }
        final int boundedTimeout = Math.max(1000, Math.min(8000, timeoutMs));
        final CountDownLatch done = new CountDownLatch(1);
        final AtomicBoolean finished = new AtomicBoolean(false);
        final HandlerThread thread = new HandlerThread("sourcecheck-media-smoke");
        put(result, "cleanup_completed", false);
        thread.start();
        final Handler handler = new Handler(thread.getLooper());
        final MediaPlayer[] player = new MediaPlayer[1];
        final ImageReader[] frameReader = new ImageReader[1];
        final int[] videoFrames = new int[] {0};
        final long began = SystemClock.elapsedRealtime();
        final ArrayList<String> tracks = new ArrayList<String>();
        final int[] startPosition = new int[] {-1};
        final int[] maxAdvance = new int[] {0};
        final boolean[] hasVideo = new boolean[] {false};
        final boolean[] hasAudio = new boolean[] {false};
        final boolean[] preparedOk = new boolean[] {false};
        final boolean[] sawPlaying = new boolean[] {false};
        final AtomicBoolean cleanupCompleted = new AtomicBoolean(false);
        final AtomicBoolean cleanupRequired = new AtomicBoolean(false);
        Runnable finish = new Runnable() {
            @Override public void run() {
                if (!finished.compareAndSet(false, true)) return;
                try {
                    MediaPlayer mp = player[0];
                    if (mp != null) {
                        try { if (mp.isPlaying()) mp.pause(); } catch (Throwable ignored) {}
                        try { mp.reset(); } catch (Throwable ignored) {}
                        try { mp.release(); } catch (Throwable ignored) { cleanupRequired.set(true); }
                    }
                    ImageReader reader = frameReader[0];
                    if (reader != null) try { reader.close(); } catch (Throwable ignored) { cleanupRequired.set(true); }
                } finally {
                    cleanupCompleted.set(true);
                    put(result, "cleanup_completed", true);
                    put(result, "cleanup_required", cleanupRequired.get());
                    done.countDown();
                    thread.quitSafely();
                }
            }
        };
        final Runnable[] poll = new Runnable[1];
        poll[0] = new Runnable() {
            @Override public void run() {
                if (finished.get()) return;
                try {
                    MediaPlayer mp = player[0];
                    if (mp != null && mp.isPlaying()) {
                        sawPlaying[0] = true;
                        put(result, "saw_playing", true);
                        int position = mp.getCurrentPosition();
                        int width = mp.getVideoWidth();
                        int height = mp.getVideoHeight();
                        if (width > 0 && height > 0) {
                            hasVideo[0] = true;
                            if (!tracks.contains("video")) tracks.add("video");
                        }
                        if (startPosition[0] < 0 && position >= 0) startPosition[0] = position;
                        if (startPosition[0] >= 0) maxAdvance[0] = Math.max(maxAdvance[0], position - startPosition[0]);
                        if (MediaProgressPolicy.confirmsPlaybackAdvance(startPosition[0], position,
                                hasVideo[0] || hasAudio[0])) {
                            synchronized (result) {
                                boolean videoRendering = result.optBoolean("video_rendering_started", false);
                                boolean videoFrameReceived = videoFrames[0] > 0;
                                boolean videoDecoded = videoRendering || videoFrameReceived;
                                boolean audioProgress = hasAudio[0];
                                boolean decoded = videoDecoded || audioProgress;
                                put(result, "state", videoFrameReceived ? "video_frame_received" :
                                        videoRendering ? "video_rendered" :
                                        audioProgress ? "audio_progress" : "playback_progress_only");
                                put(result, "media_decoding_verified", decoded);
                                put(result, "video_decode_verified", videoDecoded);
                                put(result, "video_frame_received", videoFrameReceived);
                                put(result, "video_frames_received", videoFrames[0]);
                                put(result, "audio_decode_verified", audioProgress);
                                put(result, "playback_position_advanced_ms", maxAdvance[0]);
                                put(result, "video_width", mp.getVideoWidth());
                                put(result, "video_height", mp.getVideoHeight());
                                put(result, "track_types", new JSONArray(tracks));
                                put(result, "elapsed_ms", SystemClock.elapsedRealtime() - began);
                            }
                            finish.run();
                            return;
                        }
                    }
                } catch (Throwable ignored) {}
                handler.postDelayed(this, 250);
            }
        };
        handler.post(new Runnable() {
            @Override public void run() {
                try {
                    put(result, "attempted", true);
                    put(result, "state", "preparing");
                    MediaPlayer mp = new MediaPlayer();
                    player[0] = mp;
                    mp.setVolume(0f, 0f);
                    mp.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
                        @Override public void onPrepared(MediaPlayer prepared) {
                            try {
                                preparedOk[0] = true;
                                put(result, "prepared", true);
                                TrackInfo[] info = prepared.getTrackInfo();
                                if (info != null) for (TrackInfo track : info) {
                                    if (track.getTrackType() == TrackInfo.MEDIA_TRACK_TYPE_VIDEO) {
                                        hasVideo[0] = true; tracks.add("video");
                                    } else if (track.getTrackType() == TrackInfo.MEDIA_TRACK_TYPE_AUDIO) {
                                        hasAudio[0] = true; tracks.add("audio");
                                    }
                                }
                                {
                                    ImageReader reader = ImageReader.newInstance(640, 360, ImageFormat.YUV_420_888, 2);
                                    reader.setOnImageAvailableListener(new ImageReader.OnImageAvailableListener() {
                                        @Override public void onImageAvailable(ImageReader sourceReader) {
                                            Image image = null;
                                            try {
                                                image = sourceReader.acquireLatestImage();
                                                if (image != null) {
                                                    videoFrames[0]++;
                                                    put(result, "video_frame_received", true);
                                                    put(result, "video_frames_received", videoFrames[0]);
                                                }
                                            } catch (Throwable ignored) {
                                            } finally {
                                                if (image != null) image.close();
                                            }
                                        }
                                    }, handler);
                                    frameReader[0] = reader;
                                    prepared.setSurface(reader.getSurface());
                                    put(result, "video_surface_attached", true);
                                }
                                synchronized (result) {
                                    put(result, "state", "prepared");
                                    put(result, "track_types", new JSONArray(tracks));
                                    put(result, "video_width", prepared.getVideoWidth());
                                    put(result, "video_height", prepared.getVideoHeight());
                                }
                                prepared.start();
                                handler.postDelayed(poll[0], 250);
                            } catch (Throwable error) {
                                put(result, "state", "start_error");
                                finish.run();
                            }
                        }
                    });
                    mp.setOnInfoListener(new MediaPlayer.OnInfoListener() {
                        @Override public boolean onInfo(MediaPlayer source, int what, int extra) {
                            if (what == MediaPlayer.MEDIA_INFO_VIDEO_RENDERING_START) {
                                synchronized (result) { put(result, "video_rendering_started", true); }
                            }
                            return false;
                        }
                    });
                    mp.setOnErrorListener(new MediaPlayer.OnErrorListener() {
                        @Override public boolean onError(MediaPlayer source, int what, int extra) {
                            put(result, "state", "decoder_error");
                            put(result, "media_error_code", what);
                            put(result, "media_error_extra", extra);
                            put(result, "media_error_reason", describeMediaError(what));
                            put(result, "media_error_extra_reason", describeMediaError(extra));
                            finish.run();
                            return true;
                        }
                    });
                    mp.setDataSource(context, android.net.Uri.parse(url), requestHeaders);
                    mp.prepareAsync();
                    handler.postDelayed(new Runnable() {
                        @Override public void run() {
                            if (!finished.get()) {
                                MediaPlayer current = player[0];
                                int width = 0, height = 0;
                                if (current != null) {
                                    try { width = current.getVideoWidth(); height = current.getVideoHeight(); } catch (Throwable ignored) {}
                                    if (width > 0 && height > 0) {
                                        hasVideo[0] = true;
                                        if (!tracks.contains("video")) tracks.add("video");
                                    }
                                }
                                String timeoutState = MediaProgressPolicy.timeoutState(preparedOk[0], sawPlaying[0],
                                        hasVideo[0] || hasAudio[0], maxAdvance[0]);
                                put(result, "state", timeoutState);
                                put(result, "playback_position_advanced_ms", maxAdvance[0]);
                                put(result, "track_types", new JSONArray(tracks));
                                put(result, "video_width", width);
                                put(result, "video_height", height);
                                put(result, "elapsed_ms", SystemClock.elapsedRealtime() - began);
                                finish.run();
                            }
                        }
                    }, boundedTimeout);
                } catch (Throwable error) {
                    put(result, "state", "setup_error");
                    finish.run();
                }
            }
        });
        try { done.await(boundedTimeout + 1500, java.util.concurrent.TimeUnit.MILLISECONDS); }
        catch (InterruptedException e) { Thread.currentThread().interrupt(); put(result, "state", "interrupted"); }
        if (!cleanupCompleted.get()) {
            if (!finished.get()) {
                put(result, "state", "cleanup_timeout");
                handler.post(finish);
            }
            try { done.await(500, java.util.concurrent.TimeUnit.MILLISECONDS); }
            catch (InterruptedException e) { Thread.currentThread().interrupt(); }
            if (!cleanupCompleted.get()) {
                cleanupRequired.set(true);
                put(result, "cleanup_completed", false);
                put(result, "cleanup_required", true);
                thread.quitSafely();
            }
        }
        put(result, "elapsed_ms", Math.max(0, SystemClock.elapsedRealtime() - began));
        return result;
    }

    private static String describeMediaError(int code) {
        switch (code) {
            case MediaPlayer.MEDIA_ERROR_UNKNOWN: return "MEDIA_ERROR_UNKNOWN（未知媒体错误）";
            case MediaPlayer.MEDIA_ERROR_SERVER_DIED: return "MEDIA_ERROR_SERVER_DIED（媒体服务进程退出）";
            case MediaPlayer.MEDIA_ERROR_IO: return "MEDIA_ERROR_IO（媒体数据I/O失败；具体网络或存储原因需结合设备日志）";
            case MediaPlayer.MEDIA_ERROR_MALFORMED: return "MEDIA_ERROR_MALFORMED（媒体数据格式异常）";
            case MediaPlayer.MEDIA_ERROR_UNSUPPORTED: return "MEDIA_ERROR_UNSUPPORTED（当前解码器不支持该媒体格式）";
            case MediaPlayer.MEDIA_ERROR_TIMED_OUT: return "MEDIA_ERROR_TIMED_OUT（媒体操作超时）";
            case Integer.MIN_VALUE: return "Integer.MIN_VALUE（未映射的底层媒体错误码）";
            default: return "未映射MediaPlayer错误码：" + code;
        }
    }

    private static void put(JSONObject object, String key, Object value) {
        try { object.put(key, value); } catch (Exception ignored) {}
    }
}
