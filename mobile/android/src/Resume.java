package cn.interviewcopilot.mobile;

import android.util.Xml;
import org.xmlpull.v1.XmlPullParser;
import java.io.*;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.zip.*;

final class Resume {
    private static byte[] bounded(InputStream in, int limit) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buf = new byte[8192];
        int n;
        while ((n = in.read(buf)) != -1) {
            if (out.size() + n > limit) throw new IOException();
            out.write(buf, 0, n);
        }
        return out.toByteArray();
    }

    static String read(InputStream in) throws Exception {
        byte[] bytes = bounded(in, 5 * 1024 * 1024);
        String text;
        if (bytes.length >= 4 && bytes[0] == 'P' && bytes[1] == 'K' && bytes[2] == 3) {
            text = docx(bytes);
        } else {
            text = StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(bytes)).toString()
                    .replace("\uFEFF", "");
        }
        if (text.trim().isEmpty() || text.indexOf('\0') >= 0) throw new IOException();
        return text.trim().substring(0, Math.min(20001, text.trim().length()));
    }

    private static String docx(byte[] bytes) throws Exception {
        try (ZipInputStream zip = new ZipInputStream(new ByteArrayInputStream(bytes))) {
            ZipEntry entry;
            int left = 12 * 1024 * 1024;
            while ((entry = zip.getNextEntry()) != null) {
                byte[] part = bounded(zip, left);
                left -= part.length;
                if (!"word/document.xml".equals(entry.getName())) continue;
                XmlPullParser parser = Xml.newPullParser();
                parser.setFeature(XmlPullParser.FEATURE_PROCESS_DOCDECL, false);
                parser.setInput(new ByteArrayInputStream(part), "UTF-8");
                StringBuilder out = new StringBuilder();
                while (parser.next() != XmlPullParser.END_DOCUMENT) {
                    if (parser.getEventType() == XmlPullParser.START_TAG && parser.getName().equals("t"))
                        out.append(parser.nextText());
                    if (parser.getEventType() == XmlPullParser.END_TAG && parser.getName().equals("p"))
                        out.append('\n');
                }
                return out.toString();
            }
        }
        throw new IOException();
    }
}
