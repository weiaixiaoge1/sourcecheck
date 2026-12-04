package com.yg.sourcecheck;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ComponentName;
import android.content.Intent;
import android.content.ServiceConnection;
import android.content.res.ColorStateList;
import android.database.Cursor;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Message;
import android.os.Messenger;
import android.os.Process;
import android.provider.DocumentsContract;
import android.provider.OpenableColumns;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.AdapterView;
import android.widget.BaseAdapter;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ListView;
import android.widget.ProgressBar;
import android.widget.Spinner;
import android.widget.TextView;
import android.widget.Toast;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.io.IOException;
import android.widget.CheckBox;
import android.widget.ImageView;
import java.io.PrintWriter;
import java.io.StringWriter;
import java.util.ArrayList;
import java.util.Collections;
import java.util.HashSet;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import android.util.AtomicFile;
import android.content.Context;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final String APP_VERSION = "2.6.7";
    private static final int REQ_FILES = 42, REQ_FOLDER = 43, REQ_EXPORT = 44, REQ_LOG = 45;
    private static final int MAX_FILE = 8 * 1024 * 1024, MAX_TOTAL = 64 * 1024 * 1024, MAX_SOURCES = 500, MAX_DEPTH = 16;
    private static final int GREEN = Color.rgb(35, 129, 96), DARK = Color.rgb(31, 48, 41), BG = Color.rgb(241, 247, 243);
    private final ArrayList<SourceItem> sources = new ArrayList<SourceItem>();
    private final Handler handler = new Handler();
    private final ExecutorService storage = Executors.newSingleThreadExecutor();
    private final java.util.HashMap<String,String> savedResults = new java.util.HashMap<String,String>();
    private static boolean crashHandlerInstalled;
    private LinearLayout root;
    private TextView summary, status;
    private EditText search, keyword, timeoutInput, extendInput;
    private Spinner modeSpinner, filterSpinner, workerModeSpinner;
    private ListView list;
    private ProgressBar progress;
    private SourceAdapter adapter;
    private Messenger serviceMessenger, incomingMessenger;
    private boolean bound, checking, importing, awaitingResult, destroyed, resumed, activeWorkerDisconnected;
    private String activeDisconnectReason = "";
    private final BatchQueue batch = new BatchQueue();
    private final WorkerLifecycle workerLifecycle = new WorkerLifecycle();
    private IBinder.DeathRecipient retiringDeathRecipient, deathRecipient;
    private JSONObject savedConfig = new JSONObject();
    private volatile boolean importCancelled;
    private CheckBox playbackInput, deepMediaInput;
    private boolean playbackUpgradeNotice;
    private File importBatch;
    private final HashSet<String> importSelectedNames = new HashSet<String>();
    private int importBaseCount, importRenamedCount;
    private long importBaseBytes, importBatchBytes;
    private String runExtend, runKeyword, runMode;
    private boolean runPlayback, runDeepMedia;
    private int runTimeout;
    private int workerPid, generation, currentIndex;
    private int runWorkerMode = WorkerModePolicy.PER_SOURCE, reportWorkerMode = WorkerModePolicy.PER_SOURCE;
    private String lastCrash = "";
    private Runnable watchdog, nextRun;

    private static final class SourceItem {
        String name, rel, path, state = "待检测", detail = "", raw = "", resultFile = "", history = "[]", recheckReason = "";
        SourceItem(String n, String r, String p) { name = n; rel = r; path = p; }
    }

    @Override public void onCreate(Bundle saved) {
        super.onCreate(saved);
        try { installCrashHandler(); rotateLegacyErrorLog(); loadState(); buildUi(); refresh(); if(lastCrash.length()>0)showError("状态恢复提示", new IOException(lastCrash)); showPlaybackUpgradeNotice(); }
        catch (Throwable t) { showStartupError(t); }
    }

    private void installCrashHandler() {
        if(crashHandlerInstalled)return;
        crashHandlerInstalled=true;
        final Thread.UncaughtExceptionHandler old=Thread.getDefaultUncaughtExceptionHandler();
        final Context app=getApplicationContext();
        Thread.setDefaultUncaughtExceptionHandler(new Thread.UncaughtExceptionHandler(){
            public void uncaughtException(Thread thread,Throwable error){
                FileOutputStream out=null;
                try{StringWriter sw=new StringWriter();error.printStackTrace(new PrintWriter(sw));out=app.openFileOutput("last-crash.txt",MODE_PRIVATE);out.write(sw.toString().getBytes("UTF-8"));}catch(Throwable ignored){}finally{if(out!=null)try{out.close();}catch(Exception ignored){}}
                if(old!=null)old.uncaughtException(thread,error);else Process.killProcess(Process.myPid());
            }
        });
    }
    private void showStartupError(Throwable t) {
        lastCrash = stack(t); writePrivate("last-crash.txt", lastCrash);
        TextView error = new TextView(this); error.setText("启动失败\n\n" + lastCrash); error.setTextIsSelectable(true); error.setPadding(dp(18), dp(20), dp(18), dp(20));
        setContentView(error);
    }
    private String stack(Throwable t) { StringWriter sw = new StringWriter(); t.printStackTrace(new PrintWriter(sw)); return sw.toString(); }
    private void buildUi() {
        getWindow().setStatusBarColor(BG); getWindow().setNavigationBarColor(Color.WHITE);
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        root = new LinearLayout(this); root.setOrientation(LinearLayout.VERTICAL);
        root.setPadding(dp(14), dp(7), dp(14), dp(6)); root.setBackgroundColor(BG);

        LinearLayout header=row();
        TextView logo=text("✓",22,Color.WHITE,true);logo.setGravity(Gravity.CENTER);logo.setBackground(round(GREEN,14));
        header.addView(logo,new LinearLayout.LayoutParams(dp(42),dp(42)));
        LinearLayout titles=new LinearLayout(this);titles.setOrientation(LinearLayout.VERTICAL);titles.setPadding(dp(10),0,0,0);
        titles.addView(text("源体检",20,DARK,true));
        titles.addView(text("联网运行 Spider · "+APP_VERSION,11,GREEN,true));
        header.addView(titles,new LinearLayout.LayoutParams(0,-2,1));
        addButton(header,"设置",new View.OnClickListener(){public void onClick(View v){showConfigDialog();}},0);
        root.addView(header,paramsTop(46,0));

        LinearLayout imports=row();
        addButton(imports,"导入源文件",new View.OnClickListener(){public void onClick(View v){openFiles();}},1);
        addButton(imports,"导入源文件夹",new View.OnClickListener(){public void onClick(View v){openFolder();}},1);
        root.addView(imports,paramsTop(43,6));

        summary=text("已导入 0 项",13,DARK,true);summary.setPadding(dp(12),dp(8),dp(12),dp(8));
        summary.setBackground(round(Color.WHITE,13));root.addView(summary,paramsTop(-2,5));

        LinearLayout find=row();search=edit("搜索源名称或路径");
        find.addView(search,new LinearLayout.LayoutParams(0,dp(40),1));
        filterSpinner=spinner(new String[]{"全部状态","可用","部分可用","待验证","环境异常","需配置","疑似失效","待检测","检测中","通过","流响应通过","播放接口通过","快速通过","静态通过","部分","未测全","待补依赖","网络待查","超时","失效","需确认","错误"});
        LinearLayout.LayoutParams fp=new LinearLayout.LayoutParams(dp(120),dp(40));fp.leftMargin=dp(6);find.addView(filterSpinner,fp);
        root.addView(find,paramsTop(40,6));

        progress=new ProgressBar(this,null,android.R.attr.progressBarStyleHorizontal);
        progress.setVisibility(View.GONE);root.addView(progress,paramsTop(4,5));
        status=text("导入 Python 源后开始联网检测。点选源可查看每个接口的验证结果。",11,Color.rgb(66,87,75),false);
        status.setMaxLines(2);status.setEllipsize(android.text.TextUtils.TruncateAt.END);
        status.setPadding(dp(2),dp(5),dp(2),dp(3));
        LinearLayout listTools=row();listTools.addView(status,new LinearLayout.LayoutParams(0,-2,1));
        addButton(listTools,"清空列表",new View.OnClickListener(){public void onClick(View v){clearImports();}},0);
        View clearButton=listTools.getChildAt(1);clearButton.setContentDescription("清空全部导入源和检测结果");
        clearButton.setLayoutParams(new LinearLayout.LayoutParams(dp(82),dp(36)));
        root.addView(listTools,paramsTop(-2,2));

        list=new ListView(this);list.setDivider(new android.graphics.drawable.ColorDrawable(BG));list.setDividerHeight(dp(7));list.setCacheColorHint(Color.TRANSPARENT);
        list.setClipToPadding(false);list.setPadding(0,dp(3),0,dp(3));
        adapter=new SourceAdapter();list.setAdapter(adapter);
        android.widget.FrameLayout listArea=new android.widget.FrameLayout(this);listArea.addView(list,new android.widget.FrameLayout.LayoutParams(-1,-1));
        TextView empty=text("还没有可显示的源\n\n导入 .py 文件或文件夹，开始联网体检\n有筛选条件时，可切回全部状态查看",13,Color.rgb(102,121,110),false);empty.setGravity(Gravity.CENTER);empty.setPadding(dp(20),dp(12),dp(20),dp(12));listArea.addView(empty,new android.widget.FrameLayout.LayoutParams(-1,-1));list.setEmptyView(empty);
        root.addView(listArea,new LinearLayout.LayoutParams(-1,0,1));
        list.setOnItemClickListener(new AdapterView.OnItemClickListener(){public void onItemClick(AdapterView<?> p,View v,int position,long id){showDetail((SourceItem)adapter.getItem(position));}});

        LinearLayout primary=row();
        addButton(primary,"检测全部",new View.OnClickListener(){public void onClick(View v){startCheck("all");}},1);
        addButton(primary,"停止",new View.OnClickListener(){public void onClick(View v){stopCheck("用户停止");}},1);
        root.addView(primary,paramsTop(43,4));
        LinearLayout secondary=row();
        addButton(secondary,"继续待检",new View.OnClickListener(){public void onClick(View v){startCheck("pending");}},1);
        addButton(secondary,"重测错误",new View.OnClickListener(){public void onClick(View v){startCheck("errors");}},1);
        addButton(secondary,"导出报告",new View.OnClickListener(){public void onClick(View v){exportReport();}},1);
        root.addView(secondary,paramsTop(42,2));

        buildConfigPanel();restoreConfig();setContentView(root);
        search.addTextChangedListener(new TextWatcher(){public void beforeTextChanged(CharSequence s,int st,int c,int a){}public void onTextChanged(CharSequence s,int st,int before,int count){if(adapter!=null)adapter.notifyDataSetChanged();}public void afterTextChanged(Editable e){}});
        filterSpinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener(){public void onItemSelected(AdapterView<?> a,View v,int pos,long id){if(adapter!=null)adapter.notifyDataSetChanged();}public void onNothingSelected(AdapterView<?> a){}});
        workerModeSpinner.setOnItemSelectedListener(new AdapterView.OnItemSelectedListener(){public void onItemSelected(AdapterView<?> a,View v,int pos,long id){persistState();}public void onNothingSelected(AdapterView<?> a){}});
    }
    private LinearLayout configArea;
    private void buildConfigPanel(){
        configArea=new LinearLayout(this);configArea.setOrientation(LinearLayout.VERTICAL);configArea.setPadding(dp(14),dp(8),dp(14),dp(8));
        configArea.setBackgroundColor(Color.WHITE);
        configArea.addView(text("Worker 隔离模式",12,DARK,true));
        workerModeSpinner=spinner(new String[]{"整批复用 worker","每源独立 worker"});configArea.addView(workerModeSpinner,paramsTop(42,4));
        configArea.addView(text("整批复用速度更快；每源独立隔离更彻底。遇到超时会回收 worker 后继续。",11,Color.rgb(83,105,92),false),paramsTop(-2,3));
        LinearLayout settings=row();timeoutInput=smallEdit("每步超时秒","30");settings.addView(timeoutInput,new LinearLayout.LayoutParams(dp(102),dp(42)));
        modeSpinner=spinner(new String[]{"full 完整联网检测","quick 快速联网检测","static 静态检查"});settings.addView(modeSpinner,new LinearLayout.LayoutParams(0,dp(42),1));configArea.addView(settings,paramsTop(42,8));
        keyword=smallEdit("站点专属搜索词（可留空跳过）","");configArea.addView(keyword,paramsTop(42,7));
        configArea.addView(text("full 从首页及多个分类尝试多部真实影片、多条播放线路；搜索非必填，搜索结果也可接续详情与播放。不会伪造影片 ID。",11,DARK,false),paramsTop(-2,3));
        extendInput=smallEdit("extend 配置（JSON 或文本，可选）","");configArea.addView(extendInput,paramsTop(42,7));
        timeoutInput.setInputType(android.text.InputType.TYPE_CLASS_NUMBER);
        playbackInput=new CheckBox(this);playbackInput.setText("限量探测媒体 HTTP 响应（基础）");playbackInput.setTextSize(12);playbackInput.setTextColor(DARK);configArea.addView(playbackInput);
        deepMediaInput=new CheckBox(this);deepMediaInput.setText("深度媒体验证：HLS首分片 + Android解码冒烟（最多8秒）");deepMediaInput.setTextSize(12);deepMediaInput.setTextColor(DARK);configArea.addView(deepMediaInput);
        configArea.addView(text("深度验证仅在 full 且开启媒体探测时运行：每源最多请求一个HLS分片，额外读取不超过32KiB；Android MediaPlayer最多尝试8秒。消耗额外流量；403/鉴权失败时不会推断解码情况。报告分别记录分片HTTP与解码冒烟，均不保证整片完整播放。",11,DARK,false),paramsTop(-2,3));
        configArea.addView(text("quick/static 不验证媒体。HTTP响应、分片HTTP成功、解码冒烟是不同证据；完整播放和所有线路仍需播放器确认。",11,DARK,false),paramsTop(-2,3));
        LinearLayout tools=row();addButton(tools,"原生日志",new View.OnClickListener(){public void onClick(View v){exportLog();}},1);addButton(tools,"清空导入",new View.OnClickListener(){public void onClick(View v){clearImports();}},1);configArea.addView(tools,paramsTop(44,10));
    }
    private void showConfigDialog(){
        if(configArea==null)return;ViewGroup parent=(ViewGroup)configArea.getParent();if(parent!=null)parent.removeView(configArea);
        android.widget.ScrollView scroll=new android.widget.ScrollView(this);scroll.addView(configArea);
        new AlertDialog.Builder(this).setTitle("检测设置").setView(scroll).setNegativeButton("关闭",null).setPositiveButton("保存",new android.content.DialogInterface.OnClickListener(){public void onClick(android.content.DialogInterface d,int w){persistState();setStatus(deepMediaInput.isChecked()&&playbackInput.isChecked()?"已开启深度媒体验证：HLS首分片 + Android解码冒烟，额外流量有上限":playbackInput.isChecked()?"媒体HTTP基础探测已开启；解码未验证":"媒体探测未开启，仅验证接口，不代表可播放");}}).show();
    }
    private void showPlaybackUpgradeNotice(){
        if(!playbackUpgradeNotice)return;playbackUpgradeNotice=false;
        setStatus("媒体探测未开启：仅验证接口，不代表可播放；可在设置中开启后用 full 重测");
        new AlertDialog.Builder(this).setTitle(APP_VERSION+" 媒体探测提示").setMessage("已保留旧配置：媒体 HTTP 探测关闭。仅验证接口及返回信息，不代表可播放，视频解码未验证。建议在设置中开启限量媒体 HTTP 探测后用 full 模式重测。").setPositiveButton("知道了",null).show();
        persistState();
    }
    private String selectedMode(){return modeSpinner.getSelectedItemPosition()==1?"quick":modeSpinner.getSelectedItemPosition()==2?"static":"full";}
    private String runVerificationHint(){return "static".equals(runMode)?" · 仅静态检查，媒体未验证":!"full".equals(runMode)||!runPlayback?" · 仅验证接口，不代表可播放":runDeepMedia?" · HLS首分片 + Android解码冒烟（限量）":" · 限量媒体 HTTP，未验证解码";}
    private LinearLayout row(){ LinearLayout l=new LinearLayout(this); l.setOrientation(LinearLayout.HORIZONTAL); l.setGravity(Gravity.CENTER_VERTICAL); return l; }
    private LinearLayout.LayoutParams paramsTop(int h,int top){ LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(-1,h<0?h:dp(h)); p.topMargin=dp(top); return p; }
    private TextView text(String s,int size,int color,boolean bold){ TextView t=new TextView(this); t.setText(s); t.setTextSize(size); t.setTextColor(color); if(bold)t.setTypeface(null,1); return t; }
    private EditText edit(String hint){ EditText e=smallEdit(hint,""); e.setSingleLine(true); e.setPadding(dp(12),0,dp(12),0); return e; }
    private EditText smallEdit(String hint,String value){ EditText e=new EditText(this); e.setHint(hint); e.setText(value); e.setTextSize(13); e.setSingleLine(true); e.setPadding(dp(10),0,dp(10),0); e.setBackground(round(Color.WHITE,10)); return e; }
    private Spinner spinner(String[] values){ Spinner s=new Spinner(this); ArrayList<String> a=new ArrayList<String>(); Collections.addAll(a,values); android.widget.ArrayAdapter<String> adapter = new android.widget.ArrayAdapter<String>(this, android.R.layout.simple_spinner_item,a); adapter.setDropDownViewResource(android.R.layout.simple_spinner_dropdown_item); s.setAdapter(adapter); s.setBackground(round(Color.WHITE,10)); return s; }
    private void addButton(LinearLayout row,String label,View.OnClickListener listener,int weight){
        Button b=new Button(this);b.setText(label);b.setTextSize(12);b.setAllCaps(false);b.setMinWidth(0);b.setMinimumWidth(0);b.setMinHeight(0);b.setMinimumHeight(0);b.setPadding(dp(8),0,dp(8),0);
        boolean primary="检测全部".equals(label);b.setTextColor(primary?Color.WHITE:DARK);
        b.setBackground(new android.graphics.drawable.RippleDrawable(ColorStateList.valueOf(Color.rgb(202,221,211)),round(primary?GREEN:Color.rgb(229,238,232),12),null));
        final View.OnClickListener action=listener;b.setOnClickListener(new View.OnClickListener(){public void onClick(View v){try{action.onClick(v);}catch(Throwable e){showError("界面操作失败",e);}}});
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(weight>0?0:dp(58),-1,weight);lp.rightMargin=dp(4);row.addView(b,lp);
    }
    private android.graphics.drawable.GradientDrawable round(int color,int radius){ android.graphics.drawable.GradientDrawable d=new android.graphics.drawable.GradientDrawable(); d.setColor(color); d.setCornerRadius(dp(radius)); return d; }
    private int dp(float n){ return (int)(n*getResources().getDisplayMetrics().density+0.5f); }

    private void openFiles(){
        if(checking||importing){setStatus("请先停止当前检测或等待导入结束");return;}
        new AlertDialog.Builder(this).setTitle("导入源文件").setItems(new String[]{"选择一个文件","选择多个文件","兼容文件选择器（支持多选）"},new android.content.DialogInterface.OnClickListener(){public void onClick(android.content.DialogInterface dialog,int which){launchFiles(which!=0,which==2);}}).show();
    }
    private void launchFiles(boolean multiple,boolean compatibility){
        try{Intent i=new Intent(compatibility?Intent.ACTION_GET_CONTENT:Intent.ACTION_OPEN_DOCUMENT);i.addCategory(Intent.CATEGORY_OPENABLE);i.setType("*/*");i.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,multiple);i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);if(!compatibility)i.addFlags(Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION);setStatus(multiple?"请长按首个文件进入多选，勾选后点打开/确认":"请选择一个 .py 文件并确认");startActivityForResult(i,REQ_FILES);}catch(Throwable e){showError("打开文件选择器失败",e);}
    }
    private void openFolder(){ try{Intent i=new Intent(Intent.ACTION_OPEN_DOCUMENT_TREE); i.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION); startActivityForResult(i,REQ_FOLDER);}catch(Throwable e){showError("打开文件夹选择器失败",e);} }
    @Override protected void onActivityResult(int req,int result,Intent data){ super.onActivityResult(req,result,data); if(result!=RESULT_OK||data==null)return; if(req==REQ_EXPORT){writeExport(data.getData());return;} if(req==REQ_LOG){writeLogExport(data.getData());return;} if(req==REQ_FILES){ for(Uri uri:selectedFileUris(data))persistReadPermission(uri,data.getFlags()); final Intent selected=data; startImport(new Runnable(){ public void run(){ importFiles(selected); }}); } else if(req==REQ_FOLDER&&data.getData()!=null){ final Uri tree=data.getData(); try{getContentResolver().takePersistableUriPermission(tree,data.getFlags()&(Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION));}catch(Exception e){setStatus("文件夹访问权限记录失败："+e.getMessage());} startImport(new Runnable(){ public void run(){ importTree(tree); }}); } }
    private ArrayList<Uri> selectedFileUris(Intent data){
        ArrayList<String> clip=new ArrayList<String>();
        if(data!=null&&data.getClipData()!=null)for(int i=0;i<data.getClipData().getItemCount();i++){Uri uri=data.getClipData().getItemAt(i).getUri();if(uri!=null)clip.add(uri.toString());}
        String single=data!=null&&data.getData()!=null?data.getData().toString():null;
        java.util.List<String> raw=SourceImportPolicy.collectUniqueUris(clip,single);ArrayList<Uri> result=new ArrayList<Uri>();
        for(String value:raw)result.add(Uri.parse(value));
        return result;
    }
    private void persistReadPermission(Uri uri,int flags){
        if(uri==null)return;
        try{getContentResolver().takePersistableUriPermission(uri,flags&Intent.FLAG_GRANT_READ_URI_PERMISSION);}catch(Exception ignored){}
    }
    private void startImport(final Runnable work) {
        if(checking||importing){setStatus("请先停止当前检测或等待导入结束");return;}
        importing=true; importCancelled=false; importSelectedNames.clear(); importRenamedCount=0; importBaseCount=sources.size(); importBaseBytes=0; importBatchBytes=0;
        importBatch=new File(new File(getFilesDir(),"imports"),"batch-"+System.currentTimeMillis());
        if(!importBatch.mkdirs()){importing=false;showError("导入失败",new IOException("创建导入目录失败"));return;}
        setStatus("正在导入文件…");
        new Thread(new Runnable(){public void run(){try{importBaseBytes=directorySize(new File(getFilesDir(),"imports"));work.run();}catch(final Throwable e){deleteTree(importBatch);runOnUiThread(new Runnable(){public void run(){importing=false;if(!destroyed)showError("本批导入已回滚",e);}});}}},"source-import").start();
    }
    private void importFiles(Intent data) {
        ArrayList<Uri> uris=selectedFileUris(data);ArrayList<SourceItem> added=new ArrayList<SourceItem>();
        if(uris.isEmpty())throw new IllegalArgumentException("文件选择器未返回文件 URI");
        for(Uri uri:uris){String name=displayName(uri);String rel=SourceImportPolicy.uniqueName(name,importSelectedNames);if(!name.equals(rel))importRenamedCount++;addUri(uri,name,rel,added);}
        finishImport(added,"文件导入完成");
    }
    private void importTree(Uri tree) {
        ArrayList<SourceItem> added=new ArrayList<SourceItem>();
        try{walkTree(tree,DocumentsContract.getTreeDocumentId(tree),"",added,0);}catch(Exception e){throw new RuntimeException(e);}
        finishImport(added,"文件夹导入完成");
    }
    private void walkTree(Uri tree,String id,String prefix,ArrayList<SourceItem> added,int depth)throws Exception {
        checkImportCancelled(); if(depth>MAX_DEPTH)throw new IOException("目录深度超过16层："+prefix);
        Uri children=DocumentsContract.buildChildDocumentsUriUsingTree(tree,id);
        String[] cols={DocumentsContract.Document.COLUMN_DOCUMENT_ID,DocumentsContract.Document.COLUMN_DISPLAY_NAME,DocumentsContract.Document.COLUMN_MIME_TYPE};
        Cursor c=getContentResolver().query(children,cols,null,null,null);
        if(c==null)throw new IOException("文件提供器未返回目录："+prefix);
        try{while(c.moveToNext()){checkImportCancelled();String child=c.getString(0),name=c.getString(1),mime=c.getString(2);validateSegment(name);String rel=prefix.length()==0?name:prefix+"/"+name;if(DocumentsContract.Document.MIME_TYPE_DIR.equals(mime))walkTree(tree,child,rel,added,depth+1);else addUri(DocumentsContract.buildDocumentUriUsingTree(tree,child),name,rel,added);}}finally{c.close();}
    }
    private String displayName(Uri uri){
        Cursor c=null;String name=null;
        try{c=getContentResolver().query(uri,new String[]{OpenableColumns.DISPLAY_NAME},null,null,null);if(c!=null&&c.moveToFirst())name=c.getString(0);}catch(Exception ignored){}finally{if(c!=null)c.close();}
        if(name!=null&&name.length()>0){validateSegment(name);return name;}
        String fallback=uri==null?null:uri.getLastPathSegment();
        if(fallback!=null&&fallback.length()>0){int separator=Math.max(fallback.lastIndexOf('/'),fallback.lastIndexOf(':'));if(separator>=0&&separator+1<fallback.length())fallback=fallback.substring(separator+1);if(fallback.length()>0){validateSegment(fallback);return fallback;}}
        throw new IllegalArgumentException("文件名缺失："+uri);
    }
    private void validateSegment(String name){if(name==null||name.length()==0||".".equals(name)||"..".equals(name)||name.indexOf('/')>=0||name.indexOf('\\')>=0||name.indexOf((char)0)>=0)throw new IllegalArgumentException("文件名无效："+name);}
    private void addUri(Uri uri,String display,String rel,ArrayList<SourceItem> added){
        checkImportCancelled();boolean source=SourceImportPolicy.isSource(display);
        if(!SourceImportPolicy.isImportable(display))return;
        if(source&&added.size()+importBaseCount>=MAX_SOURCES)throw new IllegalStateException("Python source 数量超过500上限");
        String[] parts=rel.split("/");if(parts.length>MAX_DEPTH+1)throw new IllegalStateException("文件路径超过16层目录："+rel);for(String part:parts)validateSegment(part);
        final String progressName=rel;final int found=added.size()+(source?1:0);
        runOnUiThread(new Runnable(){public void run(){if(!destroyed)setStatus("正在导入："+progressName+" · 本批发现 "+found+" 个 source");}});
        File target=new File(importBatch,rel);
        if(target.exists())throw new IllegalStateException("本批存在同名文件："+rel+"；请使用文件夹导入保留路径");
        File parent=target.getParentFile();if(parent!=null&&!parent.isDirectory()&&!parent.mkdirs())throw new IllegalStateException("创建导入目录失败："+rel);
        importBatchBytes+=copyBounded(uri,target);
        if(source)added.add(new SourceItem(display,rel,target.getAbsolutePath()));
    }
    private long copyBounded(Uri uri,File target){InputStream in=null;FileOutputStream out=null;long count=0;try{in=getContentResolver().openInputStream(uri);if(in==null)throw new IOException("打开文件失败："+target.getName());out=new FileOutputStream(target);byte[] buf=new byte[8192];int n;while((n=in.read(buf))!=-1){checkImportCancelled();count+=n;if(count>MAX_FILE)throw new IOException("单文件超过8MiB上限："+target.getName());if(importBaseBytes+importBatchBytes+count>MAX_TOTAL)throw new IOException("导入文件总大小超过64MiB上限");out.write(buf,0,n);}out.flush();return count;}catch(Exception e){target.delete();throw new RuntimeException(e.getMessage(),e);}finally{try{if(in!=null)in.close();}catch(Exception ignored){}try{if(out!=null)out.close();}catch(Exception ignored){}}}
    private void checkImportCancelled(){if(importCancelled)throw new IllegalStateException("导入已停止");}
    private long directorySize(File file){if(file.isFile())return file.length();long size=0;File[] children=file.listFiles();if(children!=null)for(File c:children)size+=directorySize(c);return size;}
    private void deleteTree(File file){if(file==null)return;File[] children=file.listFiles();if(children!=null)for(File c:children)deleteTree(c);file.delete();}
    private void finishImport(final ArrayList<SourceItem> added,final String message){checkImportCancelled();if(added.isEmpty())throw new IllegalStateException("没有发现 .py source，请同时选择配套 Python 文件");runOnUiThread(new Runnable(){public void run(){if(destroyed||importCancelled){deleteTree(importBatch);importing=false;return;}int firstAdded=sources.size();sources.addAll(added);importing=false;if(search!=null)search.setText("");if(filterSpinner!=null)filterSpinner.setSelection(0);persistState();refresh();if(list!=null)list.setSelection(firstAdded);setStatus(importRenamedCount>0?"重名改名 "+importRenamedCount+" 个，可能影响依赖；需保留引用请用文件夹导入。新增 "+added.size()+" 个 source":message+"：新增 "+added.size()+" 个 source，配套文件已保存");}});}

    private void startCheck(String selection){
        if(checking||importing){setStatus("请先完成当前任务");return;}
        if(!resumed){setStatus("请回到前台后启动批次");return;}
        if(extendInput.getText().length()>16000||keyword.getText().length()>4000){showError("配置过长",new IllegalArgumentException("extend 上限16000字符，搜索词上限4000字符"));return;}
        try{runTimeout=Integer.parseInt(timeoutInput.getText().toString().trim());if(runTimeout<1||runTimeout>300)throw new NumberFormatException();}catch(Exception e){showError("配置错误",new IllegalArgumentException("每步超时请填1至300秒"));return;}
        ArrayList<Integer> chosen=new ArrayList<Integer>();
        for(int i=0;i<sources.size();i++)if("all".equals(selection)||("pending".equals(selection)&&"待检测".equals(sources.get(i).state))||("errors".equals(selection)&&(isRetestable(sources.get(i))||sources.get(i).recheckReason.length()>0)))chosen.add(i);
        if(chosen.isEmpty()){setStatus("此模式没有待运行项；可选择继续待检或重测错误");return;}
        int[] indices=new int[chosen.size()];for(int i=0;i<indices.length;i++)indices[i]=chosen.get(i);
        for(int index:indices){SourceItem pending=sources.get(index);pending.state="待检测";if(pending.recheckReason.length()==0)pending.recheckReason="用户选择"+("all".equals(selection)?"全部检测":"errors".equals(selection)?"重测错误":"继续待检")+"；旧结果保留至新结果归档";pending.detail=pending.recheckReason;}
        batch.start(indices);checking=true;currentIndex=batch.current();
        runWorkerMode=workerModeSpinner.getSelectedItemPosition()==0?WorkerModePolicy.BATCH_REUSE:WorkerModePolicy.PER_SOURCE;reportWorkerMode=runWorkerMode;workerModeSpinner.setEnabled(false);
        runExtend=extendInput.getText().toString();runKeyword=keyword.getText().toString();runMode=selectedMode();runPlayback=playbackInput.isChecked();runDeepMedia=deepMediaInput.isChecked()&&runPlayback&&"full".equals(runMode);
        progress.setVisibility(View.VISIBLE);progress.setMax(batch.size());progress.setProgress(0);persistState();
        final int batchToken=batch.token();
        watchdog=new Runnable(){public void run(){if(checking&&batchToken==batch.token())pauseBatch("前台批次服务启动超时；尚未执行任何源");}};
        handler.postDelayed(watchdog,10000);
        RunGuardService.start(this,new RunGuardService.Listener(){
            public void ready(){if(!checking||destroyed||batchToken!=batch.token())return;if(watchdog!=null)handler.removeCallbacks(watchdog);runNext();}
            public void failed(String reason){if(checking)pauseBatch(reason);}
        });
    }
    private void runNext(){
        if(!checking||destroyed)return;
        if(!RunGuardService.isReady()){pauseBatch("前台批次保障丢失");return;}
        if(awaitingResult)return;
        if(workerLifecycle.hasRetiringWorker()){
            final IBinder retiring=(IBinder)workerLifecycle.retiringBinder();
            boolean alive=true;try{alive=retiring.isBinderAlive();}catch(Throwable ignored){alive=false;}
            if(!alive)clearRetiringWorker(retiring);
            else{
                long now=android.os.SystemClock.elapsedRealtime();
                if(now-workerLifecycle.retirementStarted()>60000&&workerLifecycle.shouldRetryKill(now,5000)){
                    int pid=workerLifecycle.retiringPid();
                    if(pid>0&&pid!=Process.myPid())try{Process.killProcess(pid);appendError("worker 退役超时重发进程回收信号 pid="+pid);}catch(Throwable error){appendError("退役超时回收失败 pid="+pid+" "+stack(error));}
                }
                probeRetiringWorker();
                if(nextRun!=null)handler.removeCallbacks(nextRun);
                nextRun=new Runnable(){public void run(){runNext();}};handler.postDelayed(nextRun,500);return;
            }
        }
        if(batch.done()){
            if(workerLifecycle.hasActiveWorker()||bound){cleanupWorker();nextRun=new Runnable(){public void run(){runNext();}};handler.post(nextRun);return;}
            checking=false;batch.pause();cleanupWorker();RunGuardService.stop(this);workerModeSpinner.setEnabled(true);progress.setVisibility(View.GONE);setStatus("本批检测完成："+batch.size()+" 项 · "+WorkerModePolicy.label(reportWorkerMode)+runVerificationHint());persistState();refresh();return;
        }
        currentIndex=batch.current();final int token=batch.begin();generation=token;awaitingResult=true;activeWorkerDisconnected=false;activeDisconnectReason="";
        final SourceItem item=sources.get(currentIndex);item.state="检测中";item.detail=WorkerModePolicy.label(runWorkerMode)+" · 正在执行";persistState();refresh();setStatus("正在检测 "+(batch.completed()+1)+"/"+batch.size()+" · "+item.rel+" · "+WorkerModePolicy.label(runWorkerMode)+runVerificationHint());
        final long totalTimeout=360L*1000L;
        watchdog=new Runnable(){public void run(){workerLost(token,"worker 总超时 "+(totalTimeout/1000)+" 秒（含运行时启动）；本项待重检");}};handler.postDelayed(watchdog,totalTimeout);
        if(!WorkerModePolicy.bindForTask(runWorkerMode,bound)&&serviceMessenger!=null){workerLifecycle.beginTask(workerLifecycle.activeConnection(),token);sendCurrentTask(token,item);return;}
        final int taskToken=token;
        final ServiceConnection connection=new ServiceConnection(){
            public void onServiceConnected(ComponentName name,IBinder binder){
                if(!workerLifecycle.isCurrentTask(this,taskToken)||!batch.accepts(taskToken)||!checking||!awaitingResult)return;
                if(!workerLifecycle.connected(this,binder,taskToken))return;serviceMessenger=new Messenger(binder);
                final ServiceConnection connected=this;
                final IBinder taskBinder=binder;
                deathRecipient=new IBinder.DeathRecipient(){public void binderDied(){handler.post(new Runnable(){public void run(){
                    if(workerLifecycle.isRetiring(taskBinder,connected)){clearRetiringWorker(taskBinder);if(checking&&!destroyed)runNext();return;}
                    if(connected!=workerLifecycle.activeConnection()||taskBinder!=workerLifecycle.activeBinder())return;
                    if(awaitingResult)workerLost(generation,"worker 进程退出或 Binder 断开");
                    else{activeWorkerDisconnected=true;activeDisconnectReason="Binder 在结果写回期间死亡";appendError(activeDisconnectReason+" pid="+workerPid);}
                }});}};
                try{binder.linkToDeath(deathRecipient,0);sendCurrentTask(taskToken,sources.get(currentIndex));}catch(Throwable e){workerLost(this,taskToken,"worker 创建/发送失败："+stack(e));}
            }
            public void onServiceDisconnected(ComponentName name){handleServiceDisconnect(this,"worker 服务意外断开");}
            public void onBindingDied(ComponentName name){handleServiceDisconnect(this,"worker 绑定失效");}
            public void onNullBinding(ComponentName name){handleServiceDisconnect(this,"worker 返回空绑定");}
        };
        workerLifecycle.beginTask(connection,taskToken);
        try{Intent intent=new Intent(this,CheckService.class);intent.putExtra("ui_pid",Process.myPid());bound=bindService(intent,connection,BIND_AUTO_CREATE);if(!bound)throw new IOException("绑定 CheckService 返回 false");}catch(Throwable e){workerLost(connection,token,stack(e));}
    }
    private void sendCurrentTask(int token,SourceItem item){
        if(!batch.accepts(token)||!checking||!awaitingResult||serviceMessenger==null)return;
        incomingMessenger=new Messenger(new Handler(){@Override public void handleMessage(Message m){handleWorkerMessage(m,token);}});
        Message request=Message.obtain(null,CheckService.MSG_RUN);Bundle a=new Bundle();a.putString("path",item.path);a.putString("name",item.name);a.putString("extend",runExtend);a.putString("keyword",runKeyword);a.putString("mode",runMode);a.putInt("step_timeout",runTimeout);a.putBoolean("playback",runPlayback);a.putBoolean("deep_media",runDeepMedia);a.putInt("ui_pid",Process.myPid());a.putInt("generation",token);a.putInt("worker_mode",runWorkerMode);request.setData(a);request.replyTo=incomingMessenger;
        try{serviceMessenger.send(request);}catch(Throwable e){workerLost(token,"worker 任务发送失败："+stack(e));}
    }
    private void workerLost(int token,String reason){
        if(!batch.accepts(token)||!checking||!awaitingResult)return;
        appendError("worker 断连 generation="+token+" pid="+workerPid+" index="+currentIndex+" reason="+reason);
        try{
            JSONObject result=new JSONObject();result.put("name",sources.get(currentIndex).name);
            result.put("status","错误");result.put("category",reason.contains("总超时")?"超时":"检测中断");
            result.put("detail",reason);result.put("assessment",reason+"；本项未验证，回收 worker 后自动继续下一源");
            JSONObject usability=new JSONObject();usability.put("state","环境异常");usability.put("reason",reason+"；本项媒体 HTTP 与视频解码均未验证，此次中断不等于源失效");usability.put("evidence_level","none");usability.put("partial_features",new JSONArray());result.put("usability",usability);
            result.put("checker_version",APP_VERSION);result.put("worker_cleanup_required",true);
            JSONObject scope=new JSONObject();scope.put("dynamic_interfaces_executed",false);scope.put("media_http_response_verified",false);scope.put("media_decoding_verified",false);result.put("verification_scope",scope);
            result.put("coverage",new JSONObject());result.put("checks",new JSONArray());
            result.put("next_action","可在批次结束后重测本项；此次中断不等于源失效");
            finishOne(token,result.toString());
        }catch(Throwable e){pauseBatch("记录中断失败："+stack(e));}
    }
    private void handleServiceDisconnect(ServiceConnection connection,String reason){
        WorkerLifecycle.Callback kind=workerLifecycle.classifyConnectionCallback(connection,generation);
        if(kind==WorkerLifecycle.Callback.RETIRING){appendError("retiring connection callback: "+reason+" pid="+workerLifecycle.retiringPid());probeRetiringWorker();return;}
        if(kind==WorkerLifecycle.Callback.STALE)return;
        if(kind==WorkerLifecycle.Callback.ACTIVE_WAITING){workerLost(generation,reason);return;}
        activeWorkerDisconnected=true;activeDisconnectReason=reason;
        appendError("active connection disconnected during result write: "+reason+" generation="+generation+" pid="+workerPid);
    }
    private void workerLost(ServiceConnection connection,int token,String reason){
        if(!workerLifecycle.isCurrentTask(connection,token)||!batch.accepts(token)||token!=batch.token())return;
        workerLost(token,reason);
    }
    private void handleWorkerMessage(Message m,int token){
        if(!batch.accepts(token)||!checking||!awaitingResult)return;Bundle b=m.getData();if(b.getInt("generation",token)!=token)return;
        if(m.what==CheckService.MSG_PID){workerPid=b.getInt("pid",0);if(workerPid==Process.myPid())workerLost(token,"CheckService 与界面位于同一进程，请检查 :spider_worker");return;}
        if(m.what==CheckService.MSG_RESULT)finishOne(token,b.getString("result","{}"));
        else if(m.what==CheckService.MSG_ERROR)workerLost(token,b.getString("category","运行环境")+"："+b.getString("detail","未知错误"));
    }
    private void preserveResult(SourceItem item,String reason)throws Exception{
        String raw=resultText(item);if(raw.length()==0||"{}".equals(raw))return;
        JSONArray history=new JSONArray(item.history);JSONObject previous=new JSONObject(raw);JSONObject entry=new JSONObject();entry.put("archived_at",System.currentTimeMillis());entry.put("reason",reason);entry.put("display_state",mapState(previous));entry.put("result",previous);history.put(entry);item.history=history.toString();
    }
    private void finishOne(final int token,final String json){
        if(!batch.accepts(token)||!checking||!awaitingResult)return;
        if(watchdog!=null){handler.removeCallbacks(watchdog);watchdog=null;}
        final SourceItem item=sources.get(currentIndex);
        final boolean recycle;
        try{
            if(json==null||json.getBytes("UTF-8").length>100*1024)throw new IOException("结果超过100KB或为空");JSONObject o=new JSONObject(json);if(!o.has("status"))throw new IOException("结果缺少 status");
            recycle=WorkerModePolicy.stopAfterTask(runWorkerMode)||WorkerModePolicy.recycleAfterResult(o.optBoolean("worker_cleanup_required",false));
            preserveResult(item,item.recheckReason.length()>0?item.recheckReason:"用户发起再次检测");
            item.raw=json;item.resultFile="";item.state=mapState(o);item.detail=resultSummary(o);item.recheckReason="";
        }catch(Throwable e){workerLost(token,"结果解析失败："+stack(e));return;}
        // Seal this reply before asynchronous storage; duplicate replies cannot archive/consume twice.
        awaitingResult=false;
        if(!workerLifecycle.sealForStorage(token)){pauseBatch("worker 生命周期未能封存当前结果 generation="+token);return;}
        persistState();
        storage.execute(new Runnable(){public void run(){
            String failure="";
            try{
                String resultName=digestText(item.path)+"-"+digestText(json)+".json";
                if(!json.equals(readFile(new File(new File(getFilesDir(),"results"),resultName))))throw new IOException("结果文件写回校验失败");
                JSONArray rows=new JSONObject(readFile(new File(getFilesDir(),"sourcecheck-state.json"))).getJSONArray("sources");
                boolean saved=false;for(int i=0;i<rows.length();i++){JSONObject row=rows.getJSONObject(i);if(item.path.equals(row.optString("path"))&&resultName.equals(row.optString("result_file"))&&!"检测中".equals(row.optString("state"))){saved=true;break;}}
                if(!saved)throw new IOException("结果状态写回校验失败");
            }catch(Throwable e){failure=stack(e);}
            final String error=failure;
            handler.post(new Runnable(){public void run(){
                if(destroyed||!checking||!batch.accepts(token))return;
                if(error.length()>0){item.state="待检测";item.recheckReason="本项结果保存失败";pauseBatch("本项结果保存失败，已暂停："+error);return;}
                if(!batch.complete(token))return;generation=batch.token();
                if(recycle||activeWorkerDisconnected){
                    if(activeWorkerDisconnected)appendError("结果保存成功；因worker写回期间断连而回收："+activeDisconnectReason);
                    cleanupWorker();
                }
                progress.setProgress(batch.completed());refresh();
                final int nextToken=generation;nextRun=new Runnable(){public void run(){if(nextToken==batch.token()&&checking)runNext();}};handler.post(nextRun);
            }});
        }});
    }
    private String mapState(JSONObject result){
        JSONObject usability=result.optJSONObject("usability");
        return BatchQueue.displayUsabilityState(usability==null?"":usability.optString("state"),result.optString("status"),result.optString("category"));
    }
    private boolean isRetestable(SourceItem item){return BatchQueue.isRetestableState(item.state);}
    private String coveredText(JSONObject result){
        JSONArray capabilities=result.optJSONArray("capabilities");if(capabilities!=null&&capabilities.length()>0){StringBuilder c=new StringBuilder();for(int i=0;i<capabilities.length();i++){if(c.length()>0)c.append("、");c.append(String.valueOf(capabilities.opt(i)));}return "已验证能力："+c+"（接口调用不等于播放解码）";}
        JSONObject coverage=result.optJSONObject("coverage");if(coverage==null)return "";
        StringBuilder text=new StringBuilder();String[] keys={"homeContent","categoryContent","searchContent","detailContent","playerContent"};
        for(String key:keys)if(coverage.optBoolean(key,false)){if(text.length()>0)text.append("、");text.append(key);}
        return text.length()==0?"":"已验证："+text+"（接口返回；未代表解码播放）";
    }
    private String usabilitySummary(JSONObject result){
        JSONObject usability=result.optJSONObject("usability");
        if(usability==null||!BatchQueue.isUsabilityState(usability.optString("state")))return "";
        StringBuilder text=new StringBuilder("可用性：").append(mapState(result));
        String reason=usability.optString("reason","").trim();if(reason.length()>0)text.append(" · ").append(reason);
        String level=usability.optString("evidence_level","");
        String evidence="media_http".equals(level)?"媒体 HTTP 响应":"player_interface".equals(level)?"播放接口返回（媒体未验证）":"detail_interface".equals(level)?"详情接口返回（媒体未验证）":"listing".equals(level)?"影片列表（媒体未验证）":"static".equals(level)?"静态检查（媒体未验证）":"none".equals(level)?"尚无媒体验证证据":level;
        if(evidence.length()>0)text.append("\n证据等级：").append(evidence);
        JSONArray features=usability.optJSONArray("partial_features");
        if(features!=null&&features.length()>0){text.append("\n部分能力/限制：");for(int i=0;i<features.length();i++){if(i>0)text.append("、");text.append(String.valueOf(features.opt(i)));}}
        JSONObject scope=result.optJSONObject("verification_scope");
        text.append("\n视频解码：").append(scope!=null&&scope.optBoolean("media_decoding_verified",false)?"已验证":"未验证");
        return text.toString();
    }
    private void appendEnvironmentRequirements(StringBuilder detail,JSONObject result){
        JSONObject env=result.optJSONObject("environment_requirements");if(env==null)return;
        detail.append("Python源环境预检（静态，不执行import）\n运行时 Python ").append(env.optString("python_version","未知"));
        if(!env.optBoolean("import_scan_complete",true))detail.append(" · import列表超过预检上限");
        detail.append("\n");
        JSONArray imports=env.optJSONArray("imports");
        if(imports!=null&&imports.length()>0){
            for(int i=0;i<imports.length();i++){JSONObject row=imports.optJSONObject(i);if(row==null)continue;
                detail.append("· ").append(row.optString("module","模块")).append("：");
                String state=row.optString("state","");
                if("stdlib".equals(state))detail.append("Python标准库");
                else if("companion".equals(state))detail.append("源目录配套模块");
                else if("runtime_module".equals(state))detail.append("当前Python运行时可发现");
                else if("base_compatibility_candidate".equals(state))detail.append("base.spider需核对壳兼容");
                else detail.append("当前环境未定位（可能是可选/动态依赖）");
                detail.append("\n");
            }
        }
        JSONArray declared=env.optJSONArray("getDependence_declared");
        if(declared!=null&&declared.length()>0){detail.append("壳声明依赖（getDependence）\n");
            for(int i=0;i<declared.length();i++){JSONObject row=declared.optJSONObject(i);if(row!=null)detail.append("· ").append(row.optString("name","未命名依赖")).append("\n");}}
        if(env.optBoolean("getDependence_is_dynamic",false))detail.append("getDependence依赖为动态计算，静态预检未执行该方法\n");
        JSONArray unresolved=env.optJSONArray("unresolved_import_candidates");
        if(unresolved!=null&&unresolved.length()>0)detail.append("未定位import候选不等同于必需依赖缺失；以实际加载异常为准\n");
        String note=env.optString("note","");if(note.length()>0)detail.append(note).append("\n");
        detail.append("\n");
    }
    private void appendDiagnosticEvidence(StringBuilder detail,JSONObject result){
        JSONObject sampling=result.optJSONObject("sampling");if(sampling==null)return;
        JSONArray probes=sampling.optJSONArray("http_probes");
        if(probes!=null&&probes.length()>0){
            detail.append("\n媒体 HTTP 探测证据\n尝试 ").append(sampling.optInt("media_attempted",probes.length()))
                  .append(" 次 · 累计读取 ").append(sampling.optInt("media_bytes",0)).append(" 字节\n");
            for(int i=0;i<probes.length();i++){
                JSONObject p=probes.optJSONObject(i);if(p==null)continue;
                int status=p.optInt("http_status",0);detail.append("· HTTP ").append(status>0?String.valueOf(status):"未收到响应")
                    .append(" · ").append(p.optString("content_type","unknown"))
                    .append(" · ").append(p.optString("container","unknown"))
                    .append(" · ").append(p.optInt("bytes_read",0)).append(" 字节");
                JSONObject headerPresence=p.optJSONObject("request_header_presence");if(headerPresence!=null)detail.append(" · 请求头 Referer=").append(headerPresence.optBoolean("referer")?"有":"无").append(" / Origin=").append(headerPresence.optBoolean("origin")?"有":"无").append(" / UA=").append(headerPresence.optBoolean("user-agent")?"有":"无").append(" / Cookie=").append(headerPresence.optBoolean("cookie")?"有":"无");
                if(p.optBoolean("hls_segment_requested",false))detail.append("\n  HLS首分片 HTTP ").append(p.optInt("hls_segment_http_status",0)>0?String.valueOf(p.optInt("hls_segment_http_status")):"未响应").append(" · ").append(p.optInt("hls_segment_bytes_read",0)).append(" 字节 · ").append(p.optBoolean("hls_segment_valid",false)?"HTTP通过":"未通过").append(" · ").append(p.optString("hls_segment_content_type","unknown"));
                String error=p.optString("error_kind","");if(error.length()>0)detail.append(" · ").append(error);
                detail.append("\n");
            }
        }
        JSONObject deep=result.optJSONObject("deep_media_validation");if(deep!=null)detail.append("\nAndroid解码冒烟：").append(deep.optString("state","unknown")).append(" · ").append(deep.optBoolean("media_decoding_verified",false)?"短时轨道播放推进":"未确认解码推进").append(" · tracks=").append(deep.optJSONArray("track_types")==null?"[]":deep.optJSONArray("track_types").toString()).append(" · 最多8秒；不等同完整播放验收\n");
        JSONArray stops=sampling.optJSONArray("stop_reasons");
        if(stops!=null&&stops.length()>0){detail.append("连续失败早停\n");for(int i=0;i<stops.length();i++){
            JSONObject row=stops.optJSONObject(i);if(row==null)continue;
            detail.append("· ").append(row.optString("stage","阶段"));String origin=row.optString("origin","");
            if(origin.length()>0)detail.append(" / ").append(origin);
            detail.append(" · ").append(row.optInt("attempts",0)).append(" 次同因 · ").append(row.optString("cause","")).append("\n");
        }}
        JSONArray warnings=result.optJSONArray("compatibility_warnings");
        if(warnings!=null&&warnings.length()>0){detail.append("兼容提示\n");for(int i=0;i<warnings.length();i++){
            JSONObject row=warnings.optJSONObject(i);if(row==null)continue;
            detail.append("· ").append(row.optString("stage","阶段")).append(" / ")
                  .append(row.optString("field","字段")).append("：").append(row.optString("reason","")).append("\n");
        }}
    }
    private String resultSummary(JSONObject result){
        String assessment=result.optString("assessment","").trim(),summary=result.optString("summary","").trim(),body=usabilitySummary(result);
        if(body.length()>0){if(summary.length()>0)body+="\n接口诊断："+summary;}
        else if(assessment.length()==0)body=summary.length()>0?summary:result.optString("detail","");
        else body=summary.length()==0||summary.equals(assessment)?assessment:assessment+" · "+summary;
        String covered=coveredText(result);return body+(covered.length()>0?"\n"+covered:"");
    }
    private void clearRetiringWorker(IBinder expected){
        if(!workerLifecycle.clearRetiring(expected))return;
        if(retiringDeathRecipient!=null)try{expected.unlinkToDeath(retiringDeathRecipient,0);}catch(Throwable ignored){}
        retiringDeathRecipient=null;
        appendError("worker 退役已确认");
    }
    private void probeRetiringWorker(){
        if(!workerLifecycle.beginRetirementProbe())return;
        final IBinder expected=(IBinder)workerLifecycle.retiringBinder();
        new Thread(new Runnable(){public void run(){
            boolean alive=true;try{alive=expected.pingBinder();}catch(Throwable e){alive=false;}
            final boolean live=alive;handler.post(new Runnable(){public void run(){
                if(!workerLifecycle.finishRetirementProbe(expected))return;
                if(!live){clearRetiringWorker(expected);if(checking&&!destroyed){if(nextRun!=null)handler.removeCallbacks(nextRun);runNext();}}
                else appendError("退役Binder ping仍响应 pid="+workerLifecycle.retiringPid()+" elapsed="+(android.os.SystemClock.elapsedRealtime()-workerLifecycle.retirementStarted()));
            }});
        }} ,"sourcecheck-retirement-ping").start();
    }
    private void cleanupWorker(){
        if(watchdog!=null)handler.removeCallbacks(watchdog);if(nextRun!=null)handler.removeCallbacks(nextRun);
        final IBinder retiring=(IBinder)workerLifecycle.activeBinder();
        final ServiceConnection oldConnection=(ServiceConnection)workerLifecycle.activeConnection();
        final boolean wasBound=bound;final Messenger oldMessenger=serviceMessenger;final int oldPid=workerPid;
        // Transfer callback ownership before stop/unbind/death callbacks can run.
        bound=false;serviceMessenger=null;incomingMessenger=null;workerPid=0;activeWorkerDisconnected=false;activeDisconnectReason="";
        workerLifecycle.retireActive(oldConnection,retiring,oldPid,android.os.SystemClock.elapsedRealtime());
        if(retiring!=null){
            final IBinder retiredBinder=retiring;
            final ServiceConnection retiredConnection=oldConnection;
            retiringDeathRecipient=new IBinder.DeathRecipient(){public void binderDied(){handler.post(new Runnable(){public void run(){
                if(!workerLifecycle.isRetiring(retiredBinder,retiredConnection))return;clearRetiringWorker(retiredBinder);
                if(checking&&!destroyed){if(nextRun!=null)handler.removeCallbacks(nextRun);runNext();}
            }});}};
            try{retiring.linkToDeath(retiringDeathRecipient,0);}catch(Throwable dead){clearRetiringWorker(retiring);}
        }
        deathRecipient=null;
        if(oldMessenger!=null)try{oldMessenger.send(Message.obtain(null,CheckService.MSG_STOP));}catch(Throwable ignored){}
        if(wasBound&&oldConnection!=null)try{unbindService(oldConnection);}catch(Throwable e){appendError("解绑服务："+stack(e));}
        appendError("worker 回收 generation="+generation+" pid="+oldPid+" completed="+batch.completed());
        if(oldPid>0&&oldPid!=Process.myPid())try{Process.killProcess(oldPid);}catch(Throwable e){appendError("回收 worker："+stack(e));}
    }
    private void pauseBatch(String why){
        batch.pause();generation=batch.token();awaitingResult=false;checking=false;cleanupWorker();RunGuardService.stop(this);workerModeSpinner.setEnabled(true);
        if(currentIndex<sources.size()&&"检测中".equals(sources.get(currentIndex).state)){SourceItem item=sources.get(currentIndex);item.state="待检测";item.detail=why;item.recheckReason=why;}
        progress.setVisibility(View.GONE);appendError("批次暂停："+why);persistState();refresh();setStatus(why+"；整批已暂停，未执行项保留，点击继续待检");
    }
    private void stopCheck(String why){if(importing){importCancelled=true;setStatus("正在停止并回滚本批导入…");return;}if(!checking){setStatus("当前没有检测任务");return;}pauseBatch(why);}

    private void showDetail(final SourceItem item){
        try{
            final JSONObject result=new JSONObject(resultText(item));
            final StringBuilder detail=new StringBuilder();
            detail.append("状态：").append(item.state).append("\n源文件：").append(item.rel).append("\n\n");
            detail.append("检测结论\n").append(("待检测".equals(item.state)||"检测中".equals(item.state))?"本项本轮尚未完成；以下为上次保留结果\n":"").append(resultSummary(result)).append("\n\n");
            appendEnvironmentRequirements(detail,result);
            appendDiagnosticEvidence(detail,result);
            JSONObject scope=result.optJSONObject("verification_scope");
            if(scope!=null){detail.append("验证范围\n动态接口调用：").append(scope.optBoolean("dynamic_interfaces_executed")?"有":"无");detail.append("\n媒体 HTTP 响应：").append(scope.optBoolean("media_http_response_verified")?"已验证":"未验证");detail.append("\n视频解码：").append(scope.optBoolean("media_decoding_verified")?"已验证":"未验证").append("\n\n");}
            else detail.append("验证范围\n未记录媒体 HTTP 验证范围；视频解码未验证\n\n");
            if(item.recheckReason.length()>0)detail.append("待重测原因\n").append(item.recheckReason).append("\n\n");
            String next=result.optString("next_action","");if(next.length()>0)detail.append("建议\n").append(next).append("\n\n");
            JSONArray checks=result.optJSONArray("checks");
            if(checks!=null){detail.append("接口阶段\n");for(int i=0;i<checks.length();i++){JSONObject stage=checks.optJSONObject(i);if(stage==null)continue;String name=stage.optString("stage",stage.optString("step","阶段"));String state=stage.optString("status");String line="· "+name+"  "+state;long ms=stage.optLong("ms",0);if(ms>0)line+="  "+ms+" ms";String text=stage.optString("detail","");detail.append(line);if(text.length()>0)detail.append("\n  ").append(text);detail.append("\n");}}
            JSONArray diagnostics=result.optJSONArray("diagnostics");
            if(diagnostics!=null&&diagnostics.length()>0){detail.append("\n诊断\n");for(int i=0;i<diagnostics.length();i++){JSONObject d=diagnostics.optJSONObject(i);if(d==null)continue;detail.append("· ").append(d.optString("stage","诊断")).append("：").append(d.optString("message","")).append("\n");String action=d.optString("next_action","");if(action.length()>0)detail.append("  ").append(action).append("\n");}}
            String logs=result.optString("logs","");if(logs.length()>0)detail.append("\n源日志").append(result.optBoolean("logs_truncated",false)?"（已截断）":"").append("\n").append(logs);
            final String text=detail.toString();TextView content=text(text,13,DARK,false);content.setTextIsSelectable(true);content.setPadding(dp(16),dp(12),dp(16),dp(12));
            android.widget.ScrollView scroll=new android.widget.ScrollView(this);scroll.setFillViewport(true);scroll.addView(content);
            new AlertDialog.Builder(this).setTitle(item.name).setView(scroll).setPositiveButton("关闭",null).setNeutralButton("复制详情",new android.content.DialogInterface.OnClickListener(){public void onClick(android.content.DialogInterface dialog,int which){android.content.ClipboardManager cm=(android.content.ClipboardManager)getSystemService(CLIPBOARD_SERVICE);cm.setPrimaryClip(android.content.ClipData.newPlainText("检测详情",text));Toast.makeText(MainActivity.this,"详情已复制",Toast.LENGTH_SHORT).show();}}).show();
        }catch(Throwable e){showError("详情读取失败",e);}
    }
    private void exportReport(){Intent i=new Intent(Intent.ACTION_CREATE_DOCUMENT);i.addCategory(Intent.CATEGORY_OPENABLE);i.setType("application/json");i.putExtra(Intent.EXTRA_TITLE,"sourcecheck-report.json");startActivityForResult(i,REQ_EXPORT);}
    private String resultText(SourceItem item){if(item.raw.length()>0)return item.raw;if(item.resultFile.length()>0)return readFile(new File(new File(getFilesDir(),"results"),item.resultFile));return "{}";}
    private void writeExport(final Uri uri){
        if(uri==null)return;
        final ArrayList<SourceItem> snapshot=new ArrayList<SourceItem>();for(SourceItem original:sources){SourceItem item=new SourceItem(original.name,original.rel,original.path);item.state=original.state;item.detail=original.detail;item.raw=original.raw;item.resultFile=original.resultFile;item.history=original.history;item.recheckReason=original.recheckReason;snapshot.add(item);}
        setStatus("正在后台导出 JSON 报告…");storage.execute(new Runnable(){public void run(){OutputStream out=null;try{
            out=getContentResolver().openOutputStream(uri,"w");if(out==null)throw new IOException("创建报告输出流失败");
            out.write(("{\"app_version\":\""+APP_VERSION+"\",\"worker_mode\":\""+(reportWorkerMode==WorkerModePolicy.BATCH_REUSE?"batch_reuse":"per_source")+"\",\"created_at\":"+System.currentTimeMillis()+",\"sources\":[").getBytes("UTF-8"));
            boolean first=true;for(SourceItem item:snapshot){
                JSONObject row=new JSONObject();row.put("name",item.name);row.put("path",item.rel);row.put("status",item.state);row.put("detail",item.detail);row.put("recheck_reason",item.recheckReason);
                String checkerVersion="",raw=resultText(item);try{JSONObject result=new JSONObject(raw);checkerVersion=result.optString("checker_version","");row.put("result",result);JSONObject usability=result.optJSONObject("usability");if(usability!=null)row.put("usability",usability);}catch(Exception e){row.put("result",raw);}
                row.put("result_is_previous",BatchQueue.isPreviousResult(APP_VERSION,checkerVersion,item.state));row.put("result_checker_version",checkerVersion);row.put("history",new JSONArray(item.history));
                if(!first)out.write(',');first=false;out.write(row.toString().getBytes("UTF-8"));
            }
            out.write("]}".getBytes("UTF-8"));out.flush();handler.post(new Runnable(){public void run(){if(!destroyed)setStatus("JSON 报告已导出");}});
        }catch(final Throwable e){handler.post(new Runnable(){public void run(){if(!destroyed)showError("导出失败",e);}});}finally{if(out!=null)try{out.close();}catch(Exception ignored){}}}});
    }

    private static final class RowHolder { TextView name, detail, badge; }
    private final class SourceAdapter extends BaseAdapter {
        private final ArrayList<SourceItem> visible=new ArrayList<SourceItem>();
        @Override public void notifyDataSetChanged(){
            visible.clear();String q=search==null?"":search.getText().toString().trim().toLowerCase(Locale.ROOT);
            String f=filterSpinner==null?"全部状态":String.valueOf(filterSpinner.getSelectedItem());
            for(SourceItem s:sources)if((q.length()==0||s.name.toLowerCase(Locale.ROOT).contains(q)||s.rel.toLowerCase(Locale.ROOT).contains(q))&&("全部状态".equals(f)||"全部".equals(f)||f.equals(s.state)))visible.add(s);
            super.notifyDataSetChanged();
        }
        public int getCount(){return visible.size();}public Object getItem(int p){return visible.get(p);}public long getItemId(int p){return p;}
        public View getView(int p,View convert,ViewGroup parent){
            RowHolder h;LinearLayout card;
            if(convert==null){
                card=new LinearLayout(MainActivity.this);card.setOrientation(LinearLayout.HORIZONTAL);card.setGravity(Gravity.CENTER_VERTICAL);
                card.setPadding(dp(12),dp(10),dp(10),dp(10));card.setBackground(round(Color.WHITE,14));
                h=new RowHolder();h.badge=text("",11,Color.WHITE,true);h.badge.setGravity(Gravity.CENTER);h.badge.setPadding(dp(4),dp(6),dp(4),dp(6));
                LinearLayout.LayoutParams bp=new LinearLayout.LayoutParams(dp(66),-2);bp.rightMargin=dp(10);card.addView(h.badge,bp);
                LinearLayout body=new LinearLayout(MainActivity.this);body.setOrientation(LinearLayout.VERTICAL);
                h.name=text("",14,DARK,true);h.name.setMaxLines(1);h.name.setEllipsize(android.text.TextUtils.TruncateAt.END);
                h.detail=text("",11,Color.rgb(91,105,96),false);h.detail.setMaxLines(2);h.detail.setEllipsize(android.text.TextUtils.TruncateAt.END);h.detail.setPadding(0,dp(3),0,0);
                body.addView(h.name);body.addView(h.detail);card.addView(body,new LinearLayout.LayoutParams(0,-2,1));card.setTag(h);
                card.setLayoutParams(new android.widget.AbsListView.LayoutParams(-1,-2));
            }else{card=(LinearLayout)convert;h=(RowHolder)card.getTag();}
            SourceItem s=visible.get(p);h.name.setText(s.name);
            String secondary=s.rel+(s.detail.length()>0?"\n"+s.detail:"\n等待开始联网检测");h.detail.setText(secondary);
            h.badge.setText(s.state);h.badge.setBackground(round(stateColor(s.state),10));
            h.detail.setTextColor(("疑似失效".equals(s.state)||"失效".equals(s.state)||"错误".equals(s.state))?Color.rgb(158,65,55):Color.rgb(91,105,96));
            return card;
        }
    }
    private int stateColor(String s){if("可用".equals(s)||"流响应通过".equals(s)||"播放接口通过".equals(s)||"通过".equals(s)||"快速通过".equals(s)||"静态通过".equals(s))return GREEN;if("疑似失效".equals(s)||"失效".equals(s)||"错误".equals(s))return Color.rgb(184,66,56);if("部分可用".equals(s))return Color.rgb(142,110,32);if("待验证".equals(s))return Color.rgb(78,107,133);if("环境异常".equals(s)||"需配置".equals(s)||"检测中".equals(s)||"超时".equals(s))return Color.rgb(181,111,35);return Color.rgb(92,109,98);}
    private void refresh(){
        if(adapter!=null)adapter.notifyDataSetChanged();
        if(summary!=null){int usable=0,partial=0,unverified=0,environment=0,config=0,suspect=0,pending=0,oldPass=0,oldPart=0,oldFail=0,oldOther=0;
            for(SourceItem item:sources){String state=item.state;
                if("可用".equals(state))usable++;else if("部分可用".equals(state))partial++;
                else if("待验证".equals(state))unverified++;else if("环境异常".equals(state))environment++;
                else if("需配置".equals(state))config++;else if("疑似失效".equals(state))suspect++;
                else if("待检测".equals(state)||"检测中".equals(state))pending++;
                else if("流响应通过".equals(state)||"播放接口通过".equals(state)||"通过".equals(state)||"快速通过".equals(state)||"静态通过".equals(state))oldPass++;
                else if("部分".equals(state)||"未测全".equals(state))oldPart++;else if("失效".equals(state)||"错误".equals(state))oldFail++;else oldOther++;
            }
            String text="源 "+sources.size()+"   可用 "+usable+"   部分可用 "+partial+"   待验证 "+unverified+"\n环境异常 "+environment+"   需配置 "+config+"   疑似失效 "+suspect+"   待检 "+pending;
            if(oldPass+oldPart+oldFail+oldOther>0)text+="\n旧结果：通过 "+oldPass+"   部分 "+oldPart+"   失效/错误 "+oldFail+"   其他 "+oldOther;
            summary.setText(text);
        }
        if(progress!=null&&checking){progress.setMax(Math.max(1,batch.size()));progress.setProgress(batch.completed());}
    }
    private void setStatus(String s){if(status!=null)status.setText(s);}
    private void showError(String title,Throwable e){String msg=stack(e);setStatus(title+"："+e.getMessage());new AlertDialog.Builder(this).setTitle(title).setMessage(msg).setPositiveButton("关闭",null).setNeutralButton("复制",new android.content.DialogInterface.OnClickListener(){public void onClick(android.content.DialogInterface d,int w){android.content.ClipboardManager cm=(android.content.ClipboardManager)getSystemService(CLIPBOARD_SERVICE);cm.setPrimaryClip(android.content.ClipData.newPlainText(title,msg));}}).show();}

    private void restoreConfig(){
        timeoutInput.setText(savedConfig.optString("timeout","30"));keyword.setText(savedConfig.optString("keyword",""));extendInput.setText(savedConfig.optString("extend",""));
        // Missing setting uses the full-mode default; a saved false is an explicit choice.
        playbackInput.setChecked(savedConfig.optBoolean("playback",true));deepMediaInput.setChecked(savedConfig.optBoolean("deep_media",false));
        String mode=savedConfig.optString("mode","full");modeSpinner.setSelection("quick".equals(mode)?1:"static".equals(mode)?2:0);
        String workerMode=savedConfig.optString("worker_mode","batch_reuse");workerModeSpinner.setSelection(WorkerModePolicy.restoreMode(workerMode)==WorkerModePolicy.PER_SOURCE?1:0);reportWorkerMode=WorkerModePolicy.restoreMode(workerMode);
    }
    private JSONObject captureConfig(){
        if(timeoutInput==null)return savedConfig;
        try{JSONObject c=new JSONObject();c.put("timeout",timeoutInput.getText().toString());c.put("keyword",keyword.getText().toString());c.put("extend",extendInput.getText().toString());c.put("mode",selectedMode());c.put("playback",playbackInput.isChecked());c.put("deep_media",deepMediaInput!=null&&deepMediaInput.isChecked());c.put("worker_mode",workerModeSpinner!=null&&workerModeSpinner.getSelectedItemPosition()==0?"batch_reuse":"per_source");savedConfig=c;}catch(Exception ignored){}
        return savedConfig;
    }
    private String digestText(String text)throws Exception{byte[] digest=java.security.MessageDigest.getInstance("SHA-256").digest(text.getBytes("UTF-8"));StringBuilder out=new StringBuilder();for(byte value:digest)out.append(String.format(Locale.ROOT,"%02x",value&255));return out.toString();}
    private void loadState(){
        File f=new File(getFilesDir(),"sourcecheck-state.json");if(!f.isFile()&&!new File(f.getPath()+".bak").isFile())return;
        FileInputStream in=null;
        try{
            in=new AtomicFile(f).openRead();ByteArrayOutputStream b=new ByteArrayOutputStream();byte[] buf=new byte[8192];int n;while((n=in.read(buf))!=-1)b.write(buf,0,n);JSONObject root=new JSONObject(b.toString("UTF-8"));
            savedConfig=root.optJSONObject("config");if(savedConfig==null)savedConfig=new JSONObject();String oldVersion=root.optString("app_version","");playbackUpgradeNotice=!APP_VERSION.equals(oldVersion)&&savedConfig.has("playback")&&!savedConfig.optBoolean("playback",true);String oldWorkerMode=savedConfig.optString("worker_mode","");if(WorkerModePolicy.migrateLegacyDefault(oldVersion,oldWorkerMode)){savedConfig.put("worker_mode","batch_reuse");savedConfig.put("worker_mode_migration","旧版默认逐源模式升级为批次复用，避免批量队列等待旧进程");}reportWorkerMode=WorkerModePolicy.restoreMode(root.optString("last_worker_mode",savedConfig.optString("worker_mode","batch_reuse")));
            JSONArray a=root.optJSONArray("sources");if(a==null)return;if(a.length()>MAX_SOURCES)throw new IOException("已存源列表超过500项");
            for(int i=0;i<a.length();i++){
                JSONObject o=a.getJSONObject(i);String path=o.optString("path");File local=new File(path);if(!local.isFile())lastCrash="部分导入副本已缺失，请重新导入对应源";
                SourceItem item=new SourceItem(o.optString("name",local.getName()),o.optString("rel",local.getName()),path);item.state=o.optString("state","待检测");item.detail=o.optString("detail","");item.raw=o.optString("raw","");item.resultFile=o.optString("result_file","");item.recheckReason=o.optString("recheck_reason","");
                item.history=o.optString("history","[]");String historyFile=o.optString("history_file","");if(historyFile.length()>0)item.history=readFile(new File(new File(getFilesDir(),"results"),historyFile));new JSONArray(item.history);
                if("检测中".equals(item.state)){item.state="待检测";item.detail="进程或界面重建，原批次已暂停；点击继续待检";item.recheckReason=item.detail;}
                if(item.recheckReason.length()==0){JSONObject result=new JSONObject(resultText(item));JSONObject usability=result.optJSONObject("usability");if(BatchQueue.legacyBackgroundError(usability==null?"":usability.optString("state"),result.optString("category"),result.optString("detail"))){item.state="待检测";item.recheckReason="旧版后台启动服务失败，属于应用运行环境问题，请在 "+APP_VERSION+" 重新检测";item.detail=item.recheckReason;}}
                if(!"待检测".equals(item.state)){JSONObject result=new JSONObject(resultText(item));if(result.has("status")||result.has("usability")){item.state=mapState(result);item.detail=resultSummary(result);}}
                 JSONObject loadedResult=new JSONObject(resultText(item));String checker=loadedResult.optString("checker_version","");
                 if(checker.length()>0&&!APP_VERSION.equals(checker)&&"待检测".equals(item.state)){
                     item.detail="旧结果（检测器 "+checker+"），本轮待重新联网检测";
                     if(item.recheckReason.length()==0)item.recheckReason=item.detail;
                 }
                sources.add(item);
            }
        }catch(Exception e){lastCrash="状态恢复失败："+stack(e);writePrivate("last-crash.txt",lastCrash);}finally{if(in!=null)try{in.close();}catch(Exception ignored){}}
    }
    private void persistState(){
        final JSONObject configuration=captureConfig();
        final ArrayList<SourceItem> snapshot=new ArrayList<SourceItem>();
        for(SourceItem original:sources){SourceItem copy=new SourceItem(original.name,original.rel,original.path);copy.state=original.state;copy.detail=original.detail;copy.raw=original.raw;copy.resultFile=original.resultFile;copy.history=original.history;copy.recheckReason=original.recheckReason;snapshot.add(copy);}
        storage.execute(new Runnable(){public void run(){
            try{JSONObject state=new JSONObject();JSONArray rows=new JSONArray();File results=new File(getFilesDir(),"results");if(!results.isDirectory()&&!results.mkdirs())throw new IOException("创建结果目录失败");
                for(SourceItem item:snapshot){JSONObject row=new JSONObject();row.put("name",item.name);row.put("rel",item.rel);row.put("recheck_reason",item.recheckReason);if(!"[]".equals(item.history)){File historyFile=new File(results,"history-"+digestText(item.path)+"-"+digestText(item.history)+".json");if(!historyFile.isFile())atomicWrite(historyFile,item.history);row.put("history_file",historyFile.getName());}row.put("path",item.path);row.put("state",item.state);row.put("detail",item.detail.length()>2000?item.detail.substring(0,2000)+"…（完整错误见详情/日志）":item.detail);byte[] digest=java.security.MessageDigest.getInstance("SHA-256").digest(item.path.getBytes("UTF-8"));StringBuilder hash=new StringBuilder();for(byte value:digest){hash.append(String.format(Locale.ROOT,"%02x",value&255));}String resultId=hash.toString();File resultFile=new File(results,resultId+".json");if(item.raw.length()>0){resultFile=new File(results,resultId+"-"+digestText(item.raw)+".json");if(!resultFile.isFile())atomicWrite(resultFile,item.raw);row.put("result_file",resultFile.getName());}else if(item.resultFile.length()>0){row.put("result_file",item.resultFile);}rows.put(row);}
                state.put("app_version",APP_VERSION);state.put("config",configuration);state.put("last_worker_mode",reportWorkerMode==WorkerModePolicy.BATCH_REUSE?"batch_reuse":"per_source");state.put("sources",rows);atomicWrite(new File(getFilesDir(),"sourcecheck-state.json"),state.toString());
            }catch(final Throwable e){appendError("状态保存失败："+stack(e));handler.post(new Runnable(){public void run(){if(!destroyed)showError("状态保存失败",e);}});}
        }});
    }
    private void atomicWrite(File file,String text)throws IOException{AtomicFile atom=new AtomicFile(file);FileOutputStream out=null;try{out=atom.startWrite();out.write(text.getBytes("UTF-8"));atom.finishWrite(out);}catch(IOException error){if(out!=null)atom.failWrite(out);throw error;}}
    private void writePrivate(String name,String text){FileOutputStream out=null;try{out=openFileOutput(name,MODE_PRIVATE);out.write(text.getBytes("UTF-8"));}catch(Exception ignored){}finally{if(out!=null)try{out.close();}catch(Exception ignored){}}}
    private void rotateLegacyErrorLog(){
        android.content.SharedPreferences prefs=getSharedPreferences("sourcecheck-log",MODE_PRIVATE);
        if(APP_VERSION.equals(prefs.getString("version","")))return;
        File current=new File(getFilesDir(),"sourcecheck-errors.log");
        if(current.isFile()&&current.length()>0){
            File archive=new File(getFilesDir(),"sourcecheck-errors-legacy-"+System.currentTimeMillis()+".log");
            if(!current.renameTo(archive)){
                FileInputStream in=null;FileOutputStream out=null;
                try{in=new FileInputStream(current);out=new FileOutputStream(archive);byte[] buf=new byte[8192];int n;while((n=in.read(buf))!=-1)out.write(buf,0,n);out.flush();if(archive.length()==current.length())current.delete();else archive.delete();}
                catch(Exception e){if(archive.exists())archive.delete();}
                finally{if(in!=null)try{in.close();}catch(Exception ignored){}if(out!=null)try{out.close();}catch(Exception ignored){}}
            }
        }
        writePrivate("sourcecheck-errors.log","SourceCheck "+APP_VERSION+" error log started "+System.currentTimeMillis()+"\n");
        prefs.edit().putString("version",APP_VERSION).apply();
    }
    private void appendError(String text){FileOutputStream out=null;try{out=openFileOutput("sourcecheck-errors.log",MODE_APPEND);out.write(("["+APP_VERSION+" "+System.currentTimeMillis()+"] "+text+"\n\n").getBytes("UTF-8"));}catch(Exception ignored){}finally{if(out!=null)try{out.close();}catch(Exception ignored){}}}
    private void exportLog(){try{Intent i=new Intent(Intent.ACTION_CREATE_DOCUMENT);i.addCategory(Intent.CATEGORY_OPENABLE);i.setType("text/plain");i.putExtra(Intent.EXTRA_TITLE,"sourcecheck-native-errors.txt");startActivityForResult(i,REQ_LOG);}catch(Throwable e){showError("日志导出失败",e);}}
    private void writeLogExport(Uri uri){if(uri==null)return;OutputStream out=null;try{String log="SourceCheck "+APP_VERSION+"\n\n最近启动错误：\n"+(new File(getFilesDir(),"last-crash.txt").isFile()?readFile(new File(getFilesDir(),"last-crash.txt")):"暂无启动异常")+"\n\n运行日志：\n"+(new File(getFilesDir(),"sourcecheck-errors.log").isFile()?readFile(new File(getFilesDir(),"sourcecheck-errors.log")):"暂无运行日志");out=getContentResolver().openOutputStream(uri,"w");if(out==null)throw new IOException("打开日志输出失败");out.write(log.getBytes("UTF-8"));setStatus("原生错误日志已导出");}catch(Throwable e){showError("日志导出失败",e);}finally{if(out!=null)try{out.close();}catch(Exception ignored){}}}
    private void clearImports(){
        if(checking||importing){setStatus("请先停止当前任务，再清空列表");return;}
        if(sources.isEmpty()){setStatus("列表已经为空");return;}
        new AlertDialog.Builder(this).setTitle("清空全部 "+sources.size()+" 个源？")
            .setMessage("将清空全部导入源、检测结果和历史记录（包括当前筛选未显示的源）。仅删除应用内副本，原始源文件和已导出的报告保留。")
            .setNegativeButton("取消",null).setPositiveButton("清空",new android.content.DialogInterface.OnClickListener(){public void onClick(android.content.DialogInterface d,int which){
                if(checking||importing){setStatus("请先停止当前任务，再清空列表");return;}
                importing=true;sources.clear();savedResults.clear();
                if(search!=null)search.setText("");if(filterSpinner!=null)filterSpinner.setSelection(0);
                if(progress!=null){progress.setProgress(0);progress.setVisibility(View.GONE);}
                refresh();setStatus("列表已清空，正在清理应用内副本…");
                storage.execute(new Runnable(){public void run(){
                    Throwable failure=null;
                    try{deleteTree(new File(getFilesDir(),"imports"));deleteTree(new File(getFilesDir(),"results"));}catch(Throwable error){failure=error;}
                    final Throwable error=failure;
                    handler.post(new Runnable(){public void run(){importing=false;if(destroyed)return;if(error!=null)showError("清理副本失败",error);else setStatus("已清空全部导入源和检测结果，原始文件保留");}});
                }});
                persistState();
            }}).show();
    }
    private String readFile(File f){FileInputStream in=null;try{in=new AtomicFile(f).openRead();ByteArrayOutputStream b=new ByteArrayOutputStream();byte[] buf=new byte[4096];int n;while((n=in.read(buf))!=-1)b.write(buf,0,n);return b.toString("UTF-8");}catch(Exception e){return "读取错误日志失败："+e.getMessage();}finally{if(in!=null)try{in.close();}catch(Exception ignored){}}}
    @Override protected void onResume(){super.onResume();resumed=true;}
    @Override protected void onPause(){resumed=false;persistState();super.onPause();}
    @Override protected void onDestroy(){destroyed=true;importCancelled=true;if(checking)stopCheck("Activity 关闭");handler.removeCallbacksAndMessages(null);storage.shutdown();super.onDestroy();}
}
