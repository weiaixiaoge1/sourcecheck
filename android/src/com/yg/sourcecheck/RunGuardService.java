package com.yg.sourcecheck;

import android.app.Notification;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.os.IBinder;

/** Same-process foreground lifetime for the Activity-owned queue, never a restartable queue. */
public final class RunGuardService extends Service {
    interface Listener { void ready(); void failed(String reason); }
    private static Listener pendingListener;
    private Listener owner;
    private static long epoch;
    private long ownerEpoch;
    private static RunGuardService active;
    private static final int NOTIFICATION_ID = 230;
    private static final String CHANNEL = "sourcecheck_batch";
    private boolean foreground;

    static void start(Context context, Listener callback) {
        pendingListener = callback;
        final long token = ++epoch;
        try {
            if (context.startService(new Intent(context, RunGuardService.class).putExtra("epoch",token)) == null)
                throw new IllegalStateException("startService returned null");
        } catch (Throwable error) {
            pendingListener = null;
            callback.failed("前台批次服务启动失败：" + error);
        }
    }
    static boolean isReady() { return active != null && active.foreground; }
    static void stop(Context context) {
        epoch++; pendingListener = null;
        if(active!=null)active.owner=null;
        context.stopService(new Intent(context, RunGuardService.class));
    }
    @Override public void onCreate() {
        super.onCreate();
        active = this;
        try {
            NotificationManager manager = (NotificationManager)getSystemService(NOTIFICATION_SERVICE);
            Class<?> channelClass = Class.forName("android.app.NotificationChannel");
            Object channel = channelClass.getConstructor(String.class, CharSequence.class, int.class)
                .newInstance(CHANNEL, "源体检检测批次", 2);
            NotificationManager.class.getMethod("createNotificationChannel", channelClass).invoke(manager, channel);
            Notification.Builder builder = new Notification.Builder(this)
                .setSmallIcon(android.R.drawable.stat_notify_sync)
                .setContentTitle("源体检 · 正在检测")
                .setContentText("隔离源检测进行中；点击返回应用可停止或查看进度")
                .setOngoing(true).setOnlyAlertOnce(true)
                .setContentIntent(PendingIntent.getActivity(this, 0,
                    new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP),
                    PendingIntent.FLAG_UPDATE_CURRENT | 0x04000000)); // FLAG_IMMUTABLE, API23 jar
            Notification.Builder.class.getMethod("setChannelId", String.class).invoke(builder, CHANNEL);
            startForeground(NOTIFICATION_ID, builder.build());
            foreground = true;
        } catch (Throwable error) {
            Listener callback = pendingListener; pendingListener = null;
            if (callback != null) callback.failed("创建持续前台通知失败：" + error);
            stopSelf();
        }
    }
    @Override public int onStartCommand(Intent intent, int flags, int startId) {
        // A restored service has no Activity queue. Never imply that a lost batch continues.
        long token=intent==null?0:intent.getLongExtra("epoch",0);
        if (pendingListener == null || !foreground || token!=epoch) { stopSelf(startId); return START_NOT_STICKY; }
        owner=pendingListener;pendingListener=null;ownerEpoch=token;
        owner.ready();
        return START_NOT_STICKY;
    }
    @Override public void onTaskRemoved(Intent intent) { stopSelf(); }
    @Override public void onDestroy() {
        foreground = false;
        if (active == this) active = null;
        stopForeground(true);
        Listener callback = owner; owner=null;
        if (callback != null && ownerEpoch==epoch) callback.failed("前台批次保障已结束；检测已暂停");
        super.onDestroy();
    }
    @Override public IBinder onBind(Intent intent) { return null; }
}
