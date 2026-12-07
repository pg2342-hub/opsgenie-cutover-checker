import java.io.*;
import java.util.regex.*;

// Reads lines "pattern<TAB>value" (escaped with \t \n \r \\ only, so a value can hold line breaks) and prints
// "true" or "false" per line: Java's String.matches, which is what Opsgenie runs.
public class RegexCheck {
    static String unesc(String s) {
        StringBuilder b = new StringBuilder();
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            if (c == '\\' && i + 1 < s.length()) {
                char n = s.charAt(++i);
                if (n == 't') b.append('\t'); else if (n == 'n') b.append('\n'); else if (n == 'r') b.append('\r'); else b.append(n);
            } else b.append(c);
        }
        return b.toString();
    }
    public static void main(String[] a) throws IOException {
        BufferedReader r = new BufferedReader(new InputStreamReader(System.in, "UTF-8"));
        PrintWriter w = new PrintWriter(new OutputStreamWriter(System.out, "UTF-8"));
        String line;
        while ((line = r.readLine()) != null) {
            int t = line.indexOf('\t');
            String p = unesc(line.substring(0, t)), v = unesc(line.substring(t + 1));
            try { w.println(Pattern.compile(p).matcher(v).matches()); }
            catch (PatternSyntaxException e) { w.println("error"); }
        }
        w.flush();
    }
}
