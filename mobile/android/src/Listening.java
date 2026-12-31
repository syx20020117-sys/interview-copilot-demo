package cn.interviewcopilot.mobile;

import android.media.AudioFormat;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.os.Handler;
import android.os.Looper;
import android.util.Base64;
import org.json.JSONObject;
import org.json.JSONArray;
import java.util.LinkedHashSet;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;
import okhttp3.*;

final class Listening extends WebSocketListener {
    private static final String ENDPOINT =
            "wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=qwen3-asr-flash-realtime";
    private static final String ASR = "conversation.item.input_audio_transcription.";
    private final LinkedHashSet<String> seen = new LinkedHashSet<>();
    private final AtomicBoolean closed = new AtomicBoolean();
    private final AtomicBoolean ready = new AtomicBoolean();
    private final Answer.Output output;
    private volatile WebSocket socket;

    Listening(OkHttpClient client, String key, Answer.Output output) {
        this.output = output;
        socket = client.newWebSocket(new Request.Builder().url(ENDPOINT)
                .header("Authorization", "Bearer " + key).build(), this);
        if (closed.get()) socket.cancel();
        new Handler(Looper.getMainLooper()).postDelayed(() -> {
            if (!ready.get()) stop("千问连接超时，请检查网络。");
        }, 15000);
    }

    void stop(String reason) {
        if (!closed.compareAndSet(false, true)) return;
        if (socket != null) socket.cancel();
        output.send("stopped", reason);
    }

    private static JSONObject event(String type) throws Exception {
        return new JSONObject().put("event_id","event_" + UUID.randomUUID()).put("type", type);
    }

    @Override public void onOpen(WebSocket ws, Response response) {
        try {
            JSONObject session = new JSONObject()
                    .put("modalities", new JSONArray().put("text"))
                    .put("input_audio_format","pcm").put("sample_rate",16000)
                    .put("input_audio_transcription", new JSONObject())
                    .put("turn_detection", new JSONObject().put("type","server_vad")
                            .put("threshold",0.0).put("silence_duration_ms",700));
            ws.send(event("session.update").put("session", session).toString());
        } catch (Exception error) { stop("无法配置转写服务。"); }
    }

    @Override public void onMessage(WebSocket ws, String text) {
        if (closed.get()) return;
        try {
            JSONObject msg = new JSONObject(text);
            String id = msg.optString("item_id");
            switch (msg.getString("type")) {
                case "session.updated":
                    if (ready.compareAndSet(false,true)) new Thread(this::record, "mic").start();
                    break;
                case ASR + "completed":
                    if (id.isEmpty() || seen.add(id)) {
                        if (seen.size() > 256) seen.remove(seen.iterator().next());
                        output.send("final", msg.optString("transcript").trim());
                    }
                    break;
                case ASR + "text":
                    if (!seen.contains(id)) output.send("partial", msg.optString("text") + msg.optString("stash"));
                    break;
                case ASR + "failed": case "error":
                    stop("转写失败，请检查百炼北京地域密钥、额度与模型权限。");
                    break;
                case "session.finished": stop("转写会话已结束。"); break;
            }
        } catch (Exception error) { stop("无法读取转写结果。"); }
    }

    @Override public void onFailure(WebSocket ws, Throwable t, Response r) {
        stop(r != null && (r.code() == 401 || r.code() == 403)
                ? "请检查百炼北京地域密钥及模型权限。" : "千问连接中断，请检查网络与百炼设置。");
    }
    @Override public void onClosing(WebSocket ws, int code, String reason) {
        stop("千问连接已结束。");
    }

    private void record() {
        AudioRecord mic = null;
        try {
            int mono = AudioFormat.CHANNEL_IN_MONO, pcm = AudioFormat.ENCODING_PCM_16BIT;
            int min = AudioRecord.getMinBufferSize(16000, mono, pcm);
            if (min < 0 || closed.get()) { stop("麦克风不支持 16 kHz 录音。"); return; }
            mic = new AudioRecord(MediaRecorder.AudioSource.VOICE_RECOGNITION,
                    16000, mono, pcm, Math.max(12800, min * 2));
            mic.startRecording();
            if (mic.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING)
                throw new IllegalStateException();
            output.send("live", "");
            byte[] buffer = new byte[3200];
            while (!closed.get()) {
                int n = mic.read(buffer, 0, buffer.length);
                if (closed.get()) break;
                if (n <= 0) throw new IllegalStateException();
                int peak = 0;
                for (int i = 1; i < n; i += 2) {
                    int sample = (buffer[i] << 8) | (buffer[i - 1] & 255);
                    peak = Math.max(peak, Math.abs(sample));
                }
                output.send("volume", Integer.toString(peak));
                String audio = Base64.encodeToString(buffer, 0, n, Base64.NO_WRAP);
                if (socket.queueSize() > 160000 ||
                        !socket.send(event("input_audio_buffer.append").put("audio", audio).toString())) {
                    stop("音频发送积压，请检查网络后重试。");
                }
            }
        } catch (Exception e) { stop("麦克风不可用，请检查录音权限及占用情况。"); }
        finally { if (mic != null) mic.release(); }
    }
}
