package cn.interviewcopilot.mobile;

import org.json.JSONArray;
import org.json.JSONObject;
import java.io.IOException;
import okhttp3.*;
import okio.BufferedSource;

final class Answer {
    interface Output { void send(String kind, String text); }

    static Call start(OkHttpClient client, String key, String model, String messages, Output output)
            throws Exception {
        if (!model.matches("[A-Za-z0-9][A-Za-z0-9._:-]{0,99}")) throw new IllegalArgumentException();
        JSONObject body = new JSONObject().put("model", model).put("messages", new JSONArray(messages))
                .put("stream", true).put("thinking", new JSONObject().put("type","disabled"))
                .put("temperature", 0.4).put("max_tokens", 1800);
        Request request = new Request.Builder().url("https://api.deepseek.com/chat/completions")
                .header("Authorization", "Bearer " + key).header("Accept","text/event-stream")
                .post(RequestBody.create(MediaType.parse("application/json; charset=utf-8"),body.toString()))
                .build();
        Call call = client.newCall(request);
        call.enqueue(new Callback() {
            @Override public void onFailure(Call c, IOException error) {
                if (!c.isCanceled()) output.send("error", "无法连接 DeepSeek，请检查网络后重试。");
            }

            @Override public void onResponse(Call c, Response response) {
                try (Response r = response) {
                    if (!r.isSuccessful()) {
                        output.send("error", failure(r.code()));
                        return;
                    }
                    readStream(r.body().source(), output);
                } catch (Exception e) {
                    if (!c.isCanceled()) output.send("error","回答中断，请检查网络和模型设置后重试。");
                }
            }
        });
        return call;
    }

    private static String failure(int code) {
        switch (code) {
            case 401: case 403: return "请检查 DeepSeek 密钥及模型权限。";
            case 402: return "DeepSeek 账户余额不足。";
            case 429: return "请求过于频繁，请稍后重试。";
            case 400: case 404: case 422: return "请检查模型名称和资料长度。";
            default: return "DeepSeek 暂时不可用（" + code + "）。";
        }
    }

    static void readStream(BufferedSource source, Output output) throws Exception {
        int size = 0;
        StringBuilder frame = new StringBuilder();
        while (!source.exhausted()) {
            String line = source.readUtf8LineStrict(262144);
            if (line.startsWith("data:")) {
                frame.append(line.substring(5).trim()).append('\n');
                if (frame.length() > 262144) throw new IOException();
            }
            if (!line.isEmpty() || frame.length() == 0) continue;
            String data = frame.toString().trim();
            frame.setLength(0);
            if ("[DONE]".equals(data) && size > 0) {
                output.send("done", "");
                return;
            }
            JSONObject event = new JSONObject(data);
            if (event.has("error")) throw new IOException();
            JSONObject choice = event.getJSONArray("choices").optJSONObject(0);
            if (choice == null) continue;
            JSONObject delta = choice.optJSONObject("delta");
            if (delta != null && !delta.isNull("content")) {
                String part = delta.getString("content");
                size += part.length();
                if (size > 40000) throw new IOException();
                if (!part.isEmpty()) output.send("token", part);
            }
            String end = choice.optString("finish_reason", "stop");
            if (!choice.isNull("finish_reason") && !"stop".equals(end)) {
                output.send("error", "回答未完成，请缩短问题后重试。");
                return;
            }
        }
        throw new IOException();
    }
}
