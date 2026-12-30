# চালানো: python -m unittest test_fixes
import http.server, os, ssl, subprocess, tempfile, threading, unittest
from datetime import timedelta
from unittest import mock

import requests

import chakri_khobor, date_utils, job_db, tls_chain, weekly_report


class TextTests(unittest.TestCase):
    def test_a_pdf_is_downloaded_only_once(self):
        page = mock.Mock(text='<table><tr><td>1</td><td>সভার নোটিশ</td><td><a href="/a.pdf">x</a></td></tr></table>')
        with mock.patch.object(chakri_khobor, "fetch_with_retry", return_value=page), \
                mock.patch.object(chakri_khobor, "extract_pdf_text", return_value="সভা") as read, \
                mock.patch.object(chakri_khobor, "SKIPPED_PDFS", []):
            chakri_khobor.fetch_from_gov_site("https://x.gov.bd")
            chakri_khobor.fetch_from_gov_site("https://x.gov.bd")
        self.assertEqual(read.call_count, 1)

    def test_both_spellings_of_bangla_ya(self):
        for ya in ("\u09df", "\u09af\u09bc"):
            self.assertTrue(chakri_khobor.is_job_news(f"ব্যাংকে নি{ya}োগ"))
            self.assertIsNotNone(date_utils.parse_deadline(f"১৫ জানু{ya}ারি, ২০২৭"))

    def test_broken_database_is_not_replaced_by_empty_one(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as f:
            f.write("{broken")
        old, job_db.DB_FILE = job_db.DB_FILE, f.name
        try:
            self.assertRaises(ValueError, job_db.load_db)
        finally:
            job_db.DB_FILE = old
            os.unlink(f.name)

    def test_weekly_report_skips_passed_deadline(self):
        today = date_utils.get_bd_today()
        items = [{"entry": {"site": s, "details": {}}, "deadline": today + timedelta(days=d)}
                 for s, d in (("old", -5), ("next", 2))]
        self.assertIn("next", weekly_report.build_notification_payload(0, items)["body"])


class MissingIntermediateTests(unittest.TestCase):
    def test_server_without_intermediate(self):
        d = tempfile.mkdtemp()
        os.environ["NO_PROXY"] = os.environ["no_proxy"] = "localhost,127.0.0.1"

        def ssl_run(*args):
            subprocess.run(["openssl", *args], cwd=d, check=True, capture_output=True)

        class Files(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *a, **k):
                super().__init__(*a, directory=d, **k)

            def log_message(self, *a):
                pass

        def serve(server):
            server.handle_error = lambda *a: None
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)
            return server.server_address[1]

        aia_port = serve(http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files))
        key = ["-newkey", "rsa:2048", "-nodes"]
        for name in ("root", "other"):
            ssl_run("req", "-x509", *key, "-keyout", name + ".key", "-out", name + ".pem",
                    "-subj", "/CN=" + name, "-days", "2")
        for name, ca, ext in (
            ("mid", "root", "basicConstraints=critical,CA:TRUE\nkeyUsage=keyCertSign\n"
                            f"authorityInfoAccess=caIssuers;URI:http://127.0.0.1:{aia_port}/root.p7c"),
            ("leaf", "mid", "subjectAltName=DNS:localhost\n"
                            f"authorityInfoAccess=caIssuers;URI:http://127.0.0.1:{aia_port}/mid.der"),
        ):
            with open(os.path.join(d, name + ".ext"), "w") as f:
                f.write(ext)
            ssl_run("req", *key, "-keyout", name + ".key", "-out", name + ".csr", "-subj", "/CN=" + name)
            ssl_run("x509", "-req", "-in", name + ".csr", "-CA", ca + ".pem", "-CAkey", ca + ".key",
                    "-CAcreateserial", "-out", name + ".pem", "-days", "2", "-extfile", name + ".ext")
        ssl_run("x509", "-in", "mid.pem", "-outform", "DER", "-out", "mid.der")
        ssl_run("crl2pkcs7", "-nocrl", "-certfile", "root.pem", "-outform", "DER", "-out", "root.p7c")

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Files)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(os.path.join(d, "leaf.pem"), os.path.join(d, "leaf.key"))
        server.socket = context.wrap_socket(server.socket, server_side=True)
        url = f"https://localhost:{serve(server)}/mid.der"

        old = tls_chain.TRUSTED_ROOTS
        self.addCleanup(setattr, tls_chain, "TRUSTED_ROOTS", old)
        tls_chain.TRUSTED_ROOTS = os.path.join(d, "root.pem")
        self.assertRaises(requests.exceptions.SSLError, requests.get, url, verify=tls_chain.TRUSTED_ROOTS)
        self.assertEqual(tls_chain.get_with_missing_issuers(url, timeout=10).status_code, 200)
        tls_chain.TRUSTED_ROOTS = os.path.join(d, "other.pem")  # an unknown root must still fail
        self.assertRaises(requests.exceptions.SSLError, tls_chain.get_with_missing_issuers, url, timeout=10)


if __name__ == "__main__":
    unittest.main()
