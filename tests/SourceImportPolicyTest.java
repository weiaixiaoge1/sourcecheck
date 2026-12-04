package com.yg.sourcecheck;

import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

public final class SourceImportPolicyTest {
    private static int assertions;
    private static void check(boolean value, String label) {
        assertions++;
        if (!value) throw new AssertionError(label);
    }

    public static void main(String[] args) {
        List<String> singleByData = SourceImportPolicy.collectUniqueUris(null, "content://provider/document/1");
        check(singleByData.size() == 1 && "content://provider/document/1".equals(singleByData.get(0)), "single result data URI");

        List<String> singleByClip = SourceImportPolicy.collectUniqueUris(Arrays.asList("content://provider/document/2"), null);
        check(singleByClip.size() == 1 && "content://provider/document/2".equals(singleByClip.get(0)), "single result ClipData URI");

        List<String> multiple = SourceImportPolicy.collectUniqueUris(
                Arrays.asList("content://provider/document/2", null, "content://provider/document/3"),
                "content://provider/document/3");
        check(multiple.size() == 2, "multi selection deduplicates data and clip");
        check("content://provider/document/2".equals(multiple.get(0)), "multi selection preserves ClipData order");
        check("content://provider/document/3".equals(multiple.get(1)), "multi selection retains remaining item");
        check(SourceImportPolicy.collectUniqueUris(null, null).isEmpty(), "empty/cancelled result");
        check(SourceImportPolicy.collectUniqueUris(Arrays.asList(null, ""), "content://provider/one").size() == 1, "empty ClipData falls back to data URI");
        check(SourceImportPolicy.collectUniqueUris(Arrays.asList("content://provider/one"), "content://provider/two").size() == 2, "distinct data URI retained with ClipData");
        check(SourceImportPolicy.collectUniqueUris(Arrays.asList("content://provider/one", "content://provider/one"), "content://provider/one").size() == 1, "duplicate clip URIs imported once");
        check(SourceImportPolicy.isSource("中文源[测试]🔎.py"), "unicode filename accepted");

        check(SourceImportPolicy.isSource("demo.py"), "python source");
        check(SourceImportPolicy.isSource("DEMO.PY"), "case-insensitive python source");
        check(!SourceImportPolicy.isSource("readme.txt"), "dependency is not source");
        check(SourceImportPolicy.isImportable("settings.JSON"), "json dependency");
        check(SourceImportPolicy.isImportable("notes.txt"), "text dependency");
        check(!SourceImportPolicy.isImportable("image.png"), "ignore unsupported file");

        Set<String> used = new HashSet<String>();
        check("demo.py".equals(SourceImportPolicy.uniqueName("demo.py", used)), "first file keeps original name");
        check("demo (2).py".equals(SourceImportPolicy.uniqueName("demo.py", used)), "same-name python file gets suffix");
        check("DEMO.PY".equals(SourceImportPolicy.uniqueName("DEMO.PY", used)), "case-distinct module name preserved");
        check("README".equals(SourceImportPolicy.uniqueName("README", new HashSet<String>(Arrays.asList("readme")))), "case-distinct extensionless name preserved");
        Set<String> modules = new HashSet<String>();
        check("Helper.py".equals(SourceImportPolicy.uniqueName("Helper.py", modules)), "first helper module retained");
        check("helper.py".equals(SourceImportPolicy.uniqueName("helper.py", modules)), "import helper filename retained");

        System.out.println("SourceImportPolicyTest: " + assertions + " assertions passed");
    }
}
