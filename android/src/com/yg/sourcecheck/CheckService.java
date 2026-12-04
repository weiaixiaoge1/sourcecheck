package com.yg.sourcecheck;

import android.app.Service;
import android.content.Intent;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.Message;
import android.os.Messenger;
import android.os.Process;
import android.os.RemoteException;
import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.io.FileOutputStream;
import java.io.PrintWriter;
import java.io.StringWriter;
import org.json.JSONArray;
import org.json.JSONObject;

public class CheckService extends Service {
    public static final int MSG_RUN = 1, MSG_PID = 10, MSG_RESULT = 2, MSG_ERROR = 3, MSG_STOP = 11;
    private Messenger messenger;
    private volatile boolean pythonStarted = false;
    private volatile boolean busy;
    private volatile boolean stopping;
    private volatile boolean poisoned;
    private JSONObject cachedRuntimeSelftest;
    private int uiPid;

    @Override public void onCreate() {
        super.onCreate();
        messenger = new Messenger(new Handler(Looper.getMainLooper()) {
            @Override public void handleMessage(Message msg) {
                if (msg.what == MSG_RUN) runTask(msg);
                else if (msg.what == MSG_STOP) {
                    stopping = true;
                    new Handler(Looper.getMainLooper()).postDelayed(new Runnable(){public void run(){if(Process.myPid()!=uiPid)Process.killProcess(Process.myPid());}},80);
                } else super.handleMessage(msg);
            }
        });
    }

    @Override public IBinder onBind(Intent intent) { uiPid=intent==null?0:intent.getIntExtra("ui_pid",0); return messenger.getBinder(); }
    @Override public boolean onUnbind(Intent intent) {
        if(uiPid>0&&Process.myPid()!=uiPid&&!stopping){stopping=true;new Handler(Looper.getMainLooper()).postDelayed(new Runnable(){public void run(){if(Process.myPid()!=uiPid)Process.killProcess(Process.myPid());}},80);}
        return false;
    }
    @Override public int onStartCommand(Intent intent, int flags, int startId) { return START_NOT_STICKY; }

    @Override public void onDestroy(){super.onDestroy();if(uiPid>0&&Process.myPid()!=uiPid)Process.killProcess(Process.myPid());}

    private void runTask(final Message request) {
        final Messenger reply = request.replyTo;
        final Bundle args = request.getData();
        uiPid=args==null?0:args.getInt("ui_pid",0);
        final int generation=args==null?0:args.getInt("generation",0);
        final String path = args == null ? "" : args.getString("path", "");
        final String name = args == null ? "" : args.getString("name", "");
        final String extend = args == null ? "" : args.getString("extend", "");
        final String keyword = args == null ? "" : args.getString("keyword", "");
        final String mode = args == null ? "full" : args.getString("mode", "full");
        final int timeout = args == null ? 30 : args.getInt("step_timeout", 30);
        final boolean playback = args == null || args.getBoolean("playback", true);
        final boolean deepMedia = args != null && args.getBoolean("deep_media", false) && playback && "full".equals(mode);
        if(stopping){sendError(reply,generation,"worker 正在停止");return;}
        synchronized(this){if(poisoned){sendError(reply,generation,"worker 已污染，必须回收后重新绑定");return;}if(busy){sendError(reply,generation,"此 worker 正在执行上一条任务");return;}busy=true;}
        Message pidMessage=Message.obtain(null,MSG_PID); Bundle pidData=new Bundle(); pidData.putInt("pid",Process.myPid());pidData.putInt("generation",generation);pidMessage.setData(pidData); try{if(reply!=null)reply.send(pidMessage);}catch(RemoteException ignored){}
        if(args!=null&&args.getInt("ui_pid",0)==Process.myPid()){releaseBusy();sendError(reply,generation,"manifest 缺少 android:process=\":spider_worker\"，已中止 Python 初始化");return;}
        new Thread(new Runnable() {
            @Override public void run() {
                int resultWhat=MSG_ERROR;String resultKey="detail";String resultValue="";JSONObject runtime=null;
                try {
                    synchronized (CheckService.this) {
                        if (!pythonStarted) {
                            if(!Python.isStarted()) Python.start(new AndroidPlatform(getApplicationContext()));
                            pythonStarted = true;
                        }
                        if(cachedRuntimeSelftest==null){
                            PyObject selftest=Python.getInstance().getModule("spider_check").callAttr("runtime_selftest");
                            cachedRuntimeSelftest=new JSONObject(selftest==null?"{}":selftest.toString());
                        }
                        runtime=new JSONObject(cachedRuntimeSelftest.toString());
                    }
                    if (!runtime.optBoolean("ok", false)) {
                        writeError("运行环境自检：" + runtime.toString());
                        resultValue="Python 运行环境自检失败：" + runtime.optString("detail", "依赖检查未通过") + "\n" + runtime.optString("next_action", "检查运行时依赖后继续待检");
                    } else {
                        PyObject result = Python.getInstance().getModule("spider_check").callAttr("run_file", path, name, extend, keyword, mode, timeout, playback, deepMedia);
                        JSONObject payload = new JSONObject(result == null ? "{}" : result.toString());payload.put("runtime_selftest",runtime);
                        if(deepMedia) attachDeepMediaEvidence(payload);
                        resultValue=payload.toString();if(resultValue.getBytes("UTF-8").length>100*1024)throw new IllegalStateException("检测结果超过100KB上限");resultWhat=MSG_RESULT;resultKey="result";
                    }
                } catch (Throwable error) {
                    resultValue=stack(error);writeError(resultValue);
                }
                boolean poisonResult=resultWhat!=MSG_RESULT;
                if(resultWhat==MSG_RESULT){try{JSONObject result=new JSONObject(resultValue);poisonResult=result.optBoolean("worker_cleanup_required",false);}catch(Throwable malformed){poisonResult=true;}}
                if(poisonResult)synchronized(CheckService.this){poisoned=true;}
                releaseBusy();
                if(!stopping)send(reply,resultWhat,resultKey,resultValue,generation);
            }
        }, "sourcecheck-python").start();
    }

    private void attachDeepMediaEvidence(JSONObject payload) {
        JSONObject evidence = new JSONObject();
        try {
            evidence.put("requested", true);
            evidence.put("attempted", false);
            evidence.put("state", "no_http_media_candidate");
            evidence.put("media_decoding_verified", false);
            JSONObject candidate = payload.optJSONObject("_media_decode_candidate");
            payload.remove("_media_decode_candidate");
            String omitted = payload.optString("_media_decode_candidate_omitted", "");
            payload.remove("_media_decode_candidate_omitted");
            if (candidate != null) {
                String url = candidate.optString("url", "");
                JSONObject headers = candidate.optJSONObject("header");
                evidence = MediaDecodeProbe.run(getApplicationContext(), url, headers, 8000);
            } else if ("candidate_size_limit".equals(omitted)) {
                evidence.put("state", "candidate_size_limit");
            }
            payload.put("deep_media_validation", evidence);
            if (evidence.optBoolean("cleanup_required", false)) payload.put("worker_cleanup_required", true);
            JSONObject scope = payload.optJSONObject("verification_scope");
            if (scope == null) { scope = new JSONObject(); payload.put("verification_scope", scope); }
            scope.put("deep_media_requested", true);
            scope.put("media_decoding_verified", evidence.optBoolean("media_decoding_verified", false));
            scope.put("video_decode_verified", evidence.optBoolean("video_decode_verified", false));
            scope.put("audio_decode_verified", evidence.optBoolean("audio_decode_verified", false));
            scope.put("video_rendering_started", evidence.optBoolean("video_rendering_started", false));
            scope.put("video_surface_attached", evidence.optBoolean("video_surface_attached", false));
            scope.put("video_frame_received", evidence.optBoolean("video_frame_received", false));
            scope.put("video_frames_received", evidence.optInt("video_frames_received", 0));
            scope.put("decode_smoke_state", evidence.optString("state", "unknown"));
            scope.put("decode_cleanup_completed", evidence.optBoolean("cleanup_completed", true));
            scope.put("decode_cleanup_required", evidence.optBoolean("cleanup_required", false));
            JSONObject sampling = payload.optJSONObject("sampling");
            JSONArray probes = sampling == null ? null : sampling.optJSONArray("http_probes");
            boolean segmentHttp = false;
            if (probes != null) for (int i = 0; i < probes.length(); i++) {
                JSONObject probe = probes.optJSONObject(i);
                if (probe != null && probe.optBoolean("hls_segment_valid", false)) segmentHttp = true;
            }
            scope.put("hls_segment_http_verified", segmentHttp);
            JSONObject usability = payload.optJSONObject("usability");
            if (usability != null) {
                usability.put("media_decoding_verified", evidence.optBoolean("media_decoding_verified", false));
                if (evidence.optBoolean("media_decoding_verified", false)) {
                    String reason = usability.optString("reason", "");
                    usability.put("reason", (reason + "；Android MediaPlayer短时解码冒烟通过").substring(0, Math.min(640, (reason + "；Android MediaPlayer短时解码冒烟通过").length())));
                }
            }
            JSONArray checks = payload.optJSONArray("checks");
            if (checks == null) { checks = new JSONArray(); payload.put("checks", checks); }
            JSONObject check = new JSONObject();
            check.put("stage", "Android解码冒烟");check.put("step", "Android解码冒烟");
            boolean ok = evidence.optBoolean("media_decoding_verified", false);
            check.put("status", ok ? "通过" : evidence.optBoolean("attempted", false) ? "警告" : "未覆盖");
            check.put("category", "media_decode_smoke");check.put("ms", evidence.optLong("elapsed_ms", 0));
            check.put("detail", ok ? "MediaPlayer累计播放位置推进 ≥1秒；videoTrack=" + evidence.optBoolean("video_decode_verified", false) +
                    "；videoFrames=" + evidence.optInt("video_frames_received", 0) +
                    "；audioTrack=" + evidence.optBoolean("audio_decode_verified", false) +
                    "；videoRendering=" + evidence.optBoolean("video_rendering_started", false) + "；非完整播放验收"
                    : "Android MediaPlayer短时冒烟未通过：" + evidence.optString("state", "unknown") +
                    (evidence.has("media_error_code") ? "；what=" + evidence.optInt("media_error_code") + "（" + evidence.optString("media_error_reason", "未映射") + "）；extra=" + evidence.optInt("media_error_extra") + "（" + evidence.optString("media_error_extra_reason", "未映射") + "）" : "") +
                    (evidence.optBoolean("cleanup_required", false) ? "；worker需回收" : "") + "；未记录媒体URL/请求头值");
            checks.put(check);
        } catch (Throwable error) {
            payload.remove("_media_decode_candidate");
            try {
                evidence = new JSONObject();evidence.put("requested", true);evidence.put("attempted", false);
                evidence.put("state", "report_error");evidence.put("media_decoding_verified", false);
                payload.put("deep_media_validation", evidence);
            } catch (Throwable ignored) {}
        }
    }

    private synchronized void releaseBusy(){busy=false;}

    private void send(Messenger to, int what, String key, String value, int generation) {
        if (to == null) return;
        Message m = Message.obtain(null, what);
        Bundle b = new Bundle(); b.putString(key, value);b.putInt("generation",generation);m.setData(b);
        try { to.send(m); } catch (RemoteException ignored) { }
    }
    private void sendError(Messenger to, int generation, String trace) {
        if (to == null) return;
        Message m = Message.obtain(null, MSG_ERROR);
        Bundle b = new Bundle(); b.putString("category", "运行环境"); b.putString("detail", trace.length()>4000?trace.substring(0,4000)+"\n完整堆栈已保存私有 sourcecheck-errors.log":trace);b.putInt("generation",generation); m.setData(b);
        try { to.send(m); } catch (RemoteException ignored) { }
    }
    private String stack(Throwable t) {
        StringWriter sw = new StringWriter(); t.printStackTrace(new PrintWriter(sw)); return sw.toString();
    }
    private void writeError(String text) {
        FileOutputStream out = null;
        try { out = openFileOutput("sourcecheck-errors.log", MODE_APPEND); out.write((text + "\n---\n").getBytes("UTF-8")); }
        catch (Exception ignored) { } finally { if (out != null) try { out.close(); } catch (Exception ignored) { } }
    }
}
