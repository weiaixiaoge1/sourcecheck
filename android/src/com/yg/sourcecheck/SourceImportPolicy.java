package com.yg.sourcecheck;

import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/** Pure import selection rules shared by SAF callback processing and regression tests. */
final class SourceImportPolicy {
    private SourceImportPolicy() {}

    static List<String> collectUniqueUris(List<String> clipUris, String dataUri) {
        ArrayList<String> result = new ArrayList<String>();
        Set<String> seen = new HashSet<String>();
        if (clipUris != null) for (String uri : clipUris) addUri(result, seen, uri);
        addUri(result, seen, dataUri);
        return result;
    }

    private static void addUri(List<String> out, Set<String> seen, String uri) {
        if (uri == null || uri.length() == 0 || !seen.add(uri)) return;
        out.add(uri);
    }

    static boolean isSource(String name) {
        return name != null && name.toLowerCase(Locale.ROOT).endsWith(".py");
    }

    static boolean isImportable(String name) {
        if (name == null) return false;
        String lower = name.toLowerCase(Locale.ROOT);
        return lower.endsWith(".py") || lower.endsWith(".json") || lower.endsWith(".txt");
    }

    static String uniqueName(String name, Set<String> usedNames) {
        if (name == null || usedNames == null) throw new IllegalArgumentException("name/set missing");
        String candidate = name;
        int index = 2;
        while (usedNames.contains(candidate)) {
            int dot = name.lastIndexOf('.');
            if (dot <= 0) dot = name.length();
            candidate = name.substring(0, dot) + " (" + index++ + ")" + name.substring(dot);
        }
        usedNames.add(candidate);
        return candidate;
    }

}
