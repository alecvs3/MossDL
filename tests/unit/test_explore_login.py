"""A site that offers accounts is not a sign-in gate; a page that asks for one before the download is."""
import unittest

from engine.explore_login import login_evidence
from engine.explore_orchestrator import _evaluate_page_gate, _parse_html, detect_access_gate

ARTICLE = "<h1>VA - Test Album (2004)</h1><p>" + "Performer, label, style, year, format and track list. " * 40 + "</p>"
FORM = ('<form method="post"><input type="text" name="login_name"><input type="password" name="login_password">'
        '<input type="submit" value="Log in"></form>')
URL = "https://music.example/8350-test-album-2004.html"


def gate(html: str, url: str = URL):
    cleaner = _parse_html(html, url)
    return _evaluate_page_gate(cleaner, html, url, 200, used_headless=True, static_signals=[])[0]


class FalseGates(unittest.TestCase):
    def assert_open(self, cases):
        for name, html in cases.items():
            with self.subTest(name):
                self.assertEqual(login_evidence(html, URL), "")
                self.assertIsNone(detect_access_gate("", html, URL)[0])
                self.assertIsNone(gate(html))

    def test_popup_moved_out_of_the_menu(self):
        # flacmusic.info: the page's own script moves the popup from <nav> to the end of <body>.
        popup = ('<div class="modal fade" id="login-modal" tabindex="-1" aria-hidden="true"><div class="modal-content">'
                 f'<h1 class="modal-title">Sign in</h1>{FORM}</div></div>')
        self.assert_open({"moved": f'<body>{ARTICLE}<a href="/index.php?do=go&amp;encryptedurl=U2Fs">Download CD</a>{popup}</body>',
                          "in menu": f"<body><nav>{popup}</nav>{ARTICLE}</body>",
                          "short page": f"<body><h1>Album</h1><p>Short.</p>{popup}</body>"})

    def test_sign_in_boxes_beside_content(self):
        self.assert_open({
            "display none": f'{ARTICLE}<div style="display: none"><h2>Login</h2>{FORM}</div>',
            "hidden attribute": f"{ARTICLE}<div hidden><h2>Login</h2>{FORM}</div>",
            "css popup": f'{ARTICLE}<div class="login-popup"><h2>Log in</h2>{FORM}</div>',
            "role dialog": f'{ARTICLE}<div role="dialog"><h2>Sign in to continue</h2>{FORM}</div>',
            "header": f"<header><h2>Login</h2>{FORM}</header>{ARTICLE}",
            "sidebar": f'{ARTICLE}<div class="sidebar"><h2>Member login</h2>{FORM}</div>',
            "drupal block": f'{ARTICLE}<div id="block-user-login" class="block"><h2>User login</h2>{FORM}</div>',
            "forum quick login": f'{ARTICLE}<form action="./ucp.php?mode=login"><h2>Login</h2><input type="password"></form>',
            "body class": f'<body class="modal-open has-sidebar">{ARTICLE}<div class="popup"><h2>Log in</h2>{FORM}</div></body>',
        })

    def test_accounts_for_other_things(self):
        self.assert_open({
            "wordpress comment": f'{ARTICLE}<p>You must be <a href="/wp-login.php">logged in</a> to post a comment.</p>',
            "one text": f"{ARTICLE}<p>Sorry, you must be logged in to post a comment.</p>",
            "xenforo reply": f"{ARTICLE}<div>You must log in or register to reply here.</div>",
            "short page": "<h1>Mod</h1><p>You need to be signed in to add videos to this mod.</p>",
            "vote": "<h1>Mod</h1><p>You must be logged in to vote.</p>",
            "faster": "<h1>File</h1><p>Log in to download faster.</p>",
            "not needed": "<h1>File</h1><p>You do not need to log in to download.</p>",
            "visitor comment": f'{ARTICLE}<div id="comments"><p>You must be logged in to download</p></div>',
            "bare": f"{ARTICLE}<p>You must be logged in.</p>",
        })

    def test_name_and_email_forms(self):
        self.assert_open({
            "newsletter": f'<title>Fix Steam log in errors</title>{ARTICLE}<form><input type="email"><button>Subscribe</button></form>',
            "short newsletter": '<h1>How to fix log in errors</h1><form class="newsletter"><input type="email"></form>',
            "comment form": '<h1>Sign in fix 1.2</h1><form><input name="author"><input type="email"><textarea></textarea></form>',
            "search": '<h1>Log in themes</h1><form role="search"><input type="email" name="q"></form>',
        })
        self.assertEqual(login_evidence(f"{ARTICLE}{FORM}", "https://soft.example/steam-login-manager.html", "Login Manager 2.0"), "")

    def test_download_offered_despite_a_notice(self):
        notice = "<main><h1>Album</h1><p>You must be logged in to view the links.</p>{}</main>"
        for link in ('<a href="https://nitroflare.com/view/ABC123">Link</a>', '<a href="/files/album.zip">Download album.zip</a>'):
            with self.subTest(link):
                self.assertIsNone(gate(notice.format(link)))


class TrueGates(unittest.TestCase):
    def assert_gated(self, cases, url=URL):
        for name, html in cases.items():
            with self.subTest(name):
                self.assertTrue(login_evidence(html, url))
                self.assertEqual(gate(html, url), "login_gate")

    def test_sign_in_pages(self):
        terms = "<p>" + "The board administrator may grant additional permissions to registered users. " * 30 + "</p>"
        self.assert_gated({
            "plain": f"<title>Members</title><h1>Sign in</h1>{FORM}",
            "long terms": f"<title>Log in | Forum</title>{FORM}{terms}",
            "site first": f"<title>Forum - Login</title>{FORM}{terms}",
            "site name in title": f"<title>Site.org Login | Site.org English</title><h1>Powered by Site</h1>{FORM}{terms}",
            "language list": f"<title>Site</title><h1>Log in</h1>{FORM}<select>{'<option>Language name</option>' * 200}</select>",
            "email first": '<title>Sign in - Accounts</title><form><input type="email"><button>Next</button></form>',
            "heading in header": f"<header><h1>Log in</h1></header><main>{FORM}</main>",
            "open panel only": f'<div class="login-modal"><h2>Sign in</h2>{FORM}</div>',
            "one-time code": '<title>Two-factor authentication</title><form><input autocomplete="one-time-code"></form>',
            "with menu links": f'<title>Sign in to Files</title><a href="/downloads/">Downloads</a><a href="/about">About</a>{FORM}',
        })
        self.assert_gated({"path": '<input type="password">'}, "https://site.example/users/sign_in")

    def test_notices(self):
        self.assert_gated({
            "download": f"{ARTICLE}<p>You must be logged in to download this file.</p>",
            "split by a link": f'{ARTICLE}<p>You must be <a href="/login">logged in</a> to download.</p>',
            "button": f"{ARTICLE}<button>Sign in to unlock this download</button>",
            "or register": f"{ARTICLE}<div>Please log in or register to view the hidden content.</div>",
            "see links": f"{ARTICLE}<div>You must be registered for see links</div>",
            "phpbb": f"{ARTICLE}<p>You do not have the required permissions to view the files attached to this post.</p>",
            "continue": "<main>Please log in to continue</main>",
        })


if __name__ == "__main__":
    unittest.main()
