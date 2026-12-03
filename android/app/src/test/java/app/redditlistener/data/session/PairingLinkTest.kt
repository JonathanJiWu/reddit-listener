package app.redditlistener.data.session

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PairingLinkTest {
    @Test
    fun `reads the server and code from the QR code's link`() {
        // What the web app's pairing page encodes (listener/web/app.py builds it with urlencode).
        assertEquals(
            PairingLink("http://192.168.1.20:8000/", "12345678"),
            PairingLink.parse("redditlistener://pair?server=http%3A%2F%2F192.168.1.20%3A8000%2F&code=12345678"),
        )
        assertEquals(
            PairingLink("https://home.example.ts.net/listener/", "00001234"),
            PairingLink.parse("  REDDITLISTENER://pair?code=0000+1234&server=https%3A%2F%2Fhome.example.ts.net%2Flistener%2F "),
        )
    }

    @Test
    fun `anything else is not a pairing link`() {
        assertNull(PairingLink.parse(null))
        assertNull(PairingLink.parse(""))
        assertNull(PairingLink.parse("https://pair?server=x&code=12345678"))
        assertNull(PairingLink.parse("redditlistener://other?server=x&code=12345678"))
        assertNull(PairingLink.parse("redditlistener://pair?code=12345678"))
        assertNull(PairingLink.parse("redditlistener://pair?server=x&code=1234"))
        assertNull(PairingLink.parse("redditlistener://pair?server=x&code=123456789"))
    }

    @Test
    fun `codes keep only their digits`() {
        assertEquals("12345678", PairingLink.cleanCode(" 1234-5678 "))
        assertEquals("", PairingLink.cleanCode(null))
    }
}
