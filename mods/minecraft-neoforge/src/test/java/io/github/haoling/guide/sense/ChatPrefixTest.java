package io.github.haoling.guide.sense;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class ChatPrefixTest {
    @Test
    void bracketAlsoAcceptsJapaneseInputForms() {
        assertEquals("鉄どこ?", ChatPrefix.strip("]鉄どこ?", "]"));
        assertEquals("鉄どこ?", ChatPrefix.strip("］鉄どこ?", "]"));
        assertEquals("鉄どこ?", ChatPrefix.strip("」鉄どこ?", "]"));
        assertNull(ChatPrefix.strip("@haokko やあ", "]"));
        assertNull(ChatPrefix.strip("ふつうのチャット", "]"));
    }

    @Test
    void otherPrefixesAndEmpty() {
        assertEquals("hi", ChatPrefix.strip("g:hi", "g:"));
        assertNull(ChatPrefix.strip("」hi", "g:"));
        assertNull(ChatPrefix.strip("]hi", ""));
    }
}
