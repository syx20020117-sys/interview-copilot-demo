package cn.interviewcopilot.mobile;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.util.zip.*;
import okio.Buffer;

public final class DeviceChecks {
    public static void main(String[] args) throws Exception {
        Buffer stream = new Buffer().writeUtf8(": keepalive\n\ndata: {\"choices\":[{\"delta\":{\"content\":\"第一\"}}]}\n\n")
                .writeUtf8("data: {\"choices\":[{\"delta\":{\"content\":\"题\"},\"finish_reason\":\"stop\"}]}\r\n\r\n")
                .writeUtf8("data: [DONE]\n\n");
        StringBuilder received = new StringBuilder();
        Answer.readStream(stream, (kind,text) -> received.append(kind).append(text));
        if (!"token第一token题done".equals(received.toString())) throw new AssertionError(received);
        try {
            Answer.readStream(new Buffer().writeUtf8("data: {\"choices\":[]}\n\n"), (k,v) -> {});
            throw new AssertionError("truncated response accepted");
        } catch (IOException expected) {}
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        try (ZipOutputStream zip = new ZipOutputStream(bytes)) {
            zip.putNextEntry(new ZipEntry("word/document.xml"));
            zip.write(("<w:document xmlns:w=\"http://schemas.openxmlformats.org/wordprocessingml/2006/main\">"+
                    "<w:body><w:p><w:r><w:t>简历样本</w:t></w:r></w:p></w:body></w:document>")
                    .getBytes(StandardCharsets.UTF_8));
        }
        if (!"简历样本".equals(Resume.read(new ByteArrayInputStream(bytes.toByteArray()))))
            throw new AssertionError("DOCX");
        if (!"文本".equals(Resume.read(new ByteArrayInputStream("文本".getBytes(StandardCharsets.UTF_8)))))
            throw new AssertionError("text");
        System.out.println("Stream and document checks passed");
    }
}
